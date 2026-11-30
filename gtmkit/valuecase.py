"""Build an auditable business case from a declarative spec.

Run it directly::

    python3 -m gtmkit.valuecase path/to/case.json
    python3 -m gtmkit.valuecase path/to/case.json --format json
    python3 -m gtmkit.valuecase path/to/case.json --out case.md
    python3 -m gtmkit.valuecase path/to/case.json --format html --out case.html

The spec format is documented in ``skills/value-case/references/spec-format.md``
and validated by :func:`validate_spec`. The short version::

    {
      "name": "Support deflection — Northwind",
      "currency": "USD",
      "horizon_years": 3,
      "discount_rate_annual": 0.12,
      "drivers": [{
        "id": "deflection",
        "label": "Deflected support tickets",
        "formula": "tickets_per_year * deflection_rate * cost_per_ticket",
        "inputs": {
          "tickets_per_year": {"value": 120000, "confidence": "fact",
                               "source": "Zendesk export, FY25 full year"},
          "deflection_rate": {"value": 0.22, "confidence": "assumption",
                              "source": "Observed 18-26% at three reference
                                         customers of similar ticket mix",
                              "low": 0.12, "high": 0.28},
          "cost_per_ticket": {"value": 6.50, "confidence": "inference",
                              "source": "Fully loaded agent cost $78k / 12000
                                         tickets handled per agent-year"}
        },
        "ramp": [0.4, 1.0, 1.0],
        "realization": 0.85
      }],
      "costs": [
        {"id": "subscription", "label": "Subscription",
         "schedule": [0, 180000, 180000, 180000]},
        {"id": "implementation", "label": "Implementation and change management",
         "schedule": [250000, 0, 0, 0]}
      ]
    }

Design choices worth knowing about:

* **Period 0 is today.** Implementation cost lands there, undiscounted. Benefits
  start in period 1. Schedules therefore have ``horizon_years + 1`` entries.
* **Ramp is separate from realization.** Ramp is *when* value arrives (adoption
  curve); realization is a flat haircut for the gap between modeled and captured
  value. Conflating them hides which one you are actually arguing about.
* **Sensitivity is one-at-a-time.** Each ranged input is swung to its low and
  high at all of its explicit references while everything else holds at base.
  The tornado reports these individual changes. A simultaneous adverse-bound
  scenario is reported separately as the floor.
  This is a stress test, not a global minimum for interacting inputs.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import sys
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from . import finance
from .cli import emit, exit_epilog, load_json, read_text, run
from .cli import input_name as _shown
from .evidence import (
    EvidenceError,
    Input,
    grade_evidence,
    validate_input,
    weakest_confidence,
)
from .expr import ExpressionError, evaluate, referenced_names
from .fmt import fmt_currency, fmt_multiple, fmt_pct, fmt_periods, table
from .numbers import is_finite

__all__ = [
    "SpecError",
    "ValueCase",
    "build",
    "load_spec",
    "main",
    "validate_spec",
]

# Sentences the markdown brief and the HTML report (gtmkit.report) both print,
# defined once so the two renderers cannot drift apart.
NO_RANGE_NOTE = (
    "No input declared a range, so no sensitivity could be run. Add low/high "
    "bounds to the assumptions — a case without a stated range invites the "
    "reader to invent their own."
)
FLOOR_NOTE = (
    "Every ranged input simultaneously at its unfavorable bound. This is a "
    "stress test, not a forecast or a guaranteed minimum. Bounds are selected "
    "one at a time against the base; interactions and non-monotonic formulas "
    "may produce worse outcomes within the ranges."
)
# (verdict, what to do with it). The markdown bolds the verdict.
FLOOR_HOLDS = (
    "The case still clears zero even at the floor.",
    " That is the strongest sentence available here — lead with it.",
)
# The other side of the same test (floor NPV > 0), so it holds for a floor of
# exactly zero as well as a negative one.
FLOOR_FAILS = (
    "The case does not clear zero at the floor. Say so, and name which input "
    "has to hold for it to."
)
# What either footer may truthfully say: the ledger, sources, notes and meta
# are the spec's own words and numbers, so only the computed figures are the
# library's. The spec's numbers are shown at display precision (1234.5 as
# 1,234, a 12.5% rate as 12%), so they are not "as written" either.
PROVENANCE = (
    "Every computed figure above comes from the declared inputs through a "
    "tested library; the inputs, sources and other text come from the spec, "
    "with numbers rounded for display."
)
# The markdown brief lists this many attribution and sensitivity rows and says
# how many it left out; the HTML report and the JSON model carry every row.
BRIEF_ROWS = 12


class SpecError(ValueError):
    """Raised when a business-case spec is structurally invalid."""


def _expansion(values: Iterable[float]) -> List[float]:
    """Non-overlapping partial sums whose exact total is the total of ``values``.

    Shewchuk's algorithm, the one math.fsum uses internally: fsum of the
    returned list plus further terms equals fsum of ``values`` plus those
    terms, exactly. A value or sum beyond a float's range leaves an infinity
    or NaN in the list, which the caller detects.
    """
    partials: List[float] = []
    for value in values:
        x = value
        i = 0
        for y in partials:
            if abs(x) < abs(y):
                x, y = y, x
            high = x + y
            low = y - (high - x)
            if low:
                partials[i] = low
                i += 1
            x = high
        partials[i:] = [x]
    return partials


class Driver:
    """One benefit stream: a formula, its declared inputs, and its ramp."""

    __slots__ = ("formula", "id", "inputs", "label", "note", "ramp", "realization")

    def __init__(
        self,
        id: str,
        label: str,
        formula: str,
        inputs: Dict[str, Input],
        ramp: List[float],
        realization: float,
        note: Optional[str] = None,
    ) -> None:
        self.id = id
        self.label = label
        self.formula = formula
        self.inputs = inputs
        self.ramp = ramp
        self.realization = realization
        self.note = note

    def annual_value(self, overrides: Optional[Mapping[str, float]] = None) -> float:
        """Full run-rate annual value, before ramp and realization."""
        variables = {name: inp.value for name, inp in self.inputs.items()}
        if overrides:
            variables.update(overrides)
        return evaluate(self.formula, variables)

    def schedule(
        self, horizon: int, overrides: Optional[Mapping[str, float]] = None
    ) -> List[float]:
        """Benefit by period, index 0 = today (always zero for benefits)."""
        run_rate = self.annual_value(overrides)
        out = [0.0]
        for year in range(horizon):
            ramp = self.ramp[year] if year < len(self.ramp) else self.ramp[-1]
            out.append(run_rate * ramp * self.realization)
        return out

    @property
    def confidence(self) -> str:
        """Weakest confidence among inputs — the chain's real strength."""
        return weakest_confidence(inp.confidence for inp in self.inputs.values())

    def input_shares(self) -> Dict[str, float]:
        """Attribute the driver's value across its inputs, summing to 1.

        Uses proportional sensitivity: nudge each input by 1% of its own
        magnitude and measure how much the driver's value moves. Normalizing
        those movements gives each input a defensible share of the result.

        Why this and not something simpler: a driver is a chain, and grading it
        by its weakest link alone makes every multi-input driver read as pure
        assumption, which is both discouraging and useless for prioritizing.
        For the common multiplicative shape ``a * b * c`` this method assigns
        each input exactly one third — which is the intuitively right answer,
        and is what makes the resulting evidence grade discriminate between a
        case with one soft input and a case that is soft all the way through.

        Inputs the formula is genuinely insensitive to get a near-zero share,
        which is correct: an assumption that does not move the answer should
        not drag down the grade.
        """
        base = self.annual_value()
        movements: Dict[str, float] = {}
        for name, inp in self.inputs.items():
            step = abs(inp.value) * 0.01
            if step == 0:
                # A base value of zero has no proportional scale to nudge, so
                # fall back to a step drawn from the input's declared range.
                low, high = inp.range
                step = abs(high - low) * 0.01 or 1e-6
            try:
                moved = self.annual_value({name: inp.value + step})
            except ExpressionError:
                moved = base
            movements[name] = abs(moved - base)

        total = math.fsum(movements.values())
        if total <= 0:
            # Degenerate driver (constant formula, or all inputs inert).
            # Split evenly rather than divide by zero.
            even = 1.0 / len(self.inputs)
            return dict.fromkeys(self.inputs, even)
        return {name: value / total for name, value in movements.items()}


