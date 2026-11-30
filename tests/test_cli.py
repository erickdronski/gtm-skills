"""Tests for the ``gtmkit`` front door and ``gtmkit init``.

The front door must add nothing to an analysis: the same arguments reach the
same ``main()`` whichever spelling a user types. These tests pin that, plus
the promises ``gtmkit init`` makes to someone who installed with pip and has
no clone: the starter is exactly the shipped example, it validates as
printed, and it never overwrites a file somebody has been editing.
"""

import contextlib
import errno
import importlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from gtmkit import __version__, cli, qualify, sizing, valuecase
from tools import validate_skills

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NORTHWIND = os.path.join(
    REPO_ROOT, "examples", "value-case", "northwind-support-deflection.json"
)
ANALYSIS_NAMES = [name for name, _, _ in cli.ANALYSES]
KINDS = [kind for kind, _, _, _ in cli.STARTERS]


def run(argv):
    """Run the front door in-process; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as exc:  # argparse exits on usage errors and --help
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def run_module(*args):
    """Run ``python -m ...`` from the repository root, as a user would."""
    return subprocess.run(
        [sys.executable, *args],
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


class TestListing(unittest.TestCase):
    def test_no_arguments_lists_every_analysis_with_an_example(self):
        code, out, _ = run([])
        self.assertEqual(code, 0)
        for name, summary, example in cli.ANALYSES:
            with self.subTest(analysis=name):
                self.assertIn(summary, out)
                self.assertIn("gtmkit %s %s" % (name, example), out)
        self.assertIn("gtmkit init value-case", out)

    def test_help_is_the_same_listing(self):
        self.assertEqual(run(["--help"]), run([]))
        self.assertEqual(run(["-h"]), run([]))

    def test_the_analyses_are_exactly_the_runnable_modules(self):
        self.assertEqual(
            sorted(ANALYSIS_NAMES),
            [
                "funnel",
                "pipeline",
                "pricing",
                "qualify",
                "scoring",
                "sizing",
                "valuecase",
            ],
        )
        for name in ANALYSIS_NAMES:
            with self.subTest(analysis=name):
                self.assertTrue(validate_skills.module_is_runnable(name))

    def test_every_listed_example_uses_flags_the_analysis_accepts(self):
        for name, _, example in cli.ANALYSES:
            with self.subTest(analysis=name):
                command = "gtmkit %s %s" % (name, example)
                self.assertEqual(validate_skills.command_problems(command), [])

    def test_version(self):
        self.assertEqual(run(["--version"]), (0, "gtmkit %s\n" % __version__, ""))
        self.assertEqual(run(["-V"])[1], "gtmkit %s\n" % __version__)


class TestDispatch(unittest.TestCase):
    def test_remaining_arguments_reach_main_unchanged(self):
        argv = ["my case.json", "--format", "json", "--out", "x y.md", "--"]
        for name in ANALYSIS_NAMES:
            module = importlib.import_module("gtmkit.%s" % name)
            with (
                self.subTest(analysis=name),
                mock.patch.object(module, "main", return_value=0) as fake,
            ):
                self.assertEqual(run([name, *argv])[0], 0)
                fake.assert_called_once_with(argv, prog="gtmkit %s" % name)

    def test_exit_code_comes_from_the_analysis(self):
        with mock.patch.object(valuecase, "main", return_value=2):
            self.assertEqual(run(["valuecase", "x.json"])[0], 2)
        with mock.patch.object(valuecase, "main", return_value=None):
            self.assertEqual(run(["valuecase", "x.json"])[0], 0)

    def test_real_dispatch_runs_the_analysis(self):
        code, out, _ = run(["valuecase", NORTHWIND, "--check"])
        self.assertEqual(code, 0)
        self.assertIn("is valid: 3 driver(s), 3 cost line(s)", out)

    def test_funnel_exit_codes_track_verified_feasibility(self):
        args = [
            "funnel",
            "--target-revenue",
            "10000",
            "--acv",
            "1000",
            "--stage",
            "lead:0.5",
            "--format",
            "json",
        ]
        for ceiling, expected_code, feasible in (
            ([], 0, None),
            (["--audience-ceiling", "20"], 0, True),
            (["--audience-ceiling", "0"], 1, False),
        ):
            with self.subTest(ceiling=ceiling):
                code, out, err = run(args + ceiling)
                self.assertEqual((code, err), (expected_code, ""))
                self.assertIs(json.loads(out)["feasible"], feasible)

    def test_invalid_funnel_cost_flags_exit_before_printing_a_plan(self):
        args = [
            "funnel",
            "--target-revenue",
            "10000",
            "--acv",
            "1000",
            "--stage",
            "lead:0.5",
        ]
        for option, value, needle in (
            ("--cost-per-unit", "-2", "nonnegative"),
            ("--cpm", "-2", "nonnegative"),
            ("--cpm", "nan", "argument --cpm: 'nan' is not a number"),
            ("--audience-ceiling", "-1", "nonnegative"),
        ):
            with self.subTest(option=option, value=value):
                code, out, err = run([*args, option, value])
                self.assertEqual((code, out), (2, ""))
                self.assertIn(needle, err)
                self.assertNotIn("Traceback", err)

    def test_non_finite_numbers_are_usage_errors_in_every_analysis(self):
        # A pipeline target of nan printed "£nan to go" and exited 0; a deal
        # amount of NaN printed "$nan".
        pipeline = [
            "pipeline",
            os.path.join(REPO_ROOT, "examples", "pipeline", "pipeline.csv"),
            "--as-of",
            "2026-10-06",
        ]
        funnel = ["funnel", "--acv", "1000", "--stage", "lead:0.5"]
        for argv in (
            [*pipeline, "--target", "nan"],
            [*pipeline, "--target", "inf"],
            [*pipeline, "--period-end", "2026-12-31", "--closed=-inf"],
            [*funnel, "--target-revenue", "inf"],
            [*funnel, "--target-revenue", "10000", "--win-rate", "nan"],
        ):
            with self.subTest(argv=argv[-2:]):
                code, out, err = run(argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("is not a number", err)
                self.assertNotIn("nan", out)
        with open(
            os.path.join(REPO_ROOT, "examples", "deal", "kestrel-expansion.json"),
            encoding="utf-8",
        ) as handle:
            deal = json.load(handle)
        for amount in (float("nan"), float("inf"), 10**400):
            with (
                self.subTest(amount=str(amount)[:8]),
                tempfile.TemporaryDirectory() as tmp,
            ):
                path = os.path.join(tmp, "deal.json")
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(dict(deal, amount=amount), handle)
                code, out, err = run(["qualify", path])
                self.assertEqual((code, out), (2, ""))
                self.assertIn("'amount' must be a positive finite number", err)

    def test_amount_arguments_read_like_file_values(self):
        args = ["funnel", "--acv", "$45,000", "--stage", "lead:0.5"]
        code, out, _ = run([*args, "--target-revenue", "4,000,000"])
        self.assertEqual(code, 0)
        self.assertIn("To land $4M at an ACV of $45k, 89 deals must close", out)
        code, _, err = run([*args, "--target-revenue", "4.000.000"])
        self.assertEqual(code, 2)
        self.assertIn("groups thousands with points", err)

    def test_analysis_usage_errors_keep_their_exit_code(self):
        self.assertEqual(run(["sizing", "--no-such-flag"])[0], 2)

    def test_unknown_analysis_exits_2_with_the_valid_names(self):
        code, out, err = run(["valuecas", "case.json"])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")
        self.assertIn("unknown analysis 'valuecas'", err)
        self.assertIn("Did you mean 'valuecase'?", err)
        for name in ANALYSIS_NAMES:
            self.assertIn(name, err)

    def test_starter_and_analysis_names_work_in_either_place(self):
        code, out, _ = run(["value-case", NORTHWIND, "--check"])
        self.assertEqual(code, 0)
        self.assertIn("is valid", out)
        for alias, kind in (("valuecase", "value-case"), ("qualify", "deal")):
            with self.subTest(alias=alias), tempfile.TemporaryDirectory() as tmp:
                target = os.path.join(tmp, "starter.json")
                self.assertEqual(run(["init", alias, "--out", target])[0], 0)
                with open(target, "rb") as handle:
                    self.assertEqual(handle.read(), cli.starter_bytes(kind))

    def test_help_and_version_after_an_analysis(self):
        code, out, _ = run(["help", "sizing"])
        self.assertEqual(code, 0)
        self.assertIn("usage: gtmkit sizing", out)
        self.assertEqual(
            run(["sizing", "--version"])[:2], (0, "gtmkit %s\n" % __version__)
        )

    def test_an_option_in_place_of_the_analysis_exits_2(self):
        code, _, err = run(["--format", "json"])
        self.assertEqual(code, 2)
        self.assertIn("expected an analysis name first", err)

    def test_python_dash_m_gtmkit_is_the_front_door(self):
        result = run_module("-m", "gtmkit", "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode().strip(), "gtmkit %s" % __version__)

    def test_modules_still_run_directly(self):
        result = run_module("-m", "gtmkit.valuecase", NORTHWIND, "--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"is valid", result.stdout)


class TestUsageNames(unittest.TestCase):
    """Usage and errors name the command the user typed, however they typed it."""

    def test_help_names_the_front_door_command(self):
        for name in ANALYSIS_NAMES:
            with self.subTest(analysis=name):
                code, out, _ = run([name, "--help"])
                self.assertEqual(code, 0)
                self.assertTrue(out.startswith("usage: gtmkit %s " % name), out)
                self.assertNotIn("python3 -m", out.split("\n\n", 1)[0])

    def test_a_usage_error_names_the_front_door_command(self):
        code, _, err = run(["valuecase"])
        self.assertEqual(code, 2)
        self.assertTrue(err.startswith("usage: gtmkit valuecase "), err)
        self.assertIn("gtmkit valuecase: error: the following arguments", err)
        self.assertEqual(
            run(["init", "--help"])[1].split(" [", 1)[0], "usage: gtmkit init"
        )

    def test_python_dash_m_gtmkit_names_itself(self):
        for args in (("valuecase", "--help"), ("init", "--help")):
            with self.subTest(args=args):
                result = run_module("-m", "gtmkit", *args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(
                    result.stdout.startswith(
                        ("usage: python3 -m gtmkit %s " % args[0]).encode()
                    ),
                    result.stdout,
                )

    def test_python_dash_m_gtmkit_names_itself_in_its_own_messages(self):
        """The listing and the unknown-analysis error are the front door's own
        text, not argparse's, and must name the command as typed too."""
        listing = run_module("-m", "gtmkit").stdout.decode()
        self.assertIn("usage: python3 -m gtmkit <analysis> [arguments...]", listing)
        self.assertIn("       python3 -m gtmkit init <kind>", listing)
        self.assertIn("e.g. python3 -m gtmkit valuecase case.json", listing)
        self.assertIn("python3 -m gtmkit <analysis> --help", listing)
        self.assertNotRegex(
            listing.replace("python3 -m gtmkit", ""),
            r"\bgtmkit (<|init|valuecase|--version)",
        )
        result = run_module("-m", "gtmkit", "valuecas", "case.json")
        self.assertEqual(result.returncode, 2)
        self.assertTrue(
            result.stderr.startswith(b"python3 -m gtmkit: unknown analysis"),
            result.stderr,
        )

    def test_init_from_a_clone_names_a_command_the_clone_can_run(self):
        """`python3 -m gtmkit init` used to say "then run: gtmkit qualify",
        which a clone without pip does not have."""
        env = dict(os.environ, PYTHONPATH=REPO_ROOT)

        def lines(raw):
            # Windows writes "\r\n" to a piped stderr; compare the text.
            return raw.decode().replace("\r\n", "\n")

        with tempfile.TemporaryDirectory() as work:

            def python(*args):
                return subprocess.run(
                    [sys.executable, *args],
                    cwd=work,
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                )

            told = {
                "value-case": "python3 -m gtmkit valuecase case.json --check",
                "deal": "python3 -m gtmkit qualify deal.json",
                "sizing": "python3 -m gtmkit sizing --spec sizing.json",
            }
            for kind, command in told.items():
                with self.subTest(kind=kind):
                    out = command.split()[-2 if kind == "value-case" else -1]
                    result = python("-m", "gtmkit", "init", kind, "--out", out)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        lines(result.stderr),
                        "wrote %s. Edit it, then run: %s\n" % (out, command),
                    )
                    # The suggestion runs, spelled with this interpreter.
                    ran = python(*command.split()[1:])
                    self.assertEqual(ran.returncode, 0, ran.stderr)
                    again = python("-m", "gtmkit", "init", kind, "--out", out)
                    self.assertEqual(
                        lines(again.stderr),
                        "python3 -m gtmkit init: %s already exists; pass --force "
                        "to overwrite it\n" % out,
                    )
            directory = python("-m", "gtmkit", "init", "deal", "--out", ".")
            self.assertTrue(
                directory.stderr.startswith(b"python3 -m gtmkit init: cannot write ."),
                directory.stderr,
            )
            epilog = python("-m", "gtmkit", "init", "--help").stdout.decode()
            self.assertIn("for `python3 -m gtmkit qualify`", epilog)

    def test_a_module_run_directly_keeps_its_own_name(self):
        result = run_module("-m", "gtmkit.valuecase", "--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(
            result.stdout.startswith(b"usage: python3 -m gtmkit.valuecase ")
        )


