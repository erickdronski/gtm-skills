"""Weighted rubric scoring with honest coverage reporting.

One engine serves three jobs that are the same math wearing different hats:
ICP fit scoring, deal qualification (MEDDPICC and friends), and account health.
Rather than three half-implementations, there is one rubric format and one
scorer::

    python3 -m gtmkit.scoring accounts.csv --rubric rubric.json

The feature that makes this worth using instead of a spreadsheet is **coverage**.
Every scoring model quietly treats missing data as bad data — an account with no
headcount on file scores like an account known to be tiny. That single behavior
has misdirected more territory plans than any modeling error, because it
systematically penalizes the accounts nobody has researched yet.

So this scorer tracks two numbers per record: the score, and the share of
weight that had data behind it. An account at 82% fit on 40% coverage is not a
good account; it is an unresearched one, and it gets flagged as such rather than
ranked next to a fully-diligenced peer.

Rubric format (see ``skills/icp-scoring/references/rubric-format.md``)::

    {
      "name": "ICP fit — mid-market logistics",
      "scale": 5,
      "tiers": [{"min": 0.8, "label": "A"}, {"min": 0.6, "label": "B"}],
      "disqualifiers": [
        {"field": "employees", "op": "<", "value": 50,
         "reason": "Below the support threshold where our ROI clears"}
      ],
      "criteria": [
        {"id": "employees", "label": "Headcount", "weight": 3,
         "type": "numeric",
         "bands": [{"min": 500, "score": 5}, {"min": 200, "score": 4},
                   {"min": 50, "score": 2}]},
        {"id": "uses_salesforce", "label": "Runs Salesforce", "weight": 2,
         "type": "boolean", "true_score": 5, "false_score": 1},
        {"id": "industry", "label": "Industry", "weight": 2,
         "type": "categorical",
         "map": {"logistics": 5, "manufacturing": 4}, "default": 1}
      ]
    }
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import re
import sys
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from .cli import (
    STDIN,
    emit,
    exit_epilog,
    input_name,
    load_json,
    main_input,
    one_stdin,
    open_input,
    read_text,
    run,
)
from .fmt import fmt_pct, table
from .numbers import NumberError, is_finite, parse_number

__all__ = [
    "Rubric",
    "RubricError",
    "column_key",
    "field_value",
    "main",
    "score_all",
    "score_record",
]

# Placeholders that mean "nobody filled this in", including what spreadsheets
# and CRMs write for an empty cell: Excel's #N/A, pandas' NaN, a typed TBD.
# "none" is not one of them: MEDDPICC records "identified_pain: none" as an
# answer, and a disqualifier keys on it.
_MISSING = (
    None,
    "",
    "unknown",
    "n/a",
    "na",
    "n.a.",
    "#n/a",
    "nan",
    "null",
    "tbd",
    "-",
    "--",
    "?",
)
_TRUE = ("true", "yes", "y", "1", "t")
_FALSE = ("false", "no", "n", "0", "f")


class RubricError(ValueError):
    """Raised for malformed rubrics or records."""


def column_key(name: Any) -> str:
    """A column or id as it is matched: case-insensitive, spaces as underscores.

    CRM exports title-case their headers ("Employees", "Support Tickets
    Monthly") while rubric ids are snake case. Matched exactly, every value
    went unread and every record was called unresearched.
    """
    return re.sub(r"[\s\-]+", "_", str(name).strip().lower())


def field_value(record: Mapping[str, Any], name: str) -> Any:
    """The record's value for ``name``: the exact key first, else by column_key."""
    if name in record:
        return record[name]
    wanted = column_key(name)
    for key, value in record.items():
        if key is not None and column_key(key) == wanted:
            return value
    return None


def _has_field(records: Sequence[Mapping[str, Any]], name: str) -> bool:
    wanted = column_key(name)
    return any(
        key is not None and column_key(key) == wanted
        for record in records
        for key in record
    )


class Criterion:
    __slots__ = (
        "bands",
        "default",
        "false_score",
        "id",
        "label",
        "map",
        "note",
        "true_score",
        "type",
        "weight",
    )

    def __init__(self, raw: Mapping[str, Any], scale: float) -> None:
        if not isinstance(raw, Mapping):
            raise RubricError("each criterion must be an object, got %r" % (raw,))
        self.id = str(raw.get("id") or "").strip()
        if not self.id:
            raise RubricError("every criterion needs an 'id'")
        self.label = str(raw.get("label") or self.id)
        weight = raw.get("weight", 1)
        if (
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not is_finite(weight)
        ):
            raise RubricError(
                "criterion %r has weight %r; a weight is a finite number"
                % (self.id, weight)
            )
        if weight <= 0:
            raise RubricError(
                "criterion %r has weight %r; drop it from the rubric rather "
                "than weighting it zero, so readers can see what you chose "
                "not to measure" % (self.id, weight)
            )
        self.weight = float(weight)
        self.type = str(raw.get("type") or "numeric").strip().lower()
        self.note = raw.get("note")

        self.bands = None
        self.true_score = None
        self.false_score = None
        self.map = None
        self.default = None

        if self.type == "numeric":
            bands = raw.get("bands")
            if not isinstance(bands, list) or not bands:
                raise RubricError(
                    "numeric criterion %r needs a non-empty 'bands' array" % self.id
                )
            parsed = []
            for band in bands:
                if not isinstance(band, Mapping) or "score" not in band:
                    raise RubricError(
                        "criterion %r has a malformed band: %r" % (self.id, band)
                    )
                for edge in ("min", "max"):
                    bound = band.get(edge)
                    if bound is not None and (
                        isinstance(bound, bool)
                        or not isinstance(bound, (int, float))
                        or not is_finite(bound)
                    ):
                        raise RubricError(
                            "criterion %r has a band whose %r is %r; band edges "
                            "are finite numbers" % (self.id, edge, bound)
                        )
                parsed.append(
                    {
                        "min": band.get("min"),
                        "max": band.get("max"),
                        "score": _check_score(band["score"], scale, self.id),
                    }
                )
            # Highest threshold first so the first match wins.
            parsed.sort(
                key=lambda b: b["min"] if b["min"] is not None else float("-inf"),
                reverse=True,
            )
            self.bands = parsed
        elif self.type == "boolean":
            self.true_score = _check_score(raw.get("true_score", scale), scale, self.id)
            self.false_score = _check_score(raw.get("false_score", 0), scale, self.id)
        elif self.type == "categorical":
            mapping = raw.get("map")
            if not isinstance(mapping, Mapping) or not mapping:
                raise RubricError(
                    "categorical criterion %r needs a non-empty 'map'" % self.id
                )
            self.map = {
                str(key).strip().lower(): _check_score(value, scale, self.id)
                for key, value in mapping.items()
            }
            self.default = _check_score(raw.get("default", 0), scale, self.id)
        else:
            raise RubricError(
                "criterion %r has unknown type %r; use numeric, boolean, or "
                "categorical" % (self.id, self.type)
            )

    def band_for(self, number: float) -> Optional[Dict[str, Any]]:
        """The band a numeric value falls in (highest threshold first), or None."""
        for band in self.bands or ():
            low = band["min"]
            high = band["max"]
            if low is not None and number < low:
                continue
            if high is not None and number > high:
                continue
            return band
        return None

    def score(self, value: Any) -> Optional[float]:
        """Score a raw value, or ``None`` when the data is missing or unreadable.

        Returning ``None`` rather than zero is the whole point — see the module
        docstring.
        """
        return self.read(value)[0]

    def read(self, value: Any) -> Tuple[Optional[float], Optional[str]]:
        """``(score, problem)`` for a raw value.

        A score of ``None`` with no problem means the value is missing. With a
        problem, the value is present but unreadable, and the problem says
        why. Both leave the criterion out of fit and coverage, but they are
        different findings: one is research to do, the other a cell to fix,
        and a "#N/A" or "3%" silently scored as false or as missing hid which.
        """
        # An explicit entry in a categorical map always wins over the
        # missing-data check. Otherwise a rubric that legitimately maps a
        # value like "unknown" as a *state* ("we asked, nobody could say")
        # would have that answer silently reclassified as "nobody filled the
        # field in" — two genuinely different things that would then be
        # impossible to tell apart in the coverage figure.
        if self.type == "categorical" and value is not None:
            explicit = self.map.get(str(value).strip().lower())
            if explicit is not None:
                return explicit, None

        if _is_missing(value):
            return None, None

        if self.type == "numeric":
            try:
                number = parse_number(value)
            except NumberError as exc:
                return None, str(exc)
            band = self.band_for(number)
            return (0.0 if band is None else band["score"]), None

        if self.type == "boolean":
            text = str(value).strip().lower()
            if isinstance(value, bool):
                text = "true" if value else "false"
            if text in _TRUE:
                return self.true_score, None
            if text in _FALSE:
                return self.false_score, None
            return None, "%r is not one of %s (true) or %s (false)" % (
                value,
                "/".join(_TRUE),
                "/".join(_FALSE),
            )

        key = str(value).strip().lower()
        return self.map.get(key, self.default), None


def _check_disqualifier_value(item: Mapping[str, Any]) -> Mapping[str, Any]:
    """Refuse a disqualifier ``value`` its operator cannot compare against.

    A missing value raised a KeyError traceback, and a value of the wrong type
    was worse: a text threshold for "<" never matched (the comparison error
    was swallowed), and a string for "in" was searched letter by letter.
    """
    field, op = item["field"], item["op"]
    if "value" not in item:
        raise RubricError("disqualifier on %r needs a 'value' to compare with" % field)
    value = item["value"]
    if op in ("in", "not in"):
        if not isinstance(value, list) or not value:
            raise RubricError(
                "disqualifier on %r uses %r, so 'value' must be a non-empty array, "
                "got %r" % (field, op, value)
            )
    elif op in ("<", "<=", ">", ">="):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not is_finite(value)
        ):
            raise RubricError(
                "disqualifier on %r uses %r, so 'value' must be a finite number, "
                "got %r" % (field, op, value)
            )
    elif isinstance(value, (list, dict)) or value is None:
        raise RubricError(
            "disqualifier on %r uses %r, so 'value' must be a single value, got %r"
            % (field, op, value)
        )
    return item