class CostLine:
    __slots__ = ("id", "label", "note", "schedule")

    def __init__(
        self, id: str, label: str, schedule: List[float], note: Optional[str] = None
    ) -> None:
        self.id = id
        self.label = label
        self.schedule = schedule
        self.note = note


class ValueCase:
    """A validated, computed business case."""

    def __init__(
        self,
        name: str,
        currency: str,
        horizon: int,
        discount_rate: float,
        drivers: List[Driver],
        costs: List[CostLine],
        meta: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.name = name
        self.currency = currency
        self.horizon = horizon
        self.discount_rate = discount_rate
        self.drivers = drivers
        self.costs = costs
        self.meta = dict(meta or {})
        # Computed on first use. A case is not changed after it is built, so
        # each is computed once however many renderers ask (see benefit_flows).
        self._schedules: Optional[List[List[float]]] = None
        self._partials: Optional[List[List[float]]] = None
        self._uses: Optional[Dict[Input, List[Tuple[int, str]]]] = None
        self._sensitivity: Optional[List[Dict[str, Any]]] = None

    # -- cash flows ------------------------------------------------------

    def benefit_flows(
        self, overrides: Optional[Mapping[str, Mapping[str, float]]] = None
    ) -> List[float]:
        """Total benefit by period, with any inputs overridden.

        Each period's total is exactly rounded (math.fsum), so it does not
        depend on the order the drivers are added in. That is what lets an
        override recompute only the drivers that read the overridden inputs:
        the sensitivity of a case with n ranged inputs used to re-evaluate all
        n drivers for each input, and a 1,000-driver case took about a minute.
        The base total is kept as an exact expansion (its partial sums), so
        replacing one driver's values gives the same total, bit for bit, as
        adding every driver's values afresh.
        """
        values = self._override_values(overrides)
        schedules = self._base_schedules()
        changed: Dict[int, List[float]] = {}
        uses = self._input_uses()
        for inp in values:
            for index, _ in uses.get(inp, ()):
                if index not in changed:
                    driver = self.drivers[index]
                    changed[index] = driver.schedule(
                        self.horizon,
                        {
                            name: values[ref]
                            for name, ref in driver.inputs.items()
                            if ref in values
                        },
                    )
        partials = self._base_partials()
        totals = []
        for period in range(self.horizon + 1):
            terms = list(partials[period])
            for index, schedule in changed.items():
                terms.append(-schedules[index][period])
                terms.append(schedule[period])
            try:
                total = math.fsum(terms)
            except (OverflowError, ValueError):
                total = math.inf  # replaced just below
            if not math.isfinite(total):
                # Only a total beyond a float's range gets here. Add the
                # drivers one by one, as before, so the infinity reaches the
                # cash-flow check that reports it.
                total = 0.0
                for index, schedule in enumerate(schedules):
                    total += changed.get(index, schedule)[period]
            totals.append(total)
        return totals

    def _override_values(
        self, overrides: Optional[Mapping[str, Mapping[str, float]]]
    ) -> Dict[Input, float]:
        """The overridden value of each declared input, by Input object.

        References to the same declared input resolve to one Input object.
        Separate inline declarations stay independent, even with identical
        names.
        """
        values: Dict[Input, float] = {}
        if not overrides:
            return values
        drivers = {driver.id: driver for driver in self.drivers}
        for driver_id, named in overrides.items():
            driver = drivers.get(driver_id)
            if driver is None:
                continue
            for name, value in named.items():
                inp = driver.inputs.get(name)
                if inp is None:
                    continue
                if inp in values and values[inp] != value:
                    raise SpecError(
                        "conflicting overrides for shared input %r" % inp.name
                    )
                values[inp] = value
        return values

    def _base_schedules(self) -> List[List[float]]:
        if self._schedules is None:
            self._schedules = [d.schedule(self.horizon) for d in self.drivers]
        return self._schedules

    def _base_partials(self) -> List[List[float]]:
        if self._partials is None:
            schedules = self._base_schedules()
            self._partials = [
                _expansion(schedule[period] for schedule in schedules)
                for period in range(self.horizon + 1)
            ]
        return self._partials

    def _input_uses(self) -> Dict[Input, List[Tuple[int, str]]]:
        """Every (driver index, name) that reads each declared input."""
        if self._uses is None:
            uses: Dict[Input, List[Tuple[int, str]]] = {}
            for index, driver in enumerate(self.drivers):
                for name, inp in driver.inputs.items():
                    uses.setdefault(inp, []).append((index, name))
            self._uses = uses
        return self._uses

    def cost_flows(self) -> List[float]:
        totals = [0.0] * (self.horizon + 1)
        for cost in self.costs:
            for i, value in enumerate(cost.schedule):
                totals[i] += value
        return totals

    def net_flows(
        self, overrides: Optional[Mapping[str, Mapping[str, float]]] = None
    ) -> List[float]:
        benefits = self.benefit_flows(overrides)
        costs = self.cost_flows()
        return [b - c for b, c in zip(benefits, costs)]

    # -- metrics ---------------------------------------------------------

    def summary(self) -> Dict[str, Any]:
        return finance.summarize(
            self.net_flows(),
            self.discount_rate,
            benefit_flows=self.benefit_flows(),
            cost_flows=self.cost_flows(),
        )

    def npv_with(
        self, overrides: Optional[Mapping[str, Mapping[str, float]]] = None
    ) -> float:
        return finance.npv(self.discount_rate, self.net_flows(overrides))

    def driver_contributions(self) -> List[Dict[str, Any]]:
        """NPV contributed by each driver, with its evidence grade."""
        out = []
        for driver, flows in zip(self.drivers, self._base_schedules()):
            out.append(
                {
                    "id": driver.id,
                    "label": driver.label,
                    "confidence": driver.confidence,
                    "annual_run_rate": driver.annual_value(),
                    "realization": driver.realization,
                    "npv": finance.npv(self.discount_rate, flows),
                }
            )
        out.sort(key=lambda d: d["npv"], reverse=True)
        return out

    def sensitivity(self) -> List[Dict[str, Any]]:
        """One-at-a-time tornado over every input that declares a range."""
        # The brief, the floor case and the largest-assumption advice each ask
        # for the tornado; it is computed once and each caller gets a copy.
        if self._sensitivity is None:
            self._sensitivity = self._compute_sensitivity()
        return copy.deepcopy(self._sensitivity)

    def _compute_sensitivity(self) -> List[Dict[str, Any]]:
        base = self.npv_with()
        rows: List[Dict[str, Any]] = []
        uses: Dict[Input, List[Tuple[Driver, str]]] = {}
        for inp, references in self._input_uses().items():
            if inp.low is not None or inp.high is not None:
                uses[inp] = [(self.drivers[i], name) for i, name in references]

        for inp, members in uses.items():
            driver, name = members[0]
            low, high = inp.range
            npv_low = self.npv_with({driver.id: {name: low}})
            npv_high = self.npv_with({driver.id: {name: high}})
            row: Dict[str, Any] = {
                "driver_id": driver.id,
                "driver_label": ", ".join(dict.fromkeys(d.label for d, _ in members)),
                "input": name,
                "confidence": inp.confidence,
                "base": inp.value,
                "low": low,
                "high": high,
                "npv_low": npv_low,
                "npv_high": npv_high,
                "swing": abs(npv_high - npv_low),
                "downside": min(npv_low, npv_high, base) - base,
                "upside": max(npv_low, npv_high, base) - base,
                "flips_decision": any(
                    (value < 0) != (base < 0) for value in (npv_low, npv_high)
                ),
            }
            if len(members) > 1:
                row["shared_input"] = inp.name
                row["applies_to"] = [
                    {"driver_id": d.id, "input": n} for d, n in members
                ]
            rows.append(row)
        rows.sort(key=lambda r: r["swing"], reverse=True)
        return rows

    def floor_case(self) -> Dict[str, Any]:
        """Every ranged input simultaneously at its unfavorable bound.

        Reported separately from the tornado because compounding every downside
        at once is not a forecast — it is a stress test. Bounds are selected
        one at a time against the base, so interactions or non-monotonic
        formulas can have lower values elsewhere in the declared ranges.
        """
        overrides: Dict[str, Dict[str, float]] = {}
        base = self.npv_with()
        for row in self.sensitivity():
            worst = row["low"] if row["npv_low"] <= row["npv_high"] else row["high"]
            overrides.setdefault(row["driver_id"], {})[row["input"]] = worst
        flows = self.net_flows(overrides)
        return {
            "npv": finance.npv(self.discount_rate, flows),
            "payback_periods": finance.discounted_payback_period(
                self.discount_rate, flows
            ),
            "payback_relapse": finance.payback_relapse(flows, self.discount_rate),
            "delta_vs_base": finance.npv(self.discount_rate, flows) - base,
            "still_positive": finance.npv(self.discount_rate, flows) > 0,
        }

    def evidence(self) -> Dict[str, Any]:
        """Grade the case on how much of its value traces to measurement.

        Each driver's NPV is split across its inputs by proportional
        sensitivity (see :meth:`Driver.input_shares`), and each slice inherits
        that input's confidence. So a driver worth $200k built from one fact,
        one inference, and one assumption contributes roughly $67k to each
        bucket rather than $200k of pure assumption.
        """
        contributions: List[Tuple[str, float]] = []
        for driver, flows in zip(self.drivers, self._base_schedules()):
            driver_npv = finance.npv(self.discount_rate, flows)
            for name, share in driver.input_shares().items():
                contributions.append(
                    (driver.inputs[name].confidence, driver_npv * share)
                )
        graded = grade_evidence(contributions)
        graded["largest_assumption"] = self._largest_assumption()
        graded["by_input"] = self.evidence_by_input()
        return graded

    def evidence_by_input(self) -> List[Dict[str, Any]]:
        """Per-input value attribution, sorted by how much value each carries.

        This is the table that answers "which unmeasured number is doing the
        most work in this case" — the first question any serious reviewer asks
        and the last one most business cases can answer.
        """
        rows: List[Dict[str, Any]] = []
        for driver, flows in zip(self.drivers, self._base_schedules()):
            driver_npv = finance.npv(self.discount_rate, flows)
            for name, share in driver.input_shares().items():
                inp = driver.inputs[name]
                rows.append(
                    {
                        "driver_id": driver.id,
                        "driver_label": driver.label,
                        "input": name,
                        "confidence": inp.confidence,
                        "share_of_driver": share,
                        "npv_attributed": driver_npv * share,
                        "source": inp.source,
                    }
                )
        rows.sort(key=lambda r: abs(r["npv_attributed"]), reverse=True)
        return rows

    def _largest_assumption(self) -> Optional[Dict[str, Any]]:
        """The single assumption worth spending a week measuring."""
        candidates = [
            row for row in self.sensitivity() if row["confidence"] == "assumption"
        ]
        if not candidates:
            return None
        top = candidates[0]
        return {
            "driver": top["driver_label"],
            "input": top["input"],
            "swing": top["swing"],
            "flips_decision": top["flips_decision"],
            "advice": (
                "This one input moves NPV by %s across its stated range%s. "
                "If any number in this case deserves a measurement before the "
                "decision, it is this one."
                % (
                    fmt_currency(top["swing"], self.currency),
                    " and it flips the decision at a stated bound"
                    if top["flips_decision"]
                    else "",
                )
            ),
        }

    # -- output ----------------------------------------------------------

    def basis(self) -> str:
        """The one-line statement of horizon, discount rate, and currency."""
        return "%d-year case, discounted at %s annually. All figures in %s." % (
            self.horizon,
            fmt_pct(self.discount_rate),
            self.currency,
        )

    def headline(self) -> List[Tuple[str, str]]:
        """The headline block as ``(metric, value)`` pairs.

        Every renderer leads with these, built here once so the markdown brief
        and the HTML report cannot disagree about the decision-relevant facts.
        """
        cur = self.currency
        summary = self.summary()
        if summary["irr_is_ambiguous"]:
            irr = "multiple cash flow sign changes (use NPV)"
        elif summary["irr_annual"] is None:
            irr = "no IRR found in the search range"
        else:
            irr = fmt_pct(summary["irr_annual"])
        return [
            ("Net present value", fmt_currency(summary["npv"], cur)),
            ("Discounted payback", fmt_periods(summary["discounted_payback_periods"])),
            ("IRR", irr),
            ("Total investment", fmt_currency(summary["total_investment"], cur)),
            ("Total modeled benefit", fmt_currency(summary["total_benefit"], cur)),
            ("Margin of safety", _margin_of_safety(summary)),
        ]

    def payback_note(self) -> Optional[str]:
        """Why the headline payback is not the first break-even, when it is not.

        Printed under the headline by both renderers, so a reader who sees the
        cumulative column turn positive early is told why that does not count.
        """
        summary = self.summary()
        return payback_note(
            summary["discounted_payback_periods"],
            summary["discounted_payback_relapse"],
        )

    def to_html(self) -> str:
        """A self-contained HTML report; see :mod:`gtmkit.report`."""
        from .report import render_value_case  # report imports this module

        return render_value_case(self)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "currency": self.currency,
            "horizon_years": self.horizon,
            "discount_rate_annual": self.discount_rate,
            "meta": self.meta,
            "cash_flows": {
                "benefits": self.benefit_flows(),
                "costs": self.cost_flows(),
                "net": self.net_flows(),
            },
            "summary": self.summary(),
            "drivers": self.driver_contributions(),
            "sensitivity": self.sensitivity(),
            "floor_case": self.floor_case(),
            "evidence": self.evidence(),
            "ledger": [
                dict(inp.to_dict(), name=name, driver=driver.id)
                for driver in self.drivers
                for name, inp in driver.inputs.items()
            ],
        }

    def to_markdown(self) -> str:
        cur = self.currency
        evidence = self.evidence()
        floor = self.floor_case()

        lines: List[str] = []
        lines.append("# %s" % self.name)
        lines.append("")
        lines.append(self.basis())
        lines.append("")

        # Headline metrics first: a reader who stops after this block should
        # still have the decision-relevant facts.
        lines.append("## Headline")
        lines.append("")
        headline_rows = [list(row) for row in self.headline()]
        lines.append(table(["Metric", "Value"], headline_rows))
        lines.append("")
        note = self.payback_note()
        if note:
            lines.append(note)
            lines.append("")

        # Evidence grade sits above the driver detail on purpose. Naming the
        # weakness before the reader finds it is what earns the benefit of the
        # doubt on everything else.
        lines.append("## Evidence grade: %s" % evidence["grade"])
        lines.append("")
        lines.append(evidence["headline"])
        lines.append("")
        lines.append(
            "- Measured facts: %s of modeled value" % fmt_pct(evidence["share_fact"])
        )
        lines.append("- Derived inferences: %s" % fmt_pct(evidence["share_inference"]))
        lines.append(
            "- Unmeasured assumptions: %s" % fmt_pct(evidence["share_assumption"])
        )
        if evidence.get("largest_assumption"):
            lines.append("")
            largest = evidence["largest_assumption"]
            lines.append(
                "**Measure this first — %s / %s.** %s"
                % (largest["driver"], largest["input"], largest["advice"])
            )
        lines.append("")

        lines.append("## Value drivers")
        lines.append("")
        driver_rows = [
            [
                row["label"],
                row["confidence"],
                fmt_currency(row["annual_run_rate"], cur),
                fmt_pct(row["realization"]),
                fmt_currency(row["npv"], cur),
            ]
            for row in self.driver_contributions()
        ]
        lines.append(
            table(
                ["Driver", "Weakest link", "Annual run rate", "Realization", "NPV"],
                driver_rows,
            )
        )
        lines.append("")

        lines.append("## Where the value actually comes from")
        lines.append("")
        lines.append(
            "Each driver's NPV split across its inputs by proportional "
            "sensitivity. Read this top-down: the first row is the number "
            "carrying the most weight in the entire case."
        )
        lines.append("")
        attribution = self.evidence_by_input()
        attribution_rows = [
            [
                "%s / %s" % (row["driver_label"], row["input"]),
                row["confidence"],
                fmt_pct(row["share_of_driver"]),
                fmt_currency(row["npv_attributed"], cur),
            ]
            for row in attribution[:BRIEF_ROWS]
        ]
        lines.append(
            table(
                ["Input", "Confidence", "Share of driver", "NPV attributed"],
                attribution_rows,
            )
        )
        lines.extend(_rows_left_out(len(attribution), "inputs carrying less value"))
        lines.append("")

        lines.append("## Cash flow")
        lines.append("")
        benefits = self.benefit_flows()
        costs = self.cost_flows()
        net = self.net_flows()
        running = finance.cumulative(net)
        flow_rows = []
        for period in range(self.horizon + 1):
            flow_rows.append(
                [
                    "Today" if period == 0 else "Year %d" % period,
                    fmt_currency(benefits[period], cur),
                    fmt_currency(-costs[period], cur),
                    fmt_currency(net[period], cur),
                    fmt_currency(running[period], cur),
                ]
            )
        lines.append(
            table(
                ["Period", "Benefit", "Cost", "Net", "Cumulative"],
                flow_rows,
            )
        )
        lines.append("")

        lines.append("## What would have to be true")
        lines.append("")
        lines.append(
            "Each row swings one input across its stated range while everything "
            "else holds at base. Sorted by how much the decision moves."
        )
        lines.append("")
        sensitivity = self.sensitivity()
        sens_rows = [
            [
                "%s / %s" % (row["driver_label"], row["input"]),
                row["confidence"],
                "%s to %s" % (fmt_multiple(row["low"]), fmt_multiple(row["high"])),
                fmt_currency(row["npv_low"], cur),
                fmt_currency(row["npv_high"], cur),
                "yes" if row["flips_decision"] else "no",
            ]
            for row in sensitivity[:BRIEF_ROWS]
        ]
        if sens_rows:
            lines.append(
                table(
                    [
                        "Input",
                        "Confidence",
                        "Range",
                        "NPV at low",
                        "NPV at high",
                        "Flips decision",
                    ],
                    sens_rows,
                )
            )
            lines.extend(
                _rows_left_out(len(sensitivity), "ranged inputs that move NPV less")
            )
        else:
            lines.append("_%s_" % NO_RANGE_NOTE)
        lines.append("")

        lines.append("## Floor case")
        lines.append("")
        lines.append(FLOOR_NOTE)
        lines.append("")
        lines.append(
            "- NPV at the floor: **%s** (%s vs base)"
            % (
                fmt_currency(floor["npv"], cur),
                fmt_currency(floor["delta_vs_base"], cur),
            )
        )
        lines.append(
            "- Discounted payback at the floor: %s"
            % payback_text(floor["payback_periods"], floor["payback_relapse"])
        )
        lines.append(
            "- %s"
            % ("**%s**%s" % FLOOR_HOLDS if floor["still_positive"] else FLOOR_FAILS)
        )
        lines.append("")

        lines.append("## Assumption ledger")
        lines.append("")
        lines.append(
            "Every number in this model, what kind of number it is, and where "
            "it came from. If a line here cannot survive a follow-up question, "
            "fix it before the meeting, not during it."
        )
        lines.append("")
        ledger_rows = []
        for driver in self.drivers:
            for name, inp in driver.inputs.items():
                low, high = inp.range
                ledger_rows.append(
                    [
                        driver.label,
                        name,
                        fmt_multiple(inp.value)
                        + (" %s" % inp.unit if inp.unit else ""),
                        inp.confidence,
                        "%s–%s" % (fmt_multiple(low), fmt_multiple(high))
                        if inp.swing
                        else "point estimate",
                        inp.source,
                    ]
                )
        lines.append(
            table(
                ["Driver", "Input", "Value", "Confidence", "Range", "Source"],
                ledger_rows,
            )
        )
        lines.append("")

        if self.costs:
            lines.append("## Cost lines")
            lines.append("")
            cost_rows = [
                [
                    cost.label,
                    fmt_currency(math.fsum(cost.schedule), cur),
                    cost.note or "",
                ]
                for cost in self.costs
            ]
            lines.append(table(["Cost", "Total", "Note"], cost_rows))
            lines.append("")

        lines.append("---")
        lines.append("")
        lines.append(
            "_Generated by [gtm-skills](https://github.com/erickdronski/gtm-skills). "
            "%s_" % PROVENANCE
        )
        return "\n".join(lines)


