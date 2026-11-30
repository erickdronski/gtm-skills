"""One strict reader for numbers typed by people and exported by tools.

Survey answers, CRM amounts and account fields arrive as text, written in
whichever convention the person or the export used. Read leniently, the same
text means different numbers: ``19,50`` is nineteen and a half in Berlin and
one thousand nine hundred and fifty to ``float(s.replace(",", ""))``, and
``€5.000,00`` became five. A misread value is worse than a missing one,
because it passes every later check and moves the result without a trace.

So the rule here is to accept only what has one reading and to refuse the
rest with a reason the caller lists:

* a point is the decimal separator: ``1234.5``, ``-0.25``, ``.5``, ``1e6``;
* thousands may be grouped in threes with commas, spaces or apostrophes,
  one kind per number: ``1,234,567.89``, ``1 234 567``, ``1'234.50``;
* a currency symbol (``$ € £ ¥ ₹``, ``US$``, ``CA$``, ``A$``) or the ISO code
  of the analysis's currency may lead or trail: ``£31,000``, ``31.000,00 €``
  is still refused for its separators, ``GBP 31,000`` is read;
* refused, with the reason: a decimal comma (``19,50``), a point used to
  group thousands or that could be read either way (``5.000,00``,
  ``12.500``), a percent sign (the unit is the caller's to state), anything
  else that is not a number, ``inf`` and ``nan``, and magnitudes above
  :data:`MAX_MAGNITUDE`, where float arithmetic later overflows.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

__all__ = ["MAX_MAGNITUDE", "NumberError", "is_finite", "parse_number"]

#: Larger than any amount, price or count a go-to-market file holds (a
#: thousand trillion), and small enough that squaring it, as a forecast's
#: variance does, stays finite.
MAX_MAGNITUDE = 1e15


class NumberError(ValueError):
    """A value that is not a number this module will read; ``str()`` says why."""


_SYMBOLS = ("US$", "CA$", "A$", "$", "€", "£", "¥", "₹")
# Thousands separators: comma, space, apostrophe, and the no-break and
# narrow no-break spaces spreadsheets put in formatted numbers.
_SEPARATORS = ", '\u00a0\u202f"
_PLAIN = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
# Thousands grouped in threes by one separator, then an optional point decimal.
_GROUPED = re.compile(
    r"^[+-]?\d{1,3}(?P<sep>[%s])\d{3}(?:(?P=sep)\d{3})*(\.\d+)?$" % _SEPARATORS
)
# One to three leading digits (not a lone zero), then points each followed by
# exactly three digits: "12.500" is 12.5 to one reader and 12,500 to another,
# and "1.234.567" groups thousands with points.
_POINT_GROUPS = re.compile(r"^[+-]?[1-9]\d{0,2}(\.\d{3})+$")
_DECIMAL_COMMA = re.compile(r"^[+-]?[\d.]*\d,\d+$")


def is_finite(value: Any) -> bool:
    """``math.isfinite`` that answers False, not OverflowError, for a huge int.

    JSON integers have no size limit, so a spec value of 400 digits reaches
    every finiteness check, and ``math.isfinite`` raised on it.
    """
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def parse_number(value: Any, currency: Optional[str] = None) -> float:
    """Read ``value`` as a finite number, or raise :class:`NumberError`.

    ``currency`` is the analysis's ISO code (``"GBP"``); when given, that code
    may lead or trail the number as a symbol can. Numbers that are already
    ``int`` or ``float`` (from JSON) are checked for finiteness and size only.
    Callers decide what counts as missing before calling this.
    """
    if isinstance(value, bool):
        raise NumberError("%r is true/false, not a number" % (value,))
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            raise NumberError(_too_large(value)) from None
        if math.isnan(number) or math.isinf(number):
            raise NumberError("%r is not a finite number" % (value,))
        return _checked(number, value)
    if not isinstance(value, str):
        raise NumberError("%r is not a number" % (value,))
    text = _strip_currency(value.strip(), currency)
    if text.endswith("%"):
        raise NumberError(
            "%r has a percent sign; write it as a plain number in the units the "
            "file expects (0.13 or 13, not 13%%)" % value
        )
    if _POINT_GROUPS.match(text):
        if text.count(".") > 1:
            raise NumberError(
                "%r groups thousands with points; write it with commas for "
                "thousands (1,234,567) or with none" % value
            )
        raise NumberError(
            "%r could be read two ways (a decimal point, or a point grouping "
            "thousands); write it without the point, or with commas for "
            "thousands and a point for decimals" % value
        )
    if _PLAIN.match(text):
        return _checked(float(text), value)
    if _GROUPED.match(text):
        return _checked(float(re.sub("[%s]" % _SEPARATORS, "", text)), value)
    if _DECIMAL_COMMA.match(text):
        raise NumberError(
            "%r uses a comma as the decimal separator; write decimals with a point "
            "(19.50) and group thousands with commas (1,950)" % value
        )
    raise NumberError("%r is not a number" % value)


def _strip_currency(text: str, currency: Optional[str]) -> str:
    """Drop one currency marker before or after the number, with its spaces."""
    markers = list(_SYMBOLS)
    if currency and currency.strip():
        markers.insert(0, currency.strip().upper())
    sign = ""
    if text[:1] in ("+", "-"):
        # A sign before the symbol: "-$1,200".
        sign, text = text[0], text[1:].lstrip()
    upper = text.upper()
    for marker in markers:
        if upper.startswith(marker):
            return sign + text[len(marker) :].strip()
        if upper.endswith(marker):
            return sign + text[: -len(marker)].strip()
    return sign + text


def _checked(number: float, original: Any) -> float:
    # A string of 400 digits reads as inf without an error; it is too large,
    # not "infinity".
    if math.isinf(number) or abs(number) > MAX_MAGNITUDE:
        raise NumberError(_too_large(original))
    return number


def _too_large(original: Any) -> str:
    text = str(original)
    shown = text if len(text) <= 24 else text[:20] + "..."
    return (
        "%r is larger than %s, beyond any amount, price or count an analysis "
        "here expects" % (shown, "{:,.0f}".format(MAX_MAGNITUDE))
    )


if __name__ == "__main__":  # pragma: no cover
    # A library module, not an analysis; running it used to exit 0 silently.
    import sys

    sys.stderr.write(
        "gtmkit.numbers is a library module, not a command. Run gtmkit (or "
        "python3 -m gtmkit) to list the analyses.\n"
    )
    raise SystemExit(2)
