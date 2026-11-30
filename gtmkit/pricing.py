"""Van Westendorp price sensitivity, computed properly and reported honestly.

The Price Sensitivity Meter asks four questions per respondent — at what price
is this *too cheap* (you'd doubt the quality), *cheap* (a bargain), *expensive*
(you'd have to think), and *too expensive* (you'd never buy) — then intersects
the resulting cumulative curves::

    python3 -m gtmkit.pricing examples/pricing/responses.csv

What this implementation does that most spreadsheet versions do not:

* **It validates monotonicity per respondent.** A response where "cheap" is
  higher than "expensive" is not data, it is a person who misread the question.
  Those rows are dropped and counted, rather than silently distorting every
  curve. In real survey data this is routinely 5-15% of responses, and leaving
  them in is the single most common reason two analysts get different answers
  from the same file.
* **It reports the sample size next to every number.** A Van Westendorp run on
  22 responses produces four decimal places of precision and none of the
  reliability, and the output says so.

A caution worth internalizing before you use the output: Van Westendorp
measures *stated* willingness to pay, in the absence of a competitor, a budget
cycle, or a procurement team. It tells you where the acceptable band is, not
what to charge. Treat the optimal price point as the center of a conversation,
not the answer to one.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .cli import emit, exit_epilog, main_input, open_input, run
from .fmt import fmt_count, fmt_currency, table
from .numbers import NumberError, parse_number

__all__ = ["PricingError", "analyze", "main"]

_COLUMNS = ("too_cheap", "cheap", "expensive", "too_expensive")


class PricingError(ValueError):
    """Raised for unusable response data."""


class Response:
    __slots__ = _COLUMNS

    def __init__(self, too_cheap, cheap, expensive, too_expensive):
        self.too_cheap = too_cheap
        self.cheap = cheap
        self.expensive = expensive
        self.too_expensive = too_expensive

    def is_monotonic(self) -> bool:
        return self.too_cheap <= self.cheap <= self.expensive <= self.too_expensive


def parse_responses(
    rows: Sequence[Dict[str, Any]], currency: Optional[str] = None
) -> Tuple[List[Response], List[Dict[str, Any]]]:
    """Split raw rows into valid responses and rejected rows with reasons.

    Prices go through :func:`gtmkit.numbers.parse_number`, so a currency
    symbol or the ``currency`` code is accepted and an answer written with a
    decimal comma ("19,50") is rejected and listed rather than read as 1950.
    """
    valid: List[Response] = []
    rejected: List[Dict[str, Any]] = []

    for index, row in enumerate(rows, start=1):
        missing = [c for c in _COLUMNS if c not in row]
        if missing:
            raise PricingError(
                "row %d is missing column(s): %s. Required columns are: %s"
                % (index, ", ".join(missing), ", ".join(_COLUMNS))
            )
        values = []
        problems = []
        for column in _COLUMNS:
            raw = row[column]
            if raw is None or not str(raw).strip():
                problems.append((column, "%s is blank" % column))
                continue
            try:
                values.append(parse_number(raw, currency))
            except NumberError as exc:
                problems.append((column, "%s: %s" % (column, exc)))
        if problems:
            # The first problem in full; usually the rest repeat it.
            reason = "non-numeric price (%s" % problems[0][1]
            if len(problems) > 1:
                reason += "; also %s" % ", ".join(c for c, _ in problems[1:])
            rejected.append({"row": index, "reason": reason + ")", "data": dict(row)})
            continue
        if any(v < 0 for v in values):
            rejected.append(
                {"row": index, "reason": "negative price", "data": dict(row)}
            )
            continue

        response = Response(*values)
        if not response.is_monotonic():
            rejected.append(
                {
                    "row": index,
                    "reason": (
                        "prices are not in ascending order "
                        "(too_cheap <= cheap <= expensive <= too_expensive); "
                        "the respondent most likely misread the questions"
                    ),
                    "data": dict(row),
                }
            )
            continue
        valid.append(response)

    return valid, rejected


def _curves(
    responses: Sequence[Response], grid: Sequence[float]
) -> Dict[str, List[float]]:
    """Cumulative share of respondents at each grid price.

    ``too_cheap`` and ``cheap`` are descending curves (share who consider the
    product at least this cheap at price p); ``expensive`` and ``too_expensive``
    are ascending.

    Each column is sorted once and counted by bisection, O(m log n) for m
    grid prices. Counting every response at every price was O(m n), and the
    grid grows with the responses: 3,000 took 8.5 seconds and 10,000 about a
    minute and a half. The counts, and so every curve, are the same.
    """
    n = float(len(responses))
    columns = {name: sorted(getattr(r, name) for r in responses) for name in _COLUMNS}

    def at_least(values: List[float]) -> List[float]:
        return [(len(values) - bisect.bisect_left(values, p)) / n for p in grid]

    def at_most(values: List[float]) -> List[float]:
        return [bisect.bisect_right(values, p) / n for p in grid]

    return {
        "too_cheap": at_least(columns["too_cheap"]),
        "cheap": at_least(columns["cheap"]),
        "expensive": at_most(columns["expensive"]),
        "too_expensive": at_most(columns["too_expensive"]),
    }


# (point, the curves that meet there, and how a reader names them)
_POINTS = (
    ("point_of_marginal_cheapness", "too_cheap", "expensive"),
    ("optimal_price_point", "too_cheap", "too_expensive"),
    ("indifference_price_point", "cheap", "expensive"),
    ("point_of_marginal_expensiveness", "cheap", "too_expensive"),
)
_CURVE_NAMES = {
    "too_cheap": "too cheap",
    "cheap": "cheap",
    "expensive": "expensive",
    "too_expensive": "too expensive",
}


def _intersect(
    grid: Sequence[float],
    a: Sequence[float],
    b: Sequence[float],
    prices: Optional[Sequence[float]] = None,
) -> Tuple[Optional[float], Optional[Dict[str, float]]]:
    """Where curve ``a`` first meets curve ``b``, and the range if they run level.

    Returns ``(point, plateau)``. The point is the first price where the
    curves meet, linearly interpolated between grid prices. When the curves
    are equal over a stretch of prices rather than crossing at one, the data
    does not single out a price there, and ``plateau`` is ``{"low", "high"}``,
    snapped out to the observed ``prices`` that bound it: with every "too
    cheap" answer at or below 40 and every "too expensive" answer at or above
    47, no respondent rejects anything between them, and reporting 40 alone
    hid that one answer more could move the point to the other end.
    """
    observed = sorted(prices) if prices else list(grid)
    for i in range(len(grid) - 1):
        d0 = a[i] - b[i]
        d1 = a[i + 1] - b[i + 1]
        if d0 == 0:
            last = i
            while last + 1 < len(grid) and a[last + 1] - b[last + 1] == 0:
                last += 1
            if last == i:
                return grid[i], None
            low = observed[max(bisect.bisect_right(observed, grid[i]) - 1, 0)]
            high_index = bisect.bisect_left(observed, grid[last])
            high = observed[min(high_index, len(observed) - 1)]
            return grid[i], {"low": low, "high": high, "level": a[i]}
        if d0 * d1 < 0:
            span = d0 - d1
            if span == 0:
                return grid[i], None
            fraction = d0 / span
            return grid[i] + fraction * (grid[i + 1] - grid[i]), None
    return None, None


def analyze(rows: Sequence[Dict[str, Any]], currency: str = "USD") -> Dict[str, Any]:
    """Run the full price sensitivity analysis."""
    responses, rejected = parse_responses(rows, currency)
    if len(responses) < 2:
        raise PricingError(
            "only %d usable response(s) after validation. Van Westendorp needs "
            "a real sample — below roughly 50 responses the intersections move "
            "several percent with every added row." % len(responses)
        )

    prices = sorted(
        {
            value
            for r in responses
            for value in (r.too_cheap, r.cheap, r.expensive, r.too_expensive)
        }
    )
    # Densify the grid so intersections are not snapped to observed values only.
    grid: List[float] = []
    for i, price in enumerate(prices):
        grid.append(price)
        if i + 1 < len(prices):
            step = (prices[i + 1] - price) / 4.0
            grid.extend(price + step * k for k in range(1, 4))
    curves = _curves(responses, grid)

    found = {
        name: _intersect(grid, curves[first], curves[second], prices)
        for name, first, second in _POINTS
    }
    plateaus = {
        name: {"low": plateau["low"], "high": plateau["high"]}
        for name, (_, plateau) in found.items()
        if plateau is not None
    }
    pmc = found["point_of_marginal_cheapness"][0]
    pme = found["point_of_marginal_expensiveness"][0]
    opp = found["optimal_price_point"][0]
    ipp = found["indifference_price_point"][0]

    n = len(responses)
    total = n + len(rejected)
    reliability = "strong" if n >= 200 else "usable" if n >= 50 else "indicative only"

    return {
        "currency": currency,
        "sample": {
            "submitted": total,
            "usable": n,
            "rejected": len(rejected),
            "rejection_rate": (len(rejected) / total) if total else 0.0,
            "reliability": reliability,
            "reliability_note": _reliability_note(n, reliability),
        },
        "rejected_rows": rejected,
        "points": {
            "point_of_marginal_cheapness": pmc,
            "optimal_price_point": opp,
            "indifference_price_point": ipp,
            "point_of_marginal_expensiveness": pme,
        },
        # Points whose curves run level and equal over a range of prices,
        # where the data does not identify one price; each point above is
        # the low end of its range.
        "plateaus": plateaus,
        "plateau_notes": [
            note
            for note in (
                _plateau_note(name, found[name][1], first, second, currency)
                for name, first, second in _POINTS
                if found[name][1] is not None
            )
            if note
        ],
        "acceptable_range": {"low": pmc, "high": pme},
        "range_width_pct": (((pme - pmc) / pmc) if (pmc and pme and pmc > 0) else None),
        "interpretation": _interpretation(
            pmc,
            opp,
            ipp,
            pme,
            currency,
            plateaus,
            prices=prices,
            identical=all(
                len({getattr(r, column) for r in responses}) == 1 for column in _COLUMNS
            ),
        ),
    }


PLATEAU_NOTE = (
    "A range in the Price column is where the two curves run level and equal, "
    "so the data fits every price in it equally and does not pick one."
)


def _plateau_note(
    name: str,
    plateau: Dict[str, float],
    first: str,
    second: str,
    currency: str,
) -> Optional[str]:
    """The sentence for a range where nobody answered either way, else None."""
    if plateau["level"] != 0:
        return None
    return "%s: no respondent calls any price between %s and %s %s or %s." % (
        name.replace("_", " ").capitalize(),
        fmt_currency(plateau["low"], currency),
        fmt_currency(plateau["high"], currency),
        _CURVE_NAMES[first],
        _CURVE_NAMES[second],
    )


def _reliability_note(n: int, reliability: str) -> str:
    if reliability == "strong":
        return (
            "%d usable responses. Intersections are stable; treat the range as "
            "a real finding." % n
        )
    if reliability == "usable":
        return (
            "%d usable responses. Directionally sound, but expect the "
            "intersections to move a few percent with more data. Report the "
            "range, not the point." % n
        )
    return (
        "%d usable responses — below the threshold where these intersections "
        "are stable. Use this to shape the next conversation, not to set a "
        "price. Every number below will move with the next twenty responses." % n
    )


def _interpretation(
    pmc: Optional[float],
    opp: Optional[float],
    ipp: Optional[float],
    pme: Optional[float],
    currency: str,
    plateaus: Optional[Dict[str, Dict[str, float]]] = None,
    prices: Sequence[float] = (),
    identical: bool = False,
) -> str:
    plateaus = plateaus or {}
    if len(prices) == 1:
        # Not two segments, as the generic sentence below would say: there
        # is nothing to intersect at all.
        return (
            "Every usable response gives %s for all four questions, so there are "
            "no curves to intersect. Check how the survey was exported: a tool "
            "that fills blank answers with a default produces this."
            % fmt_currency(prices[0], currency)
        )
    if pmc is None or pme is None:
        return (
            "The curves do not intersect cleanly, which usually means the "
            "sample holds two distinct segments with different price "
            "expectations. Split the responses by segment and run each "
            "separately — a blended curve across two populations describes "
            "neither."
        )

    def shown(name: str, value: float) -> str:
        if name in plateaus:
            return "%s–%s" % (
                fmt_currency(plateaus[name]["low"], currency),
                fmt_currency(plateaus[name]["high"], currency),
            )
        return fmt_currency(value, currency)

    parts = [
        "The acceptable band runs from %s to %s."
        % (
            shown("point_of_marginal_cheapness", pmc),
            shown("point_of_marginal_expensiveness", pme),
        )
    ]
    opp_range = plateaus.get("optimal_price_point")
    if opp_range is not None:
        parts.append(
            "The optimal price point — where the fewest people reject the "
            "product on price in either direction — is not one price: the data "
            "fits anything from %s to %s equally."
            % (
                fmt_currency(opp_range["low"], currency),
                fmt_currency(opp_range["high"], currency),
            )
        )
    elif opp is not None:
        parts.append(
            "The optimal price point — where the fewest people reject the "
            "product on price in either direction — is %s."
            % fmt_currency(opp, currency)
        )
    if ipp is not None and opp is not None:
        top_of_opp = opp_range["high"] if opp_range else opp
        if ipp > top_of_opp:
            parts.append(
                "Indifference sits above the optimal point (%s vs %s), which "
                "typically signals a brand or category where buyers read price "
                "as a quality signal. There is room to price toward the upper "
                "half of the band."
                % (
                    shown("indifference_price_point", ipp),
                    shown("optimal_price_point", opp),
                )
            )
        else:
            parts.append(
                "Indifference sits at or below the optimal point, which "
                "suggests a price-sensitive commodity dynamic. Pricing near "
                "the top of the band will cost volume."
            )
    parts.append(
        "None of this accounts for competitive alternatives or budget cycles. "
        "Use the band to bound the decision, then choose within it based on "
        "positioning."
    )
    if identical:
        parts.insert(
            0,
            "Every usable response gives the same four answers, so each point "
            "is a range between two of them rather than a finding about where "
            "buyers' tolerance changes. Collect answers from more than one "
            "buyer before reading anything into this.",
        )
    return " ".join(parts)


def to_markdown(result: Dict[str, Any]) -> str:
    cur = result["currency"]
    sample = result["sample"]
    points = result["points"]
    lines: List[str] = []
    lines.append("# Price sensitivity (Van Westendorp)")
    lines.append("")
    lines.append(
        "%s of %s submitted responses were usable (%s rejected). Reliability: "
        "**%s**."
        % (
            fmt_count(sample["usable"]),
            fmt_count(sample["submitted"]),
            fmt_count(sample["rejected"]),
            sample["reliability"],
        )
    )
    lines.append("")
    lines.append(sample["reliability_note"])
    lines.append("")

    plateaus = result.get("plateaus", {})

    def price(name: str) -> str:
        if name in plateaus:
            return "%s–%s" % (
                fmt_currency(plateaus[name]["low"], cur),
                fmt_currency(plateaus[name]["high"], cur),
            )
        return fmt_currency(points[name], cur)

    rows = [
        [
            "Point of marginal cheapness",
            price("point_of_marginal_cheapness"),
            "Below this, buyers start doubting quality",
        ],
        [
            "Optimal price point",
            price("optimal_price_point"),
            "Fewest rejections in either direction",
        ],
        [
            "Indifference price point",
            price("indifference_price_point"),
            "Equal shares call it cheap and expensive",
        ],
        [
            "Point of marginal expensiveness",
            price("point_of_marginal_expensiveness"),
            "Above this, resistance rises sharply",
        ],
    ]
    lines.append(table(["Point", "Price", "What it means"], rows))
    lines.append("")
    if plateaus:
        lines.append(" ".join([PLATEAU_NOTE, *result.get("plateau_notes", ())]))
        lines.append("")

    lines.append("## Interpretation")
    lines.append("")
    lines.append(result["interpretation"])
    lines.append("")

    if result["rejected_rows"]:
        lines.append("## Rejected responses")
        lines.append("")
        lines.append(
            "These rows were excluded. Leaving them in would have shifted every "
            "intersection above, so they are listed rather than dropped "
            "silently."
        )
        lines.append("")
        reject_rows = [
            [str(item["row"]), item["reason"]] for item in result["rejected_rows"][:25]
        ]
        lines.append(table(["Row", "Reason"], reject_rows))
        if len(result["rejected_rows"]) > 25:
            lines.append("")
            lines.append("_...and %d more._" % (len(result["rejected_rows"]) - 25))
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "_Generated by [gtm-skills](https://github.com/erickdronski/gtm-skills)._"
    )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None, prog: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=prog or "python3 -m gtmkit.pricing",
        epilog=exit_epilog(),
        description=(
            "Van Westendorp price sensitivity from a CSV of survey responses."
        ),
    )
    parser.add_argument(
        "responses",
        nargs="?",
        help=(
            "CSV with columns: too_cheap, cheap, expensive, too_expensive "
            "(- reads standard input)"
        ),
    )
    parser.add_argument(
        "--responses",
        dest="responses_option",
        metavar="RESPONSES",
        help="the same, given as an option, as before the argument form",
    )
    parser.add_argument(
        "--currency",
        default="USD",
        help=(
            "ISO code for prices in the output (default: USD); the code and "
            "currency symbols are accepted in the CSV"
        ),
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        help="output format (default: markdown)",
    )
    parser.add_argument(
        "--out", metavar="FILE", help="write to this file instead of stdout"
    )
    args = parser.parse_args(argv)
    args.responses = main_input(
        parser, args.responses, args.responses_option, "responses", "--responses"
    )

    try:
        with open_input(args.responses, PricingError, "utf-8-sig", "") as handle:
            rows = list(csv.DictReader(handle))
    except FileNotFoundError:
        sys.stderr.write("no such file: %s\n" % args.responses)
        return 2
    except PricingError as exc:
        sys.stderr.write("pricing error: %s\n" % exc)
        return 2

    if not rows:
        sys.stderr.write("no rows found in %s\n" % args.responses)
        return 2

    try:
        result = analyze(rows, args.currency)
    except PricingError as exc:
        sys.stderr.write("pricing error: %s\n" % exc)
        return 2

    output = (
        json.dumps(result, indent=2) if args.format == "json" else to_markdown(result)
    )
    return emit(output, args.out)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run(main))