def payback_text(
    periods: Optional[float], relapse: Optional[Mapping[str, float]]
) -> str:
    """A payback figure, with the earlier break-even it does not count."""
    text = fmt_periods(periods)
    if relapse:
        text += " (first broke even at %s, below zero again in year %d)" % (
            fmt_periods(relapse["recovered"]),
            relapse["below_zero_again"],
        )
    return text


def payback_note(
    periods: Optional[float], relapse: Optional[Mapping[str, float]]
) -> Optional[str]:
    """The sentence that explains a lost recovery, or ``None`` without one."""
    if not relapse:
        return None
    lost = "the case first broke even at %s, fell below zero again in year %d" % (
        fmt_periods(relapse["recovered"]),
        relapse["below_zero_again"],
    )
    if periods is None:
        return "%s%s, and does not recover within the modeled horizon." % (
            lost[0].upper(),
            lost[1:],
        )
    return (
        "Discounted payback counts the recovery that lasts: %s, and recovered "
        "for good at %s." % (lost, fmt_periods(periods))
    )


def _rows_left_out(total: int, what: str) -> List[str]:
    """The note under a brief table cut at :data:`BRIEF_ROWS`, or nothing."""
    if total <= BRIEF_ROWS:
        return []
    return [
        "",
        "_%d more %s are not listed here; `--format html` and `--format json` "
        "include every one._" % (total - BRIEF_ROWS, what),
    ]