class TestInit(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def test_prints_each_starter_exactly(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                code, out, err = run(["init", kind])
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out, cli.starter_bytes(kind).decode("utf-8"))

    def test_stdout_carries_the_exact_bytes(self):
        result = run_module("-m", "gtmkit", "init", "value-case")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, cli.starter_bytes("value-case"))

    def test_out_writes_the_file_and_names_the_next_command(self):
        target = self.path("case.json")
        code, out, err = run(["init", "value-case", "--out", target])
        self.assertEqual((code, out), (0, ""))
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), cli.starter_bytes("value-case"))
        self.assertIn("gtmkit valuecase", err)

    def test_refuses_to_overwrite_without_force(self):
        target = self.path("case.json")
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("my edits")
        code, _, err = run(["init", "value-case", "--out", target])
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        self.assertIn("--force", err)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "my edits")

        code, _, _ = run(["init", "value-case", "--out", target, "--force"])
        self.assertEqual(code, 0)
        with open(target, "rb") as handle:
            self.assertEqual(handle.read(), cli.starter_bytes("value-case"))

    def test_unwritable_destination_is_reported(self):
        code, _, err = run(["init", "deal", "--out", self.tmp.name, "--force"])
        self.assertEqual(code, 1)
        self.assertIn("cannot write", err)

    def test_a_directory_is_refused_without_offering_force(self):
        """--force cannot write over a directory, so it must not be suggested."""
        expected = "gtmkit init: cannot write %s: %s\n" % (
            self.tmp.name,
            os.strerror(errno.EISDIR),
        )
        for extra in ([], ["--force"]):
            with self.subTest(extra=extra):
                code, out, err = run(["init", "sizing", "--out", self.tmp.name, *extra])
                self.assertEqual((code, out, err), (1, "", expected))

    def test_a_missing_folder_reads_like_the_analyses_out_error(self):
        target = self.path(os.path.join("missing", "deal.json"))
        code, _, err = run(["init", "deal", "--out", target])
        self.assertEqual(code, 1)
        self.assertEqual(
            err, "gtmkit init: cannot write %s: No such file or directory\n" % target
        )

    def test_unknown_or_missing_kind_is_a_usage_error(self):
        self.assertEqual(run(["init", "pricing"])[0], 2)
        self.assertEqual(run(["init"])[0], 2)

    def test_value_case_starter_passes_check(self):
        target = self.path("case.json")
        self.assertEqual(run(["init", "value-case", "--out", target])[0], 0)
        code, out, _ = run(["valuecase", target, "--check"])
        self.assertEqual(code, 0)
        self.assertIn("is valid", out)

    def test_deal_starter_runs(self):
        target = self.path("deal.json")
        self.assertEqual(run(["init", "deal", "--out", target])[0], 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(qualify.main([target]), 0)
        self.assertIn("## Verdict", out.getvalue())

    def test_sizing_starter_runs(self):
        target = self.path("market.json")
        self.assertEqual(run(["init", "sizing", "--out", target])[0], 0)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(sizing.main(["--spec", target]), 0)
        self.assertTrue(out.getvalue().strip())


def example(*parts):
    return os.path.join(REPO_ROOT, "examples", *parts)


# Arguments that make each analysis with an --out option produce output.
WRITERS = {
    "valuecase": [NORTHWIND],
    "scoring": [
        "--rubric",
        example("icp", "rubric.json"),
        "--records",
        example("icp", "accounts.csv"),
    ],
    "sizing": ["--spec", example("sizing", "agent-observability-na.json")],
    "pricing": ["--responses", example("pricing", "responses.csv")],
    "qualify": [example("deal", "kestrel-expansion.json")],
    "pipeline": [
        example("pipeline", "pipeline.csv"),
        "--stages",
        example("pipeline", "stages.json"),
        "--target",
        "1200000",
        "--as-of",
        "2026-10-06",
    ],
    # Without --out until this release; CHANGELOG 0.4.0 said every analysis
    # had one.
    "funnel": [
        "--target-revenue",
        "4000000",
        "--acv",
        "45000",
        "--stage",
        "mql:0.25",
        "--audience-ceiling",
        "40000000",
    ],
}


class TestUnreadableInput(unittest.TestCase):
    """An input file that is not UTF-8, or not a file at all, is one line and
    exit 2 in every analysis, as in valuecase, never a traceback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def utf16(self, *parts):
        """A copy of an example file as PowerShell 5's ``>`` writes it."""
        target = os.path.join(self.tmp.name, "utf16-" + parts[-1])
        with open(example(*parts), encoding="utf-8") as handle:
            text = handle.read()
        with open(target, "w", encoding="utf-16") as handle:
            handle.write(text)
        return target

    def cases(self, bad):
        """Each analysis's arguments with one input replaced by ``bad``(kind)."""
        rubric = example("icp", "rubric.json")
        accounts = example("icp", "accounts.csv")
        stages = example("pipeline", "stages.json")
        deals = example("pipeline", "pipeline.csv")
        meddpicc = os.path.join(
            REPO_ROOT, "skills", "deal-qualification", "assets", "meddpicc-rubric.json"
        )
        return {
            "valuecase spec": [
                "valuecase",
                bad("value-case", "northwind-support-deflection.json"),
            ],
            "qualify deal": ["qualify", bad("deal", "kestrel-expansion.json")],
            "qualify --rubric": [
                "qualify",
                example("deal", "kestrel-expansion.json"),
                "--rubric",
                bad(meddpicc),
            ],
            "sizing --spec": [
                "sizing",
                "--spec",
                bad("sizing", "agent-observability-na.json"),
            ],
            "pricing --responses": [
                "pricing",
                "--responses",
                bad("pricing", "responses.csv"),
            ],
            "scoring --rubric": [
                "scoring",
                "--rubric",
                bad("icp", "rubric.json"),
                "--records",
                accounts,
            ],
            "scoring --records": [
                "scoring",
                "--rubric",
                rubric,
                "--records",
                bad("icp", "accounts.csv"),
            ],
            "pipeline records": [
                "pipeline",
                bad("pipeline", "pipeline.csv"),
                "--stages",
                stages,
            ],
            "pipeline --stages": [
                "pipeline",
                deals,
                "--stages",
                bad("pipeline", "stages.json"),
            ],
        }

    def assert_one_line(self, argv, expected):
        code, out, err = run(argv)
        self.assertEqual((code, out), (2, ""), err)
        self.assertEqual(err.count("\n"), 1, err)
        self.assertIn(expected, err)

    def test_a_file_that_is_not_utf8(self):
        def bad(*parts):
            if len(parts) == 1:  # a path already
                target = os.path.join(
                    self.tmp.name, "utf16-" + os.path.basename(parts[0])
                )
                with open(parts[0], encoding="utf-8") as handle:
                    text = handle.read()
                with open(target, "w", encoding="utf-16") as handle:
                    handle.write(text)
                return target
            return self.utf16(*parts)

        for name, argv in self.cases(bad).items():
            path = next(a for a in argv if os.path.basename(a).startswith("utf16-"))
            with self.subTest(case=name):
                self.assert_one_line(argv, "%s is not UTF-8 text" % path)

    def test_utf16_without_a_byte_order_mark(self):
        """UTF-16 without a byte-order mark decodes as UTF-8 full of NULs, so
        the decoder never objected: on Python 3.9 the CSV inputs ended in a
        traceback, and on 3.11 and later they misread the file."""

        def bad(*parts):
            source = parts[0] if len(parts) == 1 else example(*parts)
            name = "utf16le-" + os.path.basename(source)
            target = os.path.join(self.tmp.name, name)
            with open(source, encoding="utf-8") as handle:
                text = handle.read()
            with open(target, "wb") as handle:
                handle.write(text.encode("utf-16-le"))
            return target

        for name, argv in self.cases(bad).items():
            path = next(a for a in argv if os.path.basename(a).startswith("utf16le-"))
            with self.subTest(case=name):
                self.assert_one_line(
                    argv, "%s is not UTF-8 text: %s" % (path, cli.NUL_TEXT)
                )

    def test_a_csv_the_csv_module_cannot_parse(self):
        """A field over the csv module's size limit raised _csv.Error from
        inside the analysis; it is now the analysis's own one-line error."""

        def bad(*parts):
            source = parts[0] if len(parts) == 1 else example(*parts)
            target = os.path.join(self.tmp.name, "huge-" + os.path.basename(source))
            with open(source, encoding="utf-8") as handle:
                header = handle.readline()
            with open(target, "w", encoding="utf-8", newline="") as handle:
                handle.write(header + "x" * 200000 + "\n")
            return target

        csv_inputs = ("pricing --responses", "scoring --records", "pipeline records")
        cases = {k: v for k, v in self.cases(bad).items() if k in csv_inputs}
        self.assertEqual(sorted(cases), sorted(csv_inputs))
        for name, argv in cases.items():
            path = next(a for a in argv if os.path.basename(a).startswith("huge-"))
            with self.subTest(case=name):
                self.assert_one_line(
                    argv, "%s is not valid CSV: field larger than field limit" % path
                )

    def test_a_directory(self):
        folder = os.path.join(self.tmp.name, "a folder")
        os.mkdir(folder)
        for name, argv in self.cases(lambda *parts: folder).items():
            with self.subTest(case=name):
                self.assert_one_line(argv, "cannot read %s" % folder)


class TestOut(unittest.TestCase):
    """Every --out reports a file it cannot write; none raises a traceback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_every_analysis_with_out_is_covered(self):
        with_out = [
            name
            for name in ANALYSIS_NAMES
            if "--out" in (validate_skills.module_flags(name) or ())
        ]
        self.assertEqual(sorted(with_out), sorted(WRITERS))

    def test_a_missing_directory_is_one_line_and_exit_1(self):
        for name, args in WRITERS.items():
            target = os.path.join(self.tmp.name, "missing", "%s.out" % name)
            with self.subTest(analysis=name):
                code, out, err = run([name, *args, "--out", target])
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertEqual(
                    err, "error: cannot write %s: No such file or directory\n" % target
                )
                self.assertFalse(os.path.exists(target))

    def test_writes_the_file_and_says_where(self):
        for name, args in WRITERS.items():
            target = os.path.join(self.tmp.name, "%s.out" % name)
            with self.subTest(analysis=name):
                code, out, err = run([name, *args, "--out", target])
                self.assertEqual((code, out, err), (0, "", "wrote %s\n" % target))
                with open(target, encoding="utf-8") as handle:
                    self.assertTrue(handle.read().strip())

    def test_emit_prints_without_a_destination(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.emit("text", None), 0)
        self.assertEqual(out.getvalue(), "text\n")


class TestHelp(unittest.TestCase):
    """Fifteen options printed no help at all (the funnel's --target-revenue,
    --audience-ceiling and --currency among them). Every option of every
    analysis, and of init, now says what it takes."""

    def parser_of(self, main):
        import argparse

        captured = []

        class Captured(Exception):
            pass

        def capture(parser, *args, **kwargs):
            captured.append(parser)
            raise Captured

        patch = mock.patch.object(argparse.ArgumentParser, "parse_args", capture)
        with patch, self.assertRaises(Captured):
            main([])
        return captured[0]

    def test_every_analysis_help_lists_the_exit_statuses(self):
        for name in ANALYSIS_NAMES:
            with self.subTest(analysis=name):
                code, out, _ = run([name, "--help"])
                self.assertEqual(code, 0)
                flat = " ".join(out.split())
                self.assertIn("exit status: 0 the analysis ran; 1", flat)
                self.assertIn("2 the input or arguments are invalid", flat)
        _, out, _ = run(["funnel", "--help"])
        self.assertIn(
            "1 the plan needs more audience than --audience-ceiling, or the output",
            " ".join(out.split()),
        )

    def test_every_option_has_help(self):
        mains = {
            name: importlib.import_module("gtmkit.%s" % name).main
            for name in ANALYSIS_NAMES
        }
        mains["init"] = cli._init
        for name, main in mains.items():
            parser = self.parser_of(main)
            for action in parser._actions:
                with self.subTest(analysis=name, option=action.dest):
                    self.assertTrue(
                        action.help, "%s %s has no help" % (name, action.dest)
                    )


class TestMainInputArgument(unittest.TestCase):
    """valuecase, qualify and pipeline took their input as an argument, while
    sizing, pricing and scoring took it only as --spec, --responses and
    --records. Every analysis with an input file now takes it as an argument,
    and the three options still work."""

    # (analysis, its main input, the option that also gives it, other args)
    CASES = (
        ("sizing", example("sizing", "agent-observability-na.json"), "--spec", []),
        ("pricing", example("pricing", "responses.csv"), "--responses", []),
        (
            "scoring",
            example("icp", "accounts.csv"),
            "--records",
            ["--rubric", example("icp", "rubric.json")],
        ),
    )

    def test_the_argument_and_the_option_give_the_same_output(self):
        for name, path, option, extra in self.CASES:
            with self.subTest(analysis=name):
                code, out, err = run([name, path, *extra])
                self.assertEqual((code, err), (0, ""))
                self.assertTrue(out.startswith("# "), out)
                self.assertEqual(run([name, option, path, *extra]), (0, out, ""))

    def test_given_both_ways_or_neither_is_a_usage_error(self):
        for name, path, option, extra in self.CASES:
            argument = option.lstrip("-")
            with self.subTest(analysis=name):
                code, out, err = run([name, path, option, path, *extra])
                self.assertEqual((code, out), (2, ""))
                self.assertIn(
                    "error: %s given twice, as an argument and with %s"
                    % (argument, option),
                    err,
                )
                code, out, err = run([name, *extra])
                self.assertEqual((code, out), (2, ""))
                self.assertIn(
                    "error: the following arguments are required: %s (or %s %s)"
                    % (argument, option, argument.upper()),
                    err,
                )

    def test_every_analysis_with_an_input_file_takes_it_as_an_argument(self):
        helper = TestHelp()
        for name in ANALYSIS_NAMES:
            parser = helper.parser_of(importlib.import_module("gtmkit.%s" % name).main)
            positionals = [a.dest for a in parser._actions if not a.option_strings]
            with self.subTest(analysis=name):
                # The funnel's input is its flags: there is no file to name.
                self.assertEqual(len(positionals), 0 if name == "funnel" else 1)


class TestByteOrderMark(unittest.TestCase):
    """Notepad's "UTF-8 with BOM" and PowerShell 5's Out-File -Encoding utf8
    write a byte-order mark, and every JSON input was refused with
    "Unexpected UTF-8 BOM". A copy with the mark must give identical output."""

    def test_every_shipped_example_reads_the_same_with_a_bom(self):
        with tempfile.TemporaryDirectory() as tmp:

            def bom(*parts):
                target = os.path.join(tmp, "bom-" + parts[-1])
                with open(example(*parts), "rb") as handle:
                    data = handle.read()
                with open(target, "wb") as handle:
                    handle.write(b"\xef\xbb\xbf" + data)
                return target

            rubric = os.path.join(
                REPO_ROOT,
                "skills",
                "deal-qualification",
                "assets",
                "meddpicc-rubric.json",
            )
            bom_rubric = os.path.join(tmp, "bom-meddpicc.json")
            with open(rubric, "rb") as src, open(bom_rubric, "wb") as dst:
                dst.write(b"\xef\xbb\xbf" + src.read())
            pairs = {
                "valuecase": (
                    [NORTHWIND],
                    [bom("value-case", "northwind-support-deflection.json")],
                ),
                "sizing": (
                    ["--spec", example("sizing", "agent-observability-na.json")],
                    ["--spec", bom("sizing", "agent-observability-na.json")],
                ),
                "qualify": (
                    [example("deal", "kestrel-expansion.json"), "--rubric", rubric],
                    [bom("deal", "kestrel-expansion.json"), "--rubric", bom_rubric],
                ),
                "scoring": (
                    ["--rubric", example("icp", "rubric.json")],
                    ["--rubric", bom("icp", "rubric.json")],
                ),
                "pipeline": (
                    ["--stages", example("pipeline", "stages.json")],
                    ["--stages", bom("pipeline", "stages.json")],
                ),
            }
            extra = {
                "scoring": ["--records", example("icp", "accounts.csv")],
                "pipeline": [
                    example("pipeline", "pipeline.csv"),
                    "--as-of",
                    "2026-10-06",
                ],
                "qualify": ["--as-of", "2026-10-06"],
            }
            for name, (plain, marked) in pairs.items():
                with self.subTest(analysis=name):
                    expected = run([name, *plain, *extra.get(name, [])])
                    got = run([name, *marked, *extra.get(name, [])])
                    self.assertEqual(expected[0], 0, expected[2])
                    self.assertEqual(got[0], 0, got[2])
                    self.assertEqual(got[1], expected[1])


class TestStreams(unittest.TestCase):
    """A reader that stops early, Ctrl-C, a closed or non-UTF-8 standard output,
    and a bug in gtmkit each ended in a traceback. Each is now one line on
    stderr and its own exit status, whichever way the command is started."""

    def child(self, *args, **kwargs):
        env = dict(os.environ, PYTHONPATH=REPO_ROOT, PYTHONDONTWRITEBYTECODE="1")
        env.update(kwargs.pop("env", {}))
        proc = subprocess.Popen(
            [sys.executable, *args],
            cwd=REPO_ROOT,
            env=env,
            stdout=kwargs.pop("stdout", subprocess.PIPE),
            stderr=subprocess.PIPE,
            **kwargs,
        )
        self.addCleanup(self.reap, proc)
        return proc

    @staticmethod
    def reap(proc):
        """Never leave a child running or a pipe open, even when a test fails."""
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    def big_case(self, tmp):
        # Enough drivers that the JSON model is far larger than a pipe buffer.
        with open(NORTHWIND, encoding="utf-8") as handle:
            spec = json.load(handle)
        template = spec["drivers"][0]
        spec["drivers"] = []
        for i in range(150):
            driver = json.loads(json.dumps(template))
            driver["id"] = "d%d" % i
            spec["drivers"].append(driver)
        path = os.path.join(tmp, "big.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(spec, handle)
        return path

    @unittest.skipIf(
        os.name == "nt",
        "Windows reports a closed pipe at a point that depends on its buffering",
    )
    def test_a_reader_that_stops_early_is_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.big_case(tmp)
            for entry in (["-m", "gtmkit", "valuecase"], ["-m", "gtmkit.valuecase"]):
                with self.subTest(entry=entry):
                    proc = self.child(*entry, path, "--format", "json")
                    proc.stdout.readline()
                    proc.stdout.close()
                    err = proc.stderr.read().decode("utf-8")
                    proc.stderr.close()
                    self.assertEqual(proc.wait(timeout=60), cli.EXIT_BROKEN_PIPE, err)
                    self.assertEqual(err, "")

    @unittest.skipIf(os.name == "nt", "SIGINT cannot be sent to a child on Windows")
    def test_ctrl_c_is_one_line_and_exit_130(self):
        import signal

        code = (
            "import sys, time\n"
            "from gtmkit import cli\n"
            "def slow(argv=None, prog=None):\n"
            "    sys.stderr.write('ready\\n'); sys.stderr.flush(); time.sleep(30)\n"
            "raise SystemExit(cli.run(slow, prog='gtmkit pricing'))\n"
        )
        proc = self.child("-c", code)
        self.assertEqual(proc.stderr.readline(), b"ready\n")
        proc.send_signal(signal.SIGINT)
        _, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, cli.EXIT_INTERRUPTED)
        self.assertEqual(err.decode("utf-8"), "gtmkit pricing: interrupted\n")

    def test_redirected_output_is_utf8_whatever_the_locale(self):
        proc = self.child(
            "-m", "gtmkit", "valuecase", NORTHWIND, env={"PYTHONIOENCODING": "ascii"}
        )
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(err, b"")
        self.assertIn("## Headline", out.decode("utf-8"))
        self.assertIn("—", out.decode("utf-8"))

    def test_a_closed_stdout_is_one_line_and_exit_1(self):
        with mock.patch.object(sys, "stdout", None):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = cli.main(["valuecase", NORTHWIND])
        self.assertEqual(code, 1)
        self.assertEqual(
            err.getvalue(),
            "gtmkit: cannot write the output: standard output is closed; pass "
            "--out FILE to write it to a file\n",
        )

    def test_a_bug_is_reported_as_one_without_a_traceback(self):
        def broken(argv=None, prog=None):
            raise KeyError("oops")

        err = io.StringIO()
        with (
            contextlib.redirect_stderr(err),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("GTMKIT_DEBUG", None)
            code = cli.run(broken, [], prog="gtmkit sizing")
        self.assertEqual(code, cli.EXIT_INTERNAL)
        self.assertIn(
            "gtmkit sizing: internal error (KeyError: 'oops')", err.getvalue()
        )
        self.assertIn(cli.ISSUES_URL, err.getvalue())
        with (
            mock.patch.dict(os.environ, {"GTMKIT_DEBUG": "1"}),
            self.assertRaises(KeyError),
        ):
            cli.run(broken, [], prog="gtmkit sizing")

    def test_a_dash_reads_standard_input(self):
        # "gtmkit valuecase -" said "no such spec file: -", so an agent could
        # not pipe a spec it had built in memory.
        cases = (
            (["valuecase"], NORTHWIND),
            (["sizing", "--spec"], example("sizing", "agent-observability-na.json")),
            (
                ["scoring", "--rubric", example("icp", "rubric.json"), "--records"],
                example("icp", "accounts.csv"),
            ),
            (["pricing", "--responses"], example("pricing", "responses.csv")),
            (["qualify"], example("deal", "kestrel-expansion.json")),
        )
        for prefix, path in cases:
            with self.subTest(analysis=prefix[0]):
                extra = ["--as-of", "2026-10-06"] if prefix[0] == "qualify" else []
                with open(path, "rb") as handle:
                    data = handle.read()
                proc = self.child(
                    "-m", "gtmkit", *prefix, "-", *extra, stdin=subprocess.PIPE
                )
                out, err = proc.communicate(data, timeout=60)
                self.assertEqual(proc.returncode, 0, err)
                # Windows writes "\r\n" to a piped stdout; compare the text.
                text = out.decode("utf-8").replace("\r\n", "\n")
                self.assertEqual(text, run([*prefix, path, *extra])[1])

    def test_json_records_on_standard_input_are_read_as_json(self):
        proc = self.child(
            "-m",
            "gtmkit",
            "scoring",
            "--rubric",
            example("icp", "rubric.json"),
            "--records",
            "-",
            "--format",
            "json",
            stdin=subprocess.PIPE,
        )
        out, err = proc.communicate(b'[{"name": "A", "employees": 900}]', timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(json.loads(out)["results"][0]["record"]["name"], "A")

    def test_only_one_input_can_be_standard_input(self):
        for argv in (
            ["scoring", "--rubric", "-", "--records", "-"],
            ["pipeline", "-", "--stages", "-"],
            ["qualify", "-", "--rubric", "-"],
        ):
            with self.subTest(analysis=argv[0]):
                code, out, err = run(argv)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("only one input can come from standard input", err)

    def test_library_modules_say_they_are_not_commands(self):
        for name in ("evidence", "expr", "finance", "fmt", "numbers", "report"):
            with self.subTest(module=name):
                proc = self.child("-m", "gtmkit.%s" % name)
                out, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, 2)
                self.assertEqual(out, b"")
                self.assertIn(b"is a library module, not a command", err)

    def test_every_module_entry_point_goes_through_run(self):
        for name in ANALYSIS_NAMES:
            with self.subTest(module=name):
                path = os.path.join(REPO_ROOT, "gtmkit", "%s.py" % name)
                with open(path, encoding="utf-8") as handle:
                    self.assertIn("raise SystemExit(run(main))", handle.read())


if __name__ == "__main__":
    unittest.main()
