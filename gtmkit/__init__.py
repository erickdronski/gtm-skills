"""gtmkit — the deterministic core behind the gtm-skills pack.

Standard library only, Python 3.9+. No network access, no telemetry, nothing
that phones home. Everything here exists so that the numbers in a go-to-market
document come from tested code rather than from a language model's arithmetic.

Modules:

``finance``
    NPV, IRR, payback, break-even, and the summary block every business case
    leads with.
``evidence``
    The assumption ledger — what kind of number is this, and where did it come
    from. Rejects unfalsifiable sources at the door.
``expr``
    A small safe arithmetic evaluator so driver formulas stay readable without
    handing arbitrary code execution to a JSON file.
``valuecase``
    Ties the above together into an auditable business case with sensitivity,
    a floor case, and an evidence grade.
``funnel``
    Inverse funnel math: work backwards from a pipeline target to the spend and
    volume it actually requires.
``sizing``
    Bottom-up and top-down market sizing with a reconciliation between them.
``pricing``
    Van Westendorp price sensitivity and value-metric analysis.
``scoring``
    Weighted rubric scoring for ICP fit, deal qualification, and account health.
``qualify``
    MEDDPICC for one deal, with each answer's provenance kept apart from its
    score: confirmed versus stated versus assumed, stage-aware failure
    patterns, and the next thing to confirm.
``pipeline``
    Coverage against a target, a weighted forecast whose stage probabilities
    carry their sources, the commit view, hygiene flags, and concentration.
``report``
    The value case as one self-contained HTML file to share: headline,
    evidence grade, tornado, cash flow and the full ledger, light and dark.
``fmt``
    Executive-readable number and table formatting.
``numbers``
    The one strict reader for numbers in CSV and JSON inputs: a value with
    more than one reading ("19,50", "12.500") is refused, never guessed.
``cli``
    The ``gtmkit`` command. ``gtmkit <analysis> [args...]`` runs any analysis
    above with its arguments unchanged; ``gtmkit init <kind>`` prints a starter
    spec.

Every CLI is invoked the same way::

    python3 -m gtmkit.<module> --help

or, after ``pip install``, as ``gtmkit <module> --help``.
"""

__version__ = "0.4.2"

__all__ = [
    "cli",
    "evidence",
    "expr",
    "finance",
    "fmt",
    "funnel",
    "numbers",
    "pipeline",
    "pricing",
    "qualify",
    "report",
    "scoring",
    "sizing",
    "valuecase",
]