def _margin_of_safety(summary: Mapping[str, Any]) -> str:
    """Phrase the break-even multiplier in the direction it actually points.

    Below 1.0 the case has slack: benefits can slip and it still clears zero.
    Above 1.0 there is no margin at all — benefits have to *exceed* plan just
    to break even, which is the single most important thing a reviewer can
    know and the easiest thing for a rounded percentage to hide.
    """
    multiplier = summary.get("break_even_benefit_multiplier")
    if multiplier is None:
        return "n/a — no modeled benefit to shrink"
    if multiplier <= 0:
        # Only a case whose costs are all zero gets here. With no benefit
        # either its NPV is exactly zero: it breaks even, it does not clear
        # zero, which is what the floor verdict would say of it.
        return "no cost to recover — the case breaks even with no benefits at all"
    if multiplier < 1:
        share = fmt_pct(1 - multiplier)
        if share == "100%":
            # 100% below plan is no benefit at all, which leaves any cost
            # unpaid. A margin of 99.5% rounds up to that, so it is cut down
            # to a tenth of a point instead: 99.5%, and never past 99.9%.
            share = fmt_pct(min(math.floor((1 - multiplier) * 1000), 999) / 1000, 1)
        return "benefits can come in %s below plan and still break even" % share
    return "none — benefits must exceed plan by %s just to break even" % fmt_pct(
        multiplier - 1
    )


