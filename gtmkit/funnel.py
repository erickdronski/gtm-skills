"""Inverse funnel math: work backwards from a target to what it costs.

Most campaign plans are written forwards — "we'll spend $200k, here's what we
hope happens" — which makes them impossible to falsify and easy to approve.
Working backwards from the number the business actually committed to produces a
plan that either closes or visibly doesn't::

    python3 -m gtmkit.funnel --target-revenue 4000000 --acv 45000 \\
        --stage "impression:0.002" --stage "visit:0.08" --stage "mql:0.25" \\
        --stage "sql:0.35" --stage "opp:0.28" --cpm 22

The output states the required volume at every stage, the implied spend, the
blended CAC, and — the part that usually ends the meeting — whether the top of
funnel required is larger than the addressable audience.

Stage conversion rates are given as ``name:rate`` where ``rate`` is the
probability of moving from that stage to the next one. The final stage converts
to closed-won, through ``--win-rate`` when the close is modeled separately.

Deals are whole: the plan needs ``ceil(target / ACV)`` of them, and every
volume is shown rounded up, because 23.3 deals cannot close and 106.7 demos
rounded to 107 is the number that suffices.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .cli import emit, exit_epilog, finite_number, run
from .fmt import fmt_count, fmt_currency, fmt_multiple, fmt_pct, table

__all__ = ["FunnelError", "Stage", "main", "plan"]


class FunnelError(ValueError):
    """Raised for funnel definitions that cannot produce an honest plan."""


class Stage:
    __slots__ = ("name", "rate")

    def __init__(self, name: str, rate: float) -> None:
        self.name = name
        self.rate = rate


def _trim(value: float) -> str:
    """One decimal place at most (23.3, not 23.333333), more below one deal."""
    if value < 1:
        return fmt_multiple(value)
    text = "{:,.1f}".format(value)
    return text[:-2] if text.endswith(".0") else text


def parse_stage(text: str) -> Stage:
    """Parse a ``name:rate`` stage definition."""
    if ":" not in text:
        raise FunnelError("stage %r must look like 'name:rate', e.g. 'mql:0.25'" % text)
    name, _, raw_rate = text.partition(":")
    name = name.strip()
    if not name:
        raise FunnelError("stage %r has an empty name" % text)
    try:
        rate = float(raw_rate)
    except ValueError:
        raise FunnelError("stage %r has a non-numeric rate %r" % (text, raw_rate))
    _validate_rate(name, rate)
    return Stage(name, rate)


def _validate_rate(name: str, rate: float) -> None:
    if not 0 < rate <= 1:
        raise FunnelError(
            "stage %r has rate %r; conversion rates are decimals above 0 and "
            "at most 1 (25%% is 0.25, not 25)" % (name, rate)
        )


def plan(
    target_revenue: float,
    acv: float,
    stages: Sequence[Stage],
    cost_per_unit: Optional[float] = None,
    cost_stage: Optional[str] = None,
    win_rate: float = 1.0,
    audience_ceiling: Optional[float] = None,
    sales_cycle_days: Optional[int] = None,
    currency: str = "USD",
) -> Dict[str, Any]:
    """Compute the volume required at each stage to hit ``target_revenue``.

    ``cost_per_unit`` is the cost of one unit at ``cost_stage`` — a CPM is
    entered as cost-per-impression (``cpm / 1000``) at the impression stage, a
    cost-per-click at the click stage, and so on. Keeping it general means the
    same function serves paid media, outbound sequences, and event programs.

    ``win_rate`` applies to the final stage's conversion to closed-won, so a
    funnel can be described in terms of opportunity creation and have the
    close step modeled separately — which is how most teams actually track it.
    """
    if not 0 < acv < math.inf:
        raise FunnelError("acv must be positive and finite")
    if not 0 < target_revenue < math.inf:
        raise FunnelError("target_revenue must be positive and finite")
    if cost_per_unit is not None and not 0 <= cost_per_unit < math.inf:
        raise FunnelError("cost_per_unit must be finite and nonnegative")
    if audience_ceiling is not None and not 0 <= audience_ceiling < math.inf:
        raise FunnelError("audience_ceiling must be finite and nonnegative")
    if not stages:
        raise FunnelError(
            "define at least one stage; a funnel with no stages is just a wish"
        )
    if not (0 < win_rate <= 1):
        raise FunnelError("win_rate must be above 0 and at most 1")
    names = [stage.name for stage in stages]
    repeated = next((name for name in names if names.count(name) > 1), None)
    if repeated is not None:
        # A cost stage named twice silently priced the first one.
        raise FunnelError(
            "stage %r appears more than once; give each stage its own name" % repeated
        )
    if cost_stage is not None and cost_per_unit is None:
        raise FunnelError(
            "cost_stage %r was given without a cost; pass --cost-per-unit or "
            "--cpm, or drop --cost-stage (it would otherwise be ignored)" % cost_stage
        )

    exact_deals = target_revenue / acv
    if not 0 < exact_deals < math.inf:
        raise FunnelError("target_revenue / acv is outside the supported numeric range")
    # A fraction of a deal cannot close, and rounding down misses the target
    # (23 deals at $9k is $207k of a $210k target). The rounding to nine
    # places keeps float noise such as 3.0000000000000004 from adding a deal.
    deals_needed = float(math.ceil(round(exact_deals, 9)))

    # Walk backwards. Each stage's required volume is the next stage's volume
    # divided by this stage's conversion rate.
    required: List[Tuple[str, float]] = []
    at_close = deals_needed / win_rate
    downstream = at_close
    for stage in reversed(stages):
        _validate_rate(stage.name, stage.rate)
        volume = downstream / stage.rate
        if not math.isfinite(volume):
            raise FunnelError(
                "required volume at stage %r exceeds the numeric range" % stage.name
            )
        required.append((stage.name, volume))
        downstream = volume
    required.reverse()

    top_stage_name, top_volume = required[0]

    cumulative_rate = 1.0
    for stage in stages:
        cumulative_rate *= stage.rate
    cumulative_rate *= win_rate

    spend = None
    cac = None
    cost_stage_volume = None
    if cost_per_unit is not None:
        target_stage = cost_stage or top_stage_name
        matches = [vol for name, vol in required if name == target_stage]
        if not matches:
            raise FunnelError(
                "cost_stage %r is not one of the defined stages: %s"
                % (target_stage, ", ".join(name for name, _ in required))
            )
        cost_stage_volume = matches[0]
        spend = cost_stage_volume * cost_per_unit
        cac = spend / deals_needed
        if not math.isfinite(spend) or not math.isfinite(cac):
            raise FunnelError(
                "the resulting spend or acquisition cost exceeds the numeric range"
            )

    feasible = None
    ceiling_note = None
    if audience_ceiling is not None:
        feasible = top_volume <= audience_ceiling
        if audience_ceiling == 0:
            ceiling_note = (
                "This plan needs %s at the %s stage. The stated audience is zero."
                % (fmt_count(top_volume), top_stage_name)
            )
        elif not feasible:
            ceiling_note = (
                "This plan requires %s at the %s stage against an addressable "
                "ceiling of %s — it needs %.1fx the audience that exists. The "
                "target is not reachable through this channel mix at these "
                "conversion rates; either the rates have to improve, the ACV "
                "has to rise, or the target has to come down."
                % (
                    fmt_count(top_volume),
                    top_stage_name,
                    fmt_count(audience_ceiling),
                    top_volume / audience_ceiling,
                )
            )

    return {
        "currency": currency,
        "target_revenue": target_revenue,
        "acv": acv,
        "deals_needed": deals_needed,
        "deals_needed_exact": exact_deals,
        "win_rate": win_rate,
        # What the last stage has to deliver for the win rate to turn into
        # the deals needed; the table shows it as its own row.
        "at_close_volume": at_close,
        "end_to_end_conversion": cumulative_rate,
        "stages": [
            {
                "name": name,
                "required_volume": volume,
                "rate_to_next": stages[i].rate,
            }
            for i, (name, volume) in enumerate(required)
        ],
        "top_of_funnel_stage": top_stage_name,
        "top_of_funnel_volume": top_volume,
        "cost_per_unit": cost_per_unit,
        "cost_stage": cost_stage
        or (top_stage_name if cost_per_unit is not None else None),
        "cost_stage_volume": cost_stage_volume,
        "spend": spend,
        "cac": cac,
        "ltv_cac_note": (
            "CAC of %s against an ACV of %s is a payback of %s of first-year "
            "contract value. Compare against gross margin before calling this "
            "efficient."
            % (
                fmt_currency(cac, currency),
                fmt_currency(acv, currency),
                fmt_pct(cac / acv),
            )
            if cac
            else None
        ),
        "sales_cycle_days": sales_cycle_days,
        "pipeline_start_by": (
            "Work must start %d days before the revenue is due to land, so a "
            "quarter-end number requires the top of funnel to be filled in the "
            "prior quarter." % sales_cycle_days
            if sales_cycle_days
            else None
        ),
        "audience_ceiling": audience_ceiling,
        "feasible": feasible,
        "ceiling_note": ceiling_note,
    }


def _whole(volume: float) -> str:
    """A required volume, rounded up: the smallest count that suffices."""
    return fmt_count(math.ceil(round(volume, 6)))


def to_markdown(result: Dict[str, Any], currency: Optional[str] = None) -> str:
    """The plan as Markdown, in ``currency`` or else the plan's own currency."""
    currency = currency or result.get("currency") or "USD"
    lines: List[str] = []
    lines.append("# Funnel plan")
    lines.append("")
    deals = result["deals_needed"]
    exact = result.get("deals_needed_exact", deals)
    lines.append(
        "To land %s at an ACV of %s, %s deal%s must close%s. Working backwards "
        "from there:"
        % (
            fmt_currency(result["target_revenue"], currency),
            fmt_currency(result["acv"], currency),
            fmt_count(deals),
            "" if deals == 1 else "s",
            ""
            if exact == deals
            else " (%s at this ACV, rounded up to whole deals)" % _trim(exact),
        )
    )
    lines.append("")

    rows = []
    for stage in result["stages"]:
        rows.append(
            [
                stage["name"],
                _whole(stage["required_volume"]),
                fmt_pct(stage["rate_to_next"]),
            ]
        )
    win_rate = result.get("win_rate", 1.0)
    if win_rate < 1:
        # Without this row the table could not be multiplied out: the last
        # stage's volume times its rate is not the deals needed.
        rows.append(
            [
                "at close",
                _whole(result["at_close_volume"]),
                "%s win rate" % fmt_pct(win_rate),
            ]
        )
    rows.append(["closed-won", fmt_count(deals), "—"])
    lines.append(table(["Stage", "Required volume", "Converts at"], rows))
    lines.append("")

    lines.append(
        "End-to-end conversion is %s — one closed deal for every %s at the "
        "top."
        % (
            fmt_pct(result["end_to_end_conversion"]),
            fmt_count(1 / result["end_to_end_conversion"])
            if result["end_to_end_conversion"]
            else "n/a",
        )
    )
    lines.append("")

    if result["spend"] is not None:
        lines.append("## Cost")
        lines.append("")
        lines.append(
            "- Required spend: **%s** (%s at %s each)"
            % (
                fmt_currency(result["spend"], currency),
                _whole(result["cost_stage_volume"]),
                fmt_currency(result["cost_per_unit"], currency, precise=True),
            )
        )
        lines.append("- Blended CAC: **%s**" % fmt_currency(result["cac"], currency))
        if result["ltv_cac_note"]:
            lines.append("- %s" % result["ltv_cac_note"])
        lines.append("")

    if result["pipeline_start_by"]:
        lines.append("## Timing")
        lines.append("")
        lines.append(result["pipeline_start_by"])
        lines.append("")

    lines.append("## Feasibility")
    lines.append("")
    if result["ceiling_note"]:
        lines.append("**Not reachable as specified.** %s" % result["ceiling_note"])
    elif result.get("audience_ceiling") is None:
        lines.append(
            "No audience ceiling was supplied, so feasibility is unverified. "
            "Add `--audience-ceiling` with the real size of the reachable "
            "segment — a plan that requires more audience than exists is the "
            "most common way a credible-looking campaign fails."
        )
    else:
        lines.append("The plan fits within the stated addressable audience.")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(
        "_Generated by [gtm-skills](https://github.com/erickdronski/gtm-skills)._"
    )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None, prog: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=prog or "python3 -m gtmkit.funnel",
        epilog=exit_epilog("the plan needs more audience than --audience-ceiling"),
        description=(
            "Work backwards from a revenue target to the funnel volume and "
            "spend it requires."
        ),
    )
    parser.add_argument(
        "--target-revenue",
        type=finite_number,
        required=True,
        help="new revenue the plan must land, e.g. 4000000 or 4,000,000",
    )
    parser.add_argument(
        "--acv",
        type=finite_number,
        required=True,
        help="average contract value of one closed deal, in the same currency",
    )
    parser.add_argument(
        "--stage",
        action="append",
        required=True,
        metavar="NAME:RATE",
        help=(
            "a stage and its conversion rate to the next stage, as a decimal "
            "(mql:0.25 = 25%%); repeat in funnel order, top first"
        ),
    )
    parser.add_argument(
        "--win-rate",
        type=finite_number,
        default=1.0,
        help=(
            "share of deals reaching the close that are won, applied after the "
            "last stage and shown as its own row (decimal, 0.45 = 45%%; "
            "default 1: the last stage converts straight to closed-won)"
        ),
    )
    parser.add_argument(
        "--cost-per-unit",
        type=finite_number,
        help="cost of one unit at --cost-stage (default stage: the first)",
    )
    parser.add_argument(
        "--cpm",
        type=finite_number,
        help="cost per thousand impressions; shorthand for --cost-per-unit cpm/1000",
    )
    parser.add_argument(
        "--cost-stage",
        help="stage the cost applies to (default: the first stage); needs a cost",
    )
    parser.add_argument(
        "--audience-ceiling",
        type=finite_number,
        help=(
            "how many people or accounts the first stage can reach; exit 1 when "
            "the plan needs more (without it, feasibility is unverified)"
        ),
    )
    parser.add_argument(
        "--sales-cycle-days",
        type=int,
        help="days from first touch to close, to say when the work must start",
    )
    parser.add_argument(
        "--currency",
        default="USD",
        help="ISO code for amounts in the output (default: USD); no conversion",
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

    cost_per_unit = args.cost_per_unit
    if args.cpm is not None:
        if cost_per_unit is not None:
            sys.stderr.write("use either --cpm or --cost-per-unit, not both\n")
            return 2
        if not 0 <= args.cpm < math.inf:
            sys.stderr.write("funnel error: cpm must be finite and nonnegative\n")
            return 2
        cost_per_unit = args.cpm / 1000.0

    try:
        stages = [parse_stage(text) for text in args.stage]
        result = plan(
            target_revenue=args.target_revenue,
            acv=args.acv,
            stages=stages,
            cost_per_unit=cost_per_unit,
            cost_stage=args.cost_stage,
            win_rate=args.win_rate,
            audience_ceiling=args.audience_ceiling,
            sales_cycle_days=args.sales_cycle_days,
            currency=args.currency,
        )
    except FunnelError as exc:
        sys.stderr.write("funnel error: %s\n" % exc)
        return 2

    output = (
        json.dumps(result, indent=2)
        if args.format == "json"
        else to_markdown(result, args.currency)
    )
    code = emit(output, args.out)
    if code:
        return code
    return 1 if result["feasible"] is False else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run(main))
