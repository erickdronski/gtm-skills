"""The ``gtmkit`` command: one front door for every analysis.

Installed by ``pip`` as a console script, and also runnable as
``python3 -m gtmkit``::

    gtmkit                                    # list the analyses
    gtmkit valuecase case.json --format html --out case.html
    gtmkit init value-case --out case.json    # a starter spec to edit
    gtmkit --version

``gtmkit <analysis> [args...]`` hands the remaining arguments, unchanged, to
that module's ``main()``. ``gtmkit sizing --spec m.json`` and
``python3 -m gtmkit.sizing --spec m.json`` are the same command; the front door
adds no options of its own, so nothing can drift between the two spellings.
It passes only the name to print in usage and errors, the command as typed:
``gtmkit sizing``, or ``python3 -m gtmkit sizing``.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import difflib
import errno
import importlib
import io
import json
import os
import sys
from importlib import resources
from typing import (
    Any,
    Callable,
    Iterator,
    Optional,
    Sequence,
    TextIO,
    Tuple,
    Type,
    Union,
)

from . import __version__

__all__ = [
    "ANALYSES",
    "NUL_TEXT",
    "STARTERS",
    "STDIN",
    "emit",
    "exit_epilog",
    "finite_number",
    "input_name",
    "load_json",
    "main",
    "main_input",
    "one_stdin",
    "open_input",
    "read_text",
    "run",
    "starter_bytes",
]

#: Exit statuses beyond 0 (ran), 1 (the answer is no, or the output could not
#: be written) and 2 (invalid input or command line), following the shell's
#: conventions so scripts can tell them apart.
EXIT_INTERNAL = 70  # EX_SOFTWARE: a bug in gtmkit, never the user's input
EXIT_INTERRUPTED = 130  # 128 + SIGINT
EXIT_BROKEN_PIPE = 141  # 128 + SIGPIPE: the reader stopped reading
ISSUES_URL = "https://github.com/erickdronski/gtm-skills/issues"


def exit_epilog(no: str = "") -> str:
    """The exit statuses, for the end of every analysis's ``--help``.

    ``no`` names what exit status 1 means for this analysis besides an
    output that could not be written, such as the funnel's ceiling check.
    """
    return (
        "exit status: 0 the analysis ran; 1 %sthe output could not be written; "
        "2 the input or arguments are invalid; 70 a bug in gtmkit; 130 "
        "interrupted; 141 the reader of the output stopped reading."
        % (no + ", or " if no else "")
    )


# (name, what it does, example arguments). The name is the module name, so
# every entry also runs as ``python3 -m gtmkit.<name>``.
ANALYSES: Tuple[Tuple[str, str, str], ...] = (
    (
        "valuecase",
        "Business case: NPV, payback, IRR, sensitivity, floor case, evidence grade",
        "case.json --format html --out case.html",
    ),
    (
        "scoring",
        "Weighted rubric scoring (ICP fit, qualification) with data coverage",
        "accounts.csv --rubric rubric.json",
    ),
    (
        "funnel",
        "Inverse funnel: from a revenue target back to the volume and spend it needs",
        '--target-revenue 4000000 --acv 45000 --stage "mql:0.25" --stage "opp:0.28"',
    ),
    (
        "sizing",
        "Market sizing bottom-up and top-down, reconciled against each other",
        "market.json",
    ),
    (
        "pricing",
        "Van Westendorp price sensitivity from survey responses",
        "survey.csv",
    ),
    (
        "qualify",
        "MEDDPICC for one deal, keeping confirmed answers apart from assumed ones",
        "deal.json",
    ),
    (
        "pipeline",
        "Pipeline coverage, weighted forecast, hygiene flags and concentration",
        "pipeline.csv --stages stages.json --target 1200000",
    ),
)

# (kind, template under gtmkit/templates/, what it is, the command to run next).
# Each template is a byte-for-byte copy of a shipped example; a test fails if
# a copy drifts from its source in examples/. {prog} is the front door as the
# user typed it, so a clone without pip is told to run `python3 -m gtmkit`.
STARTERS: Tuple[Tuple[str, str, str, str], ...] = (
    (
        "value-case",
        "value-case.json",
        "business-case spec for `{prog} valuecase`",
        "{prog} valuecase {path} --check",
    ),
    (
        "deal",
        "deal.json",
        "one deal's MEDDPICC answers for `{prog} qualify`",
        "{prog} qualify {path}",
    ),
    (
        "sizing",
        "sizing.json",
        "market-sizing spec for `{prog} sizing`",
        "{prog} sizing --spec {path}",
    ),
)


class _ClosedStdout:
    """Stands in for a closed standard output (``>&-``), which Python sets to None.

    Writing to None raised AttributeError deep inside an analysis. Writing to
    this raises :class:`StdoutClosed`, which :func:`run` reports in one line.
    An analysis given ``--out`` never writes to it and runs normally.
    """

    encoding = "utf-8"

    def write(self, text: str) -> int:
        raise StdoutClosed()

    def flush(self) -> None:
        pass


class StdoutClosed(OSError):
    """Output was written to a standard output that is closed."""


def _prepare_streams() -> None:
    """Make standard output able to carry the documents gtmkit writes.

    The output is a UTF-8 document (Markdown, HTML, JSON) with characters
    such as "—" and "€", and redirected to a file it is read as UTF-8 by
    whatever opens it. Under a non-UTF-8 locale or PYTHONIOENCODING=ascii,
    Python raised UnicodeEncodeError on the first dash. Redirected output is
    therefore always UTF-8; a terminal keeps its own encoding and shows a
    character it cannot display as "?" rather than failing.
    """
    if sys.stdout is None:
        sys.stdout = _ClosedStdout()  # type: ignore[assignment]
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # a StringIO under a test, or the sentinel
            continue
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        try:
            if stream is sys.stdout and not stream.isatty():
                if encoding != "utf8":
                    reconfigure(encoding="utf-8")
            else:
                reconfigure(errors="replace")
        except (OSError, ValueError):
            pass


def run(
    main: Callable[..., Optional[int]],
    argv: Optional[Sequence[str]] = None,
    prog: Optional[str] = None,
) -> int:
    """Run an analysis's ``main`` the way a command line expects.

    Every entry point goes through here: the ``gtmkit`` command, ``python3
    -m gtmkit`` and ``python3 -m gtmkit.<analysis>``. A reader that stops
    early (``| head``), Ctrl-C, a closed standard output and a bug in gtmkit
    each used to end in a traceback; each is now one line on stderr and a
    distinct exit status. ``GTMKIT_DEBUG=1`` re-raises the bug instead.
    """
    name = prog or "gtmkit"
    _prepare_streams()
    try:
        result = main(argv, prog=prog) if prog else main(argv)
        # Flushing here, inside the try, is what catches a reader that went
        # away: otherwise the error surfaces at interpreter exit.
        sys.stdout.flush()
        return 0 if result is None else int(result)
    except KeyboardInterrupt:
        sys.stderr.write("%s: interrupted\n" % name)
        return EXIT_INTERRUPTED
    except BrokenPipeError:
        return _reader_gone()
    except StdoutClosed:
        sys.stderr.write(
            "%s: cannot write the output: standard output is closed; pass --out "
            "FILE to write it to a file\n" % name
        )
        return 1
    except OSError as exc:
        # Windows can report a pipe whose reader has gone as EINVAL rather
        # than EPIPE. Input and --out errors never get this far: each is
        # caught where the file is opened.
        if os.name == "nt" and exc.errno == errno.EINVAL:
            return _reader_gone()
        if os.environ.get("GTMKIT_DEBUG"):
            raise
        return _internal_error(name, exc)
    except RecursionError:
        # Only input reaches this: JSON nested deeper than the interpreter can
        # walk. Python 3.14 parses far deeper documents than 3.9-3.13 did, so
        # the error can surface later, formatting a message or a report.
        sys.stderr.write("%s: an input is nested too deeply to process\n" % name)
        return 2
    except Exception as exc:
        if os.environ.get("GTMKIT_DEBUG"):
            raise
        return _internal_error(name, exc)


def _reader_gone() -> int:
    """The reader of standard output stopped reading (``| head``)."""
    # Point stdout at the null device so the flush at interpreter exit does
    # not raise the same error again.
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        pass
    return EXIT_BROKEN_PIPE


def _internal_error(name: str, exc: BaseException) -> int:
    sys.stderr.write(
        "%s: internal error (%s: %s). This is a bug in gtmkit, not in your "
        "input; please report it with the input that caused it at %s\n"
        % (name, type(exc).__name__, exc, ISSUES_URL)
    )
    return EXIT_INTERNAL


# The starter kinds and the analyses grew different names (init value-case,
# then gtmkit valuecase; init deal, then gtmkit qualify). Each spelling works
# in the other place too, so the name someone just used is never an error.
ANALYSIS_ALIASES = {"value-case": "valuecase"}
INIT_ALIASES = {"valuecase": "value-case", "qualify": "deal"}


def emit(text: str, out: Optional[str]) -> int:
    """Print an analysis's output, or write it to ``out``; return the exit code.

    Every analysis's ``--out`` goes through here. A file that cannot be written
    (most often a directory name with a typo) is one line on stderr and exit
    status 1, as with ``gtmkit init``, rather than a traceback.
    """
    if not out:
        sys.stdout.write(text + "\n")
        return 0
    try:
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    except OSError as exc:
        sys.stderr.write("error: cannot write %s: %s\n" % (out, exc.strerror or exc))
        return 1
    sys.stderr.write("wrote %s\n" % out)
    return 0


def finite_number(text: str) -> float:
    """An argparse ``type`` for amounts and rates given on the command line.

    ``float`` accepts "nan" and "inf", and a target of nan printed "£nan to
    go" with exit status 0. Arguments are read like file values instead
    (:func:`gtmkit.numbers.parse_number`), so "4,000,000" and "$4,000,000"
    work and nan, inf, "4.000.000" and "45%" are usage errors.
    """
    from .numbers import NumberError, parse_number

    try:
        return parse_number(text)
    except NumberError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def main_input(
    parser: argparse.ArgumentParser,
    argument: Optional[str],
    option: Optional[str],
    name: str,
    flag: str,
) -> str:
    """An analysis's main input, given as an argument or with its older option.

    ``gtmkit sizing market.json``, ``gtmkit pricing survey.csv`` and
    ``gtmkit scoring accounts.csv --rubric r.json`` take the input as an
    argument, as valuecase, qualify and pipeline always have; ``--spec``,
    ``--responses`` and ``--records`` still work. Either is accepted; both,
    or neither, is a usage error with exit 2 that names the input and both
    ways to give it. (A required mutually exclusive group would also refuse
    both, but its messages name only argparse's dests: "argument --spec: not
    allowed with argument spec".)
    """
    if argument is not None and option is not None:
        parser.error(
            "%s given twice, as an argument and with %s; give it once" % (name, flag)
        )
    if argument is None and option is None:
        parser.error(
            "the following arguments are required: %s (or %s %s)"
            % (name, flag, name.upper())
        )
    return argument if argument is not None else option  # type: ignore[return-value]


# Text saved as UTF-16 without a byte-order mark decodes as UTF-8, with a NUL
# beside every ASCII character, so the decoder never objects. No input an
# analysis reads can legitimately contain NUL, so its presence names the cause.
NUL_TEXT = (
    "it contains NUL bytes, as UTF-16 saved without a byte-order mark does; "
    "save it as UTF-8"
)


@contextlib.contextmanager
def open_input(
    path: str,
    error: Type[Exception],
    encoding: str = "utf-8-sig",
    newline: Optional[str] = None,
) -> Iterator[TextIO]:
    """Open an analysis's input file as text, reporting one it cannot read.

    The default ``utf-8-sig`` reads UTF-8 with or without a byte-order mark:
    Notepad's "UTF-8 with BOM" and PowerShell 5's ``Out-File -Encoding utf8``
    write one, and the JSON parser refused every such file.

    A file that is not UTF-8 (PowerShell 5's ``>`` writes UTF-16), a file
    whose text contains NUL bytes (UTF-16 without a byte-order mark), or one
    that is not a file at all, such as a directory, raises the analysis's own
    ``error`` naming the path. So does a CSV file the ``csv`` module cannot
    parse while it is read in the ``with`` block. The analysis's main() prints
    that as one line with exit status 2, as ``gtmkit valuecase`` does, instead
    of a traceback. A missing file still raises FileNotFoundError, for the
    caller to report in its own words.
    """
    text = read_text(path, error, encoding, newline)
    try:
        yield io.StringIO(text, newline="")
    except csv.Error as exc:
        raise error("%s is not valid CSV: %s" % (input_name(path), exc)) from exc


#: The path that means standard input, as in most command-line tools.
STDIN = "-"


def input_name(path: str) -> str:
    """How an input is named in a message: its path, or "standard input"."""
    return "standard input" if path == STDIN else path


def read_text(
    path: str,
    error: Type[Exception],
    encoding: str = "utf-8-sig",
    newline: Optional[str] = None,
) -> str:
    """The text of an input file, or of standard input when ``path`` is "-".

    An agent that builds a spec in memory can pipe it in (``gtmkit valuecase
    -``) instead of writing a file first. Standard input is decoded the same
    way as a file, so a byte-order mark, UTF-16 and NUL bytes are reported the
    same way. A missing file raises FileNotFoundError for the caller.
    """
    name = input_name(path)
    try:
        if path == STDIN:
            if sys.stdin is None:
                raise error("standard input is closed")
            # A replaced stdin (under a test harness) has no byte buffer.
            raw = getattr(sys.stdin, "buffer", None)
            text = sys.stdin.read() if raw is None else raw.read().decode(encoding)
            if newline is None:
                text = text.replace("\r\n", "\n").replace("\r", "\n")
        else:
            with open(path, encoding=encoding, newline=newline) as handle:
                text = handle.read()
    except UnicodeDecodeError as exc:
        raise error("%s is not UTF-8 text: %s" % (name, exc)) from exc
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise error("cannot read %s: %s" % (name, exc.strerror or exc)) from exc
    if "\x00" in text:
        raise error("%s is not UTF-8 text: %s" % (name, NUL_TEXT))
    return text


def one_stdin(error: Type[Exception], *paths: Optional[str]) -> None:
    """Refuse two inputs that both say "-": standard input can be read once."""
    if sum(1 for path in paths if path == STDIN) > 1:
        raise error("only one input can come from standard input (-)")


def load_json(source: Union[str, TextIO], path: str, error: Type[Exception]) -> Any:
    """Parse JSON text or an open input, as every analysis reads its files.

    A document nested thousands of levels deep exhausts the parser's
    recursion and ended in a RecursionError traceback; it raises the
    analysis's own ``error`` instead. Malformed JSON still raises
    ``json.JSONDecodeError``, for the caller to report in its own words.
    """
    text = source if isinstance(source, str) else source.read()
    try:
        return json.loads(text)
    except RecursionError:
        raise error(
            "%s is nested too deeply to read as JSON" % input_name(path)
        ) from None


def starter_bytes(kind: str) -> bytes:
    """The starter spec for ``kind``, exactly as shipped."""
    for name, filename, _, _ in STARTERS:
        if name == kind:
            return (
                resources.files("gtmkit")
                .joinpath("templates")
                .joinpath(filename)
                .read_bytes()
            )
    raise KeyError(kind)


def _usage(prog: str = "gtmkit") -> str:
    """The listing, naming the front door ``prog`` as the user typed it."""
    width = max(len(name) for name in [*(n for n, _, _ in ANALYSES), "init"])
    lines = [
        "gtmkit %s: go-to-market analysis with explicit assumptions." % __version__,
        "",
        "usage: %s <analysis> [arguments...]" % prog,
        "       %s init <kind> [--out FILE] [--force]" % prog,
        "       %s --version" % prog,
        "",
        "Analyses:",
    ]
    for name, summary, example in ANALYSES:
        lines.append("  %s  %s" % (name.ljust(width), summary))
        lines.append("  %s  e.g. %s %s %s" % (" " * width, prog, name, example))
    lines.extend(
        [
            "",
            "Starter specs:",
            "  %s  Print a starter spec to edit: %s"
            % ("init".ljust(width), ", ".join(kind for kind, _, _, _ in STARTERS)),
            "  %s  e.g. %s init value-case --out case.json" % (" " * width, prog),
            "",
            "Each analysis takes its own arguments: %s <analysis> --help." % prog,
            "Every analysis also runs as python3 -m gtmkit.<analysis>.",
        ]
    )
    return "\n".join(lines) + "\n"


def _init(argv: Sequence[str], prog: str = "gtmkit") -> int:
    """``gtmkit init``; ``prog`` is the front door as typed, for every message."""
    command = "%s init" % prog
    kinds = "\n".join(
        "  %-11s %s" % (kind, summary.format(prog=prog))
        for kind, _, summary, _ in STARTERS
    )
    parser = argparse.ArgumentParser(
        prog=command,
        description=(
            "Print a starter spec to stdout, or write it with --out. Each "
            "starter is a complete worked example that validates as shipped; "
            "replace its numbers and sources with your own."
        ),
        epilog="kinds:\n" + kinds,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "kind",
        type=lambda kind: INIT_ALIASES.get(kind, kind),
        choices=[kind for kind, _, _, _ in STARTERS],
        help="which starter (valuecase and qualify also work)",
    )
    parser.add_argument(
        "--out", metavar="FILE", help="write the starter to FILE instead of stdout"
    )
    parser.add_argument(
        "--force", action="store_true", help="overwrite FILE if it already exists"
    )
    args = parser.parse_args(list(argv))
    data = starter_bytes(args.kind)

    if args.out is None:
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is None:  # a replaced stdout, e.g. under a test harness
            sys.stdout.write(data.decode("utf-8"))
        else:
            # Bytes, not text, so the starter arrives exactly as shipped
            # whatever the console encoding.
            sys.stdout.flush()
            buffer.write(data)
            buffer.flush()
        return 0

    if os.path.isdir(args.out):
        # No flag can write a file over a directory, so --force is not offered.
        sys.stderr.write(
            "%s: cannot write %s: %s\n" % (command, args.out, os.strerror(errno.EISDIR))
        )
        return 1
    try:
        # "x" fails atomically if the file exists, so a starter can never
        # silently replace a spec somebody has been editing.
        with open(args.out, "wb" if args.force else "xb") as handle:
            handle.write(data)
    except FileExistsError:
        sys.stderr.write(
            "%s: %s already exists; pass --force to overwrite it\n"
            % (command, args.out)
        )
        return 1
    except OSError as exc:
        sys.stderr.write(
            "%s: cannot write %s: %s\n" % (command, args.out, exc.strerror or exc)
        )
        return 1

    follow_up = next(cmd for kind, _, _, cmd in STARTERS if kind == args.kind)
    shown = '"%s"' % args.out if " " in args.out else args.out
    sys.stderr.write(
        "wrote %s. Edit it, then run: %s\n"
        % (args.out, follow_up.format(prog=prog, path=shown))
    )
    return 0


def main(argv: Optional[Sequence[str]] = None, prog: str = "gtmkit") -> int:
    """Run the front door. ``prog`` is how it was invoked: the listing, every
    error and the command ``init`` suggests next name it, so a clone without
    pip is never told to run a ``gtmkit`` it does not have."""
    return run(_front_door, argv, prog)


def _front_door(argv: Optional[Sequence[str]] = None, prog: str = "gtmkit") -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    names = [name for name, _, _ in ANALYSES]
    if len(args) == 2 and args[0] == "help":
        # "gtmkit help sizing" is "gtmkit sizing --help", not the listing.
        args = [args[1], "--help"]
    if not args or args[0] in ("-h", "--help", "help"):
        sys.stdout.write(_usage(prog))
        return 0
    if args[0] in ("-V", "--version") or args[1:] in (["--version"], ["-V"]):
        sys.stdout.write("gtmkit %s\n" % __version__)
        return 0
    command, rest = ANALYSIS_ALIASES.get(args[0], args[0]), args[1:]
    if command == "init":
        return _init(rest, prog)

    if command not in names:
        if command.startswith("-"):
            problem = "expected an analysis name first, got %r." % command
        else:
            problem = "unknown analysis %r." % command
            close = difflib.get_close_matches(command, [*names, "init"], n=1)
            if close:
                problem += " Did you mean %r?" % close[0]
        sys.stderr.write(
            "%s: %s\nValid analyses: %s.\nAlso: init, --version, --help.\n"
            % (prog, problem, ", ".join(names))
        )
        return 2

    module = importlib.import_module("gtmkit.%s" % command)
    result = module.main(rest, prog="%s %s" % (prog, command))
    return 0 if result is None else int(result)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