# -- loading and validation ---------------------------------------------


def validate_spec(spec: Mapping[str, Any]) -> ValueCase:
    """Validate a raw spec mapping and return a computed :class:`ValueCase`.

    Errors are raised eagerly and name the offending field, because the caller
    is usually an agent editing a JSON file and a vague error costs a round trip.
    """
    if not isinstance(spec, Mapping):
        raise SpecError("spec must be a JSON object")

    name = str(spec.get("name") or "").strip()
    if not name:
        raise SpecError("spec needs a 'name'")

    currency = str(spec.get("currency") or "USD").strip().upper()

    horizon = spec.get("horizon_years")
    if not isinstance(horizon, int) or isinstance(horizon, bool) or horizon < 1:
        raise SpecError("'horizon_years' must be an integer >= 1")
    if horizon > 10:
        raise SpecError(
            "'horizon_years' is %d. Cases longer than 10 years are not "
            "credible in software buying decisions; the discount rate swamps "
            "the tail and reviewers discount the whole document." % horizon
        )

    rate = spec.get("discount_rate_annual")
    if not isinstance(rate, (int, float)) or isinstance(rate, bool):
        raise SpecError("'discount_rate_annual' must be a number, e.g. 0.12")
    if not (-0.5 < rate < 1.0):
        raise SpecError(
            "'discount_rate_annual' of %r is outside any plausible cost of "
            "capital. Use a decimal: 12%% is 0.12, not 12." % rate
        )

    raw_drivers = spec.get("drivers")
    if not isinstance(raw_drivers, list) or not raw_drivers:
        raise SpecError("spec needs a non-empty 'drivers' array")

    raw_shared = spec.get("shared_inputs", {})
    if not isinstance(raw_shared, Mapping):
        raise SpecError("'shared_inputs' must be an object of named input definitions")
    shared_inputs: Dict[str, Input] = {}
    for key, definition in raw_shared.items():
        if not isinstance(key, str) or not key.strip():
            raise SpecError("shared input names must be non-empty strings")
        if isinstance(definition, Mapping) and "ref" in definition:
            raise SpecError(
                "shared input %r must define its evidence directly, without a ref" % key
            )
        try:
            shared_inputs[key] = validate_input(key, definition)
        except EvidenceError as exc:
            raise SpecError("shared input %r: %s" % (key, exc)) from exc

    drivers: List[Driver] = []
    seen_ids = set()
    for index, raw in enumerate(raw_drivers):
        drivers.append(_build_driver(raw, index, horizon, seen_ids, shared_inputs))
    used = {inp for d in drivers for inp in d.inputs.values()}
    unused = sorted(name for name, inp in shared_inputs.items() if inp not in used)
    if unused:
        raise SpecError("unused shared input(s): %s" % ", ".join(unused))

    costs: List[CostLine] = []
    raw_costs = spec.get("costs") or []
    if not isinstance(raw_costs, list):
        raise SpecError("'costs' must be an array")
    cost_ids = set()
    for index, raw in enumerate(raw_costs):
        costs.append(_build_cost(raw, index, horizon, cost_ids))

    if not costs:
        raise SpecError(
            "spec has no 'costs'. A benefit-only case is a wish list; include "
            "at least the subscription and the implementation effort."
        )

    # Only a missing or null meta means "none": [], 0, false and "" are not
    # objects either, and are refused like any other non-object.
    meta = spec.get("meta")
    if meta is None:
        meta = {}
    if not isinstance(meta, Mapping):
        raise SpecError(
            "'meta' must be an object, e.g. "
            '{"prepared_for": "...", "decision_date": "2026-09-30"}'
        )

    return ValueCase(
        name=name,
        currency=currency,
        horizon=horizon,
        discount_rate=float(rate),
        drivers=drivers,
        costs=costs,
        meta=meta,
    )