def _check_score(value: Any, scale: float, criterion_id: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RubricError(
            "criterion %r has a non-numeric score %r" % (criterion_id, value)
        )
    if not (0 <= value <= scale):
        raise RubricError(
            "criterion %r has score %r outside the 0–%s scale"
            % (criterion_id, value, scale)
        )
    return float(value)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    return bool(isinstance(value, str) and value.strip().lower() in _MISSING)


class Rubric:
    def __init__(self, raw: Mapping[str, Any]) -> None:
        if not isinstance(raw, Mapping):
            raise RubricError("rubric must be a JSON object")
        self.name = str(raw.get("name") or "Unnamed rubric")

        scale = raw.get("scale", 5)
        if isinstance(scale, bool) or not isinstance(scale, (int, float)) or scale <= 0:
            raise RubricError("'scale' must be a positive number")
        if not is_finite(scale):
            raise RubricError("'scale' must be a finite positive number")
        self.scale = float(scale)

        criteria = raw.get("criteria")
        if not isinstance(criteria, list) or not criteria:
            raise RubricError("rubric needs a non-empty 'criteria' array")
        self.criteria = [Criterion(item, self.scale) for item in criteria]

        seen = set()
        for criterion in self.criteria:
            if criterion.id in seen:
                raise RubricError("duplicate criterion id %r" % criterion.id)
            seen.add(criterion.id)

        self.disqualifiers = []
        for item in raw.get("disqualifiers") or []:
            if not isinstance(item, Mapping):
                raise RubricError("each disqualifier must be an object")
            field = item.get("field")
            op = item.get("op")
            if not field or op not in (
                "<",
                "<=",
                ">",
                ">=",
                "==",
                "!=",
                "in",
                "not in",
            ):
                raise RubricError(
                    "disqualifier needs 'field' and a valid 'op' "
                    "(<, <=, >, >=, ==, !=, in, not in): %r" % (item,)
                )
            if not item.get("reason"):
                raise RubricError(
                    "disqualifier on %r needs a 'reason'. A record removed "
                    "without a stated reason looks like a bug to whoever "
                    "reviews the list." % field
                )
            self.disqualifiers.append(_check_disqualifier_value(item))

        # Below this share of scoring weight, a record is not ranked at all.
        # It is held out as "research this first", because a fit score built on
        # a minority of the criteria is an opinion wearing a percentage sign.
        min_coverage = raw.get("min_coverage", 0.6)
        if (
            isinstance(min_coverage, bool)
            or not isinstance(min_coverage, (int, float))
            or not (0 <= min_coverage <= 1)
        ):
            raise RubricError("'min_coverage' must be between 0 and 1")
        self.min_coverage = float(min_coverage)

        self.tiers = _parse_tiers(raw.get("tiers"))

        self.total_weight = sum(c.weight for c in self.criteria)

    def tier(self, fit: float) -> str:
        # _parse_tiers guarantees a tier starting at 0, so every fit has one.
        for entry in self.tiers:
            if fit >= entry["min"]:
                return entry["label"]
        raise RubricError("fit %r is below every tier" % fit)  # pragma: no cover


_DEFAULT_TIERS = (
    {"min": 0.8, "label": "A"},
    {"min": 0.6, "label": "B"},
    {"min": 0.4, "label": "C"},
    {"min": 0.0, "label": "D"},
)
# The scorer's own labels: a disqualified record is OUT and an under-researched
# one UNKNOWN, and the ranking sorts on them, so a tier may not borrow either.
_RESERVED_TIERS = ("OUT", "UNKNOWN")


def _parse_tiers(raw: Any) -> List[Dict[str, Any]]:
    """Validate ``tiers``, highest first, so every fit from 0 to 1 has a label.

    A score below the lowest tier used to take that tier's label anyway: a
    32% fit was called "Tier 2" by a rubric whose Tier 2 starts at 55%. The
    lowest tier must therefore start at 0, which says in the rubric what a
    score below every real tier is called instead of leaving it to chance.
    """
    if raw is None:
        return [dict(tier) for tier in _DEFAULT_TIERS]
    if not isinstance(raw, list) or not raw:
        raise RubricError(
            "'tiers' must be a non-empty array of objects such as "
            '{"min": 0.8, "label": "A"}; leave it out for the A/B/C/D default'
        )
    parsed: List[Dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            raise RubricError(
                "each tier must be an object with 'min' and 'label': %r" % (entry,)
            )
        label = entry.get("label")
        if isinstance(label, bool) or not isinstance(label, (str, int, float)):
            raise RubricError("tier %r needs a 'label'" % (dict(entry),))
        label = str(label).strip()
        if not label:
            raise RubricError("tier %r needs a non-empty 'label'" % (dict(entry),))
        if label.upper() in _RESERVED_TIERS:
            raise RubricError(
                "tier label %r is reserved: the scorer labels disqualified "
                "records OUT and under-researched ones UNKNOWN" % label
            )
        low = entry.get("min")
        if (
            isinstance(low, bool)
            or not isinstance(low, (int, float))
            or not is_finite(low)
            or not 0 <= low <= 1
        ):
            raise RubricError(
                "tier %r needs a 'min' between 0 and 1, the share of the "
                "maximum score where it starts (0.8 for 80%%); got %r" % (label, low)
            )
        parsed.append({"min": float(low), "label": label})
    for key in ("label", "min"):
        values = [tier[key] for tier in parsed]
        repeated = sorted({v for v in values if values.count(v) > 1}, key=str)
        if repeated:
            raise RubricError(
                "two tiers share the %s %r; each tier needs its own"
                % (key, repeated[0])
            )
    parsed.sort(key=lambda tier: tier["min"], reverse=True)
    lowest = parsed[-1]
    if lowest["min"] > 0:
        raise RubricError(
            "the lowest tier, %r, starts at %s, so a score below it would get a "
            "tier it does not meet. Add a tier that starts at 0 for those "
            'records, for example {"min": 0, "label": "Below %s"}'
            % (lowest["label"], fmt_pct(lowest["min"]), lowest["label"])
        )
    return parsed


def _disqualified(rubric: Rubric, record: Mapping[str, Any]) -> Optional[str]:
    for rule in rubric.disqualifiers:
        value = field_value(record, rule["field"])
        if _is_missing(value):
            continue
        op = rule["op"]
        target = rule["value"]
        try:
            if op in ("<", "<=", ">", ">="):
                number = parse_number(value)
                target_number = float(target)
                hit = (
                    (op == "<" and number < target_number)
                    or (op == "<=" and number <= target_number)
                    or (op == ">" and number > target_number)
                    or (op == ">=" and number >= target_number)
                )
            elif op == "==":
                hit = str(value).strip().lower() == str(target).strip().lower()
            elif op == "!=":
                hit = str(value).strip().lower() != str(target).strip().lower()
            elif op == "in":
                hit = str(value).strip().lower() in [
                    str(t).strip().lower() for t in target
                ]
            else:  # not in
                hit = str(value).strip().lower() not in [
                    str(t).strip().lower() for t in target
                ]
        except (TypeError, ValueError):
            continue
        if hit:
            return str(rule["reason"])
    return None


def score_record(rubric: Rubric, record: Mapping[str, Any]) -> Dict[str, Any]:
    """Score one record, reporting both fit and how much data backed it."""
    disqualifier = _disqualified(rubric, record)

    earned = 0.0
    known_weight = 0.0
    detail: List[Dict[str, Any]] = []
    missing: List[str] = []
    unreadable: List[Dict[str, Any]] = []

    for criterion in rubric.criteria:
        raw_value = field_value(record, criterion.id)
        points, problem = criterion.read(raw_value)
        if points is None:
            entry = {
                "id": criterion.id,
                "label": criterion.label,
                "weight": criterion.weight,
                "value": None,
                "score": None,
            }
            if problem:
                entry.update(value=raw_value, unreadable=problem)
                unreadable.append(
                    {
                        "criterion": criterion.label,
                        "value": raw_value,
                        "reason": problem,
                    }
                )
            else:
                missing.append(criterion.label)
            detail.append(entry)
            continue
        known_weight += criterion.weight
        earned += points * criterion.weight
        entry = {
            "id": criterion.id,
            "label": criterion.label,
            "weight": criterion.weight,
            "value": raw_value,
            "score": points,
        }
        if criterion.type == "numeric":
            # Which band matched, as the rubric reference promises; None when
            # the value fell below every band and scored 0.
            band = criterion.band_for(parse_number(raw_value))
            entry["band"] = (
                None if band is None else {"min": band["min"], "max": band["max"]}
            )
        detail.append(entry)

    # Fit is computed over *known* weight only, so an unresearched account is
    # reported as low-coverage rather than low-fit. Scoring it over total
    # weight would bury good accounts nobody has looked at yet.
    fit = (earned / (known_weight * rubric.scale)) if known_weight else 0.0
    coverage = known_weight / rubric.total_weight if rubric.total_weight else 0.0

    if disqualifier:
        tier = "OUT"
    elif coverage < rubric.min_coverage:
        tier = "UNKNOWN"
    else:
        tier = rubric.tier(fit)

    return {
        "record": dict(record),
        "fit": fit,
        "coverage": coverage,
        "tier": tier,
        "disqualified": disqualifier is not None,
        "disqualifier_reason": disqualifier,
        "missing_criteria": missing,
        "unreadable": unreadable,
        "detail": detail,
        "confidence_note": _confidence_note(
            coverage,
            missing,
            rubric.min_coverage,
            [item["criterion"] for item in unreadable],
        ),
    }


def _confidence_note(
    coverage: float,
    missing: Sequence[str],
    min_coverage: float = 0.6,
    unreadable: Sequence[str] = (),
) -> str:
    if coverage >= 0.999:
        return "Fully covered."
    gaps = []
    if missing:
        gaps.append(("Missing", ", ".join(missing)))
    if unreadable:
        gaps.append(("Unreadable", ", ".join(unreadable)))
    if coverage >= min_coverage:
        verb = {"Missing": "fill", "Unreadable": "fix"}
        return "%s — %s these before acting on the rank." % (
            "; ".join("%s %s" % gap for gap in gaps),
            " or ".join(verb[kind] for kind, _ in gaps),
        )
    return (
        "Only %s of scoring weight has data. This is not a low-fit record, it "
        "is an unresearched one. %s"
        % (fmt_pct(coverage), "; ".join("%s: %s" % gap for gap in gaps))
    )


def score_all(
    rubric: Rubric, records: Sequence[Mapping[str, Any]]
) -> List[Dict[str, Any]]:
    """Score and rank records, qualified first, then by fit."""
    scored = [score_record(rubric, record) for record in records]
    # Order: researched and qualified first, then under-researched, then
    # disqualified. Sorting purely by fit would float a barely-researched
    # record above a fully-diligenced one, which is the exact mistake the
    # coverage metric exists to prevent.
    scored.sort(
        key=lambda r: (
            r["disqualified"],
            r["tier"] == "UNKNOWN",
            -(r["fit"] if not r["disqualified"] else 0),
            -r["coverage"],
        )
    )
    return scored


def to_markdown(
    rubric: Rubric, scored: Sequence[Mapping[str, Any]], name_field: str
) -> str:
    lines: List[str] = []
    lines.append("# %s" % rubric.name)
    lines.append("")

    qualified = [r for r in scored if not r["disqualified"]]
    unknown = [r for r in qualified if r["tier"] == "UNKNOWN"]
    lines.append(
        "%d record(s) scored against %d criteria. %d disqualified, %d ranked, "
        "%d held back as insufficiently researched."
        % (
            len(scored),
            len(rubric.criteria),
            len(scored) - len(qualified),
            len(qualified) - len(unknown),
            len(unknown),
        )
    )
    lines.append("")

    records = [entry["record"] for entry in scored]
    for criterion in unmatched_criteria(rubric, records):
        lines.append(
            "- **No column matches criterion %r (%s)**, so every record counts it "
            "as missing. The file's columns: %s."
            % (criterion.id, criterion.label, _columns(records))
        )
    if not _has_field(records, name_field) and records and records[0]:
        first = next(iter(records[0]))
        lines.append(
            "- No %r column, so records are labelled by %r, the first column; "
            "pass --name-field to choose another." % (name_field, first)
        )
        name_field = first
    if lines[-1] != "":
        lines.append("")

    rows = []
    for entry in scored:
        record = entry["record"]
        rows.append(
            [
                _label(record, name_field),
                entry["tier"],
                fmt_pct(entry["fit"]) if not entry["disqualified"] else "—",
                fmt_pct(entry["coverage"]),
                entry["disqualifier_reason"] or entry["confidence_note"],
            ]
        )
    lines.append(table(["Record", "Tier", "Fit", "Coverage", "Notes"], rows))
    lines.append("")

    unreadable = [
        (_label(entry["record"], name_field), item)
        for entry in scored
        for item in entry.get("unreadable", ())
    ]
    if unreadable:
        lines.append("## Values that could not be read")
        lines.append("")
        lines.append(
            "Each of these was left out of its record's fit and coverage, as a "
            "missing value is. Fix the cell rather than the rubric."
        )
        lines.append("")
        lines.append(
            table(
                ["Record", "Criterion", "Value", "Why"],
                [
                    [name, item["criterion"], str(item["value"]), item["reason"]]
                    for name, item in unreadable
                ],
            )
        )
        lines.append("")

    if unknown:
        lines.append("## Research these before ranking them")
        lines.append("")
        lines.append(
            "These records fell below %s data coverage. Ranking them against "
            "fully-researched peers would be comparing a measurement to a "
            "guess." % fmt_pct(rubric.min_coverage)
        )
        lines.append("")
        for entry in unknown:
            lines.append(
                "- **%s** — missing %s"
                % (
                    _label(entry["record"], name_field),
                    ", ".join(entry["missing_criteria"]),
                )
            )
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "_Generated by [gtm-skills](https://github.com/erickdronski/gtm-skills)._"
    )
    return "\n".join(lines)


def unmatched_criteria(
    rubric: Rubric, records: Sequence[Mapping[str, Any]]
) -> List[Criterion]:
    """Criteria no record has a column for, which every record counts as missing.

    Usually a header that does not match the id; listed above the results so
    a file of "unresearched" records is not mistaken for a finding.
    """
    return [c for c in rubric.criteria if not _has_field(records, c.id)]


def _columns(records: Sequence[Mapping[str, Any]]) -> str:
    seen: Dict[str, None] = {}
    for record in records:
        for key in record:
            if key is not None:
                seen.setdefault(str(key))
    return ", ".join(seen) or "(none)"


def _label(record: Mapping[str, Any], name_field: str) -> str:
    value = field_value(record, name_field)
    return "(unnamed)" if value in (None, "") else str(value)


def load_records(path: str) -> List[Dict[str, Any]]:
    """Load records from CSV or JSON, inferring from the extension.

    Standard input ("-") has no extension, so it is read as JSON when its
    first character is "[" or "{", and as CSV otherwise.
    """
    if path == STDIN:
        text = read_text(path, RubricError, "utf-8-sig", "")
        if text.lstrip()[:1] in ("[", "{"):
            return _json_records(load_json(text, path, RubricError), path)
        with _csv_errors(path):
            return list(csv.DictReader(io.StringIO(text, newline="")))
    if path.lower().endswith(".json"):
        with open_input(path, RubricError) as handle:
            return _json_records(load_json(handle, path, RubricError), path)
    with open_input(path, RubricError, "utf-8-sig", "") as handle:
        return list(csv.DictReader(handle))


@contextlib.contextmanager
def _csv_errors(path: str) -> Iterator[None]:
    try:
        yield
    except csv.Error as exc:
        raise RubricError("%s is not valid CSV: %s" % (input_name(path), exc)) from exc


def _json_records(data: Any, path: str) -> List[Dict[str, Any]]:
    """The records in parsed JSON: an array, or an object with "records"."""
    name = input_name(path)
    if isinstance(data, dict):
        data = data.get("records", [])
    if not isinstance(data, list):
        raise RubricError(
            "%s must contain a JSON array of records (or an object with a "
            "'records' array)" % name
        )
    for number, record in enumerate(data, start=1):
        if not isinstance(record, dict):
            # A container is named, not printed: it may be nested too deeply
            # to print, or simply too long for one line.
            shown = "an array" if isinstance(record, list) else "%r" % (record,)
            raise RubricError(
                "%s: record %d is %s, not an object of field values"
                % (name, number, shown)
            )
    return data


def main(argv: Optional[Sequence[str]] = None, prog: Optional[str] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=prog or "python3 -m gtmkit.scoring",
        epilog=exit_epilog(),
        description=(
            "Score records against a weighted rubric, reporting both fit and "
            "how much of the score had real data behind it."
        ),
    )
    parser.add_argument(
        "records",
        nargs="?",
        help="path to records CSV or JSON, or - for standard input",
    )
    parser.add_argument(
        "--rubric", required=True, help="path to rubric JSON, or - for standard input"
    )
    parser.add_argument(
        "--records",
        dest="records_option",
        metavar="RECORDS",
        help="the same records, given as an option, as before the argument form",
    )
    parser.add_argument(
        "--name-field",
        default="name",
        help="field to display as the record label (default: name)",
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
    args.records = main_input(
        parser, args.records, args.records_option, "records", "--records"
    )

    try:
        one_stdin(RubricError, args.rubric, args.records)
        with open_input(args.rubric, RubricError) as handle:
            rubric = Rubric(load_json(handle, args.rubric, RubricError))
        records = load_records(args.records)
    except FileNotFoundError as exc:
        sys.stderr.write("file not found: %s\n" % exc.filename)
        return 2
    except json.JSONDecodeError as exc:
        sys.stderr.write("invalid JSON: %s\n" % exc)
        return 2
    except RubricError as exc:
        sys.stderr.write("rubric error: %s\n" % exc)
        return 2

    if not records:
        sys.stderr.write("no records found in %s\n" % args.records)
        return 2

    scored = score_all(rubric, records)
    output = (
        json.dumps(
            {
                "rubric": rubric.name,
                "columns_not_found": [
                    c.id for c in unmatched_criteria(rubric, records)
                ],
                "results": scored,
            },
            indent=2,
            default=str,
        )
        if args.format == "json"
        else to_markdown(rubric, scored, args.name_field)
    )

    return emit(output, args.out)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(run(main))
