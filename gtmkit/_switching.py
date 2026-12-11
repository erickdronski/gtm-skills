"""Bounded NPV break-even points for one varying assumption.

Cash-flow schedules and discounting are linear in each run rate. A formula
degree bound therefore also bounds NPV, even across several shared references.
Only the existing model evaluates formulas. In particular a sign change across
a pricing step or a pole is not evidence of a root.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Dict, Mapping

from .evidence import Input

NOTE = (
    "Ranking includes base, both bounds and any quadratic turning point. "
    "Break-even estimates are rounded and apply only inside the stated range. "
    "For an unresolved result, test both sides of any tier or discontinuity."
)


def solve(
    inp: Input,
    degree: int,
    base: float,
    npv_low: float,
    npv_high: float,
    npv_at: Callable[[float], float],
) -> Dict[str, Any]:
    """Find all verifiable zeros inside the declared range, in input units."""
    low, high = inp.range
    result: Dict[str, Any] = {
        "status": "unresolved",
        "values": [],
        "positive_when": None,
        "unit": inp.unit,
    }
    if low == high:
        result.update(status="fixed", values=[low] if npv_low == 0 else [])
        return result
    if degree > 2:
        result["reason"] = "unsupported_formula"
        return result

    # Split a quadratic at its vertex. Checking only endpoint signs misses
    # two crossings, and a tangent is break-even without a change of sign.
    points = [(low, npv_low), (high, npv_high)]
    scale = max(abs(base), abs(npv_low), abs(npv_high))
    a = 0.0
    if degree == 2:
        middle = low / 2 + high / 2
        if not low < middle < high:
            return dict(result, reason="precision")
        mid_npv = npv_at(middle)
        scale = max(scale, abs(mid_npv))
        if scale:
            # In t = (x - low) / (high - low), y = a*t*t + b*t + c.
            # Scaling before subtraction avoids squaring large cash flows.
            left, right = npv_low / scale, npv_high / scale
            a = 2 * (left + right - 2 * mid_npv / scale)
            if abs(right - left) < abs(a):
                t = 0.5 + (left - right) / (2 * a)
                vertex = (1 - t) * low + t * high
                if not low < vertex < high:
                    return dict(result, reason="precision")
                value = npv_at(vertex)
                result["turning_point"] = {"input": vertex, "npv": value}
                if 0 < abs(value) < scale * 1e-13:
                    # The difference between two close roots and none is
                    # smaller than we can safely infer from these cash flows.
                    return dict(result, reason="precision")
                points.insert(1, (vertex, value))
    if not scale:
        return dict(result, status="all", positive_when="never")

    # Cancellation can make a linear expression look flat at both ends
    # while the actual base evaluates to a loss. Check the model we fitted.
    span = high - low
    if not math.isfinite(span):
        return dict(result, reason="precision")
    t = (inp.value - low) / span
    predicted = (1 - t) * (npv_low / scale) + t * (npv_high / scale) + a * t * (t - 1)
    if abs(predicted - base / scale) > 1e-10:
        return dict(result, reason="precision")

    roots = [x for x, value in points if value == 0]
    for (lo, y_lo), (hi, y_hi) in zip(points, points[1:]):
        if not (y_lo < 0 < y_hi or y_hi < 0 < y_lo):
            continue
        # Interpolation is exact for affine cases. On a monotone quadratic
        # segment use a bracketed search. Recheck every candidate against
        # the original discounted cash flows, including all shared uses.
        if degree == 2:
            for _ in range(64):
                x = lo / 2 + hi / 2
                y = npv_at(x)
                if y == 0 or x in (lo, hi):
                    break
                if (y < 0) == (y_lo < 0):
                    lo = x
                else:
                    hi = x
            else:
                return dict(result, reason="precision")
        else:
            weight = abs(y_lo / scale) + abs(y_hi / scale)
            x = (abs(y_hi / scale) / weight) * lo + (abs(y_lo / scale) / weight) * hi
        if not low < x < high or abs(npv_at(x)) > scale * 1e-10:
            return dict(result, reason="precision")
        roots.append(x)

    roots.sort()
    if len(roots) == 2:
        if roots[0] == roots[1]:
            return dict(result, reason="precision")
        positive = "between" if points[1][1] > 0 else "outside"
        if roots == [low, high] and positive == "outside":
            positive = "never"
        return dict(result, status="multiple", values=roots, positive_when=positive)
    if not roots:
        positive = "throughout" if npv_low > 0 else "never"
        return dict(result, status="none", positive_when=positive)
    if len(points) == 3 and points[1][1] == 0:
        positive = "except" if npv_low > 0 else "never"
        return dict(result, status="touch", values=roots, positive_when=positive)
    positive = "never"
    if npv_low > 0:
        positive = "below"
    elif npv_high > 0:
        positive = "above"
    return dict(result, status="single", values=roots, positive_when=positive)


def describe(solution: Mapping[str, Any]) -> str:
    """Shared wording for the Markdown and HTML reports."""
    status = solution["status"]
    positive = solution["positive_when"]
    if status == "unresolved":
        if solution["reason"] == "precision":
            return "Unresolved at numeric precision"
        return "Unresolved for this formula"
    if status == "fixed":
        return "Fixed at break-even" if solution["values"] else "Fixed away from zero"
    if status == "all":
        return "Zero throughout"
    if status == "none":
        return (
            "Positive throughout" if positive == "throughout" else "Negative throughout"
        )

    def display(value: float) -> str:
        if solution["unit"] == "fraction" and math.isfinite(value * 100):
            return "%.4g%%" % (value * 100)
        return "%.6g" % value

    labels = [display(value) for value in solution["values"]]
    if len(labels) == 2 and labels[0] == labels[1]:
        labels = [repr(value) for value in solution["values"]]
    values = " and ".join(labels)
    if positive == "never":
        return "Zero at %s, negative elsewhere" % values
    if positive == "except":
        return "Zero at %s, positive elsewhere" % values
    return "Positive %s %s" % (positive, values)