def _build_driver(
    raw: Any,
    index: int,
    horizon: int,
    seen_ids: set,
    shared_inputs: Mapping[str, Input],
) -> Driver:
    where = "drivers[%d]" % index
    if not isinstance(raw, Mapping):
        raise SpecError("%s must be an object" % where)

    driver_id = str(raw.get("id") or "").strip()
    if not driver_id:
        raise SpecError("%s needs an 'id'" % where)
    if driver_id in seen_ids:
        raise SpecError("duplicate driver id %r" % driver_id)
    seen_ids.add(driver_id)

    label = str(raw.get("label") or driver_id).strip()
    formula = str(raw.get("formula") or "").strip()
    if not formula:
        raise SpecError("driver %r needs a 'formula'" % driver_id)

    raw_inputs = raw.get("inputs")
    if not isinstance(raw_inputs, Mapping) or not raw_inputs:
        raise SpecError("driver %r needs a non-empty 'inputs' object" % driver_id)

    inputs: Dict[str, Input] = {}
    for input_name, raw_input in raw_inputs.items():
        try:
            if isinstance(raw_input, Mapping) and "ref" in raw_input:
                ref = raw_input["ref"]
                if len(raw_input) != 1:
                    raise EvidenceError(
                        "input %r must declare its shared ref alone" % input_name
                    )
                if not isinstance(ref, str) or ref not in shared_inputs:
                    raise EvidenceError(
                        "input %r references unknown shared input %r"
                        % (input_name, ref)
                    )
                inputs[input_name] = shared_inputs[ref]
            else:
                inputs[input_name] = validate_input(input_name, raw_input)
        except EvidenceError as exc:
            raise SpecError("driver %r: %s" % (driver_id, exc)) from exc

    try:
        referenced = referenced_names(formula)
    except ExpressionError as exc:
        raise SpecError("driver %r: %s" % (driver_id, exc)) from exc

    missing = [name for name in referenced if name not in inputs]
    if missing:
        raise SpecError(
            "driver %r references undefined input(s): %s. Declare them in "
            "'inputs' with a value, confidence, and source."
            % (driver_id, ", ".join(sorted(missing)))
        )
    unused = [name for name in inputs if name not in referenced]
    if unused:
        raise SpecError(
            "driver %r declares input(s) the formula never uses: %s. Either "
            "the formula is stale or the ledger is — both mislead a reviewer."
            % (driver_id, ", ".join(sorted(unused)))
        )

    ramp = raw.get("ramp")
    if ramp is None:
        ramp = [1.0] * horizon
    if not isinstance(ramp, list) or not ramp:
        raise SpecError("driver %r has an invalid 'ramp'" % driver_id)
    if len(ramp) > horizon:
        # The extra entries were silently ignored, so a ramp written for a
        # longer case read as if it had been applied.
        raise SpecError(
            "driver %r has %d ramp entries for a %d-year horizon. Give one per "
            "year; a shorter ramp holds its last value."
            % (driver_id, len(ramp), horizon)
        )
    for year, value in enumerate(ramp, start=1):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SpecError("driver %r ramp contains a non-number" % driver_id)
        if not is_finite(value):
            raise SpecError("driver %r ramp contains a non-finite value" % driver_id)
        if value < 0:
            raise SpecError("driver %r ramp contains a negative value" % driver_id)
        if value > 1:
            # A ramp of 5 multiplied a $200k driver into $1M a year without
            # a word. Growth is a claim about the inputs, so it belongs there.
            raise SpecError(
                "driver %r ramp is %r in year %d. Ramp is the share of run-rate "
                "value captured each year, from 0 to 1; growth beyond the run "
                "rate belongs in the formula or its inputs." % (driver_id, value, year)
            )
    ramp = [float(v) for v in ramp]

    realization = raw.get("realization", 1.0)
    if (
        isinstance(realization, bool)
        or not isinstance(realization, (int, float))
        or not (0 < realization <= 1)
    ):
        raise SpecError(
            "driver %r has realization %r; it must be greater than 0 and at "
            "most 1. Realization is the haircut between modeled and captured "
            "value — 1.0 claims you capture every modeled dollar, which is a "
            "position you should be prepared to defend." % (driver_id, realization)
        )

    # Sanity-check the formula evaluates at base before anyone builds on it.
    try:
        evaluate(formula, {name: inp.value for name, inp in inputs.items()})
    except ExpressionError as exc:
        raise SpecError("driver %r: %s" % (driver_id, exc)) from exc

    return Driver(
        id=driver_id,
        label=label,
        formula=formula,
        inputs=inputs,
        ramp=ramp,
        realization=float(realization),
        note=raw.get("note"),
    )


def _build_cost(raw: Any, index: int, horizon: int, seen_ids: set) -> CostLine:
    where = "costs[%d]" % index
    if not isinstance(raw, Mapping):
        raise SpecError("%s must be an object" % where)
    cost_id = str(raw.get("id") or "").strip()
    if not cost_id:
        raise SpecError("%s needs an 'id'" % where)
    if cost_id in seen_ids:
        raise SpecError("duplicate cost id %r" % cost_id)
    seen_ids.add(cost_id)

    schedule = raw.get("schedule")
    if not isinstance(schedule, list):
        raise SpecError(
            "cost %r needs a 'schedule' array with %d entries (period 0 "
            "through year %d)" % (cost_id, horizon + 1, horizon)
        )
    if len(schedule) != horizon + 1:
        raise SpecError(
            "cost %r has %d schedule entries but the horizon needs %d "
            "(period 0 is today, then one entry per year)"
            % (cost_id, len(schedule), horizon + 1)
        )
    for value in schedule:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise SpecError("cost %r schedule contains a non-number" % cost_id)
        if not is_finite(value):
            raise SpecError("cost %r schedule contains a non-finite value" % cost_id)
        if value < 0:
            raise SpecError(
                "cost %r has a negative entry. Costs are positive numbers in "
                "the schedule; the model subtracts them." % cost_id
            )

    return CostLine(
        id=cost_id,
        label=str(raw.get("label") or cost_id),
        schedule=[float(v) for v in schedule],
        note=raw.get("note"),
    )


def load_spec(path: str) -> ValueCase:
    """Read and validate a spec file from disk."""
    try:
        # Read as open_input reads: a byte-order mark is not an error, and
        # "-" is standard input.
        text = read_text(path, SpecError)
        raw = load_json(text, path, SpecError)
    except FileNotFoundError:
        raise SpecError("no such spec file: %s" % path)
    except json.JSONDecodeError as exc:
        raise SpecError("%s is not valid JSON: %s" % (_shown(path), exc)) from exc
    return validate_spec(raw)


def build(spec: Mapping[str, Any]) -> ValueCase:
    """Alias for :func:`validate_spec`, for callers who read better this way."""
    return validate_spec(spec)


# -- CLI ------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None, prog: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=prog or "python3 -m gtmkit.valuecase",
        epilog=exit_epilog(),
        description=(
            "Build an auditable business case from a declarative spec. "
            "Outputs a markdown brief, a self-contained HTML report to "
            "share, or the full JSON model."
        ),
    )
    parser.add_argument(
        "spec", help="path to the business-case JSON spec, or - for standard input"
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json", "html"),
        default="markdown",
        help="output format (default: markdown)",
    )
    parser.add_argument(
        "--out",
        help="write to this file instead of stdout",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate the spec and exit without producing output",
    )
    args = parser.parse_args(argv)

    try:
        case = load_spec(args.spec)
        # Building the whole model is part of the check: a range bound that
        # divides by zero is only reached when the sensitivity runs.
        model = case.to_dict()
        if args.check:
            output = ""
        elif args.format == "json":
            output = json.dumps(model, indent=2, sort_keys=False)
        elif args.format == "html":
            output = case.to_html()
        else:
            output = case.to_markdown()
    except (
        SpecError,
        EvidenceError,
        ExpressionError,
        finance.InvalidCashFlows,
    ) as exc:
        sys.stderr.write("spec error: %s\n" % exc)
        return 2

    if args.check:
        sys.stdout.write(
            "%s is valid: %d driver(s), %d cost line(s), %d-year horizon.\n"
            % (args.spec, len(case.drivers), len(case.costs), case.horizon)
        )
        return 0
    return emit(output, args.out)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run(main))
