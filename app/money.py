"""
money.py: money as whole cents.

Every amount in Balance is an integer number of cents: $31.47 is 3147. Floats
can't hold most cents exactly (0.1 + 0.2 isn't 0.3), and over 26 periods of
carry-forward a stray fraction of a cent turns into a wrong balance. Integers
add up exactly. Dollars appear only when a page shows a number.

Signs: negative means money out of the account (a purchase), positive means
money in (a paycheck, a refund). The same convention as a bank statement.

No floats anywhere: 0.1 + 0.2 isn't quite 0.3 in floating point.
"""

import re
from decimal import Decimal, InvalidOperation

_CLEAN = re.compile(r"[,$\s]")


def parse_cents(text):
    """
    Turn the ways banks write money into cents. Raises ValueError if it isn't money.

        '1234.56' -> 123456     '$1,234.56' -> 123456     '-12.34' -> -1234
        '(12.34)' -> -1234      '$ 29.23'   -> 2923       '1,234'  -> 123400
        '+$50'    -> 5000

    Parentheses mean negative (accounting style). Goes through Decimal, never
    float, so '0.29' is exactly 29.
    """
    if isinstance(text, bool):
        raise ValueError(f"not an amount: {text!r}")
    if isinstance(text, int):
        return text * 100
    if isinstance(text, (float, Decimal)):
        return int((Decimal(str(text)) * 100).quantize(Decimal(1)))
    if text is None:
        raise ValueError("empty amount")
    s = str(text).strip()
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1]
    s = _CLEAN.sub("", s)
    if s.startswith("-"):
        negative = not negative
        s = s[1:]
    if s.startswith("+"):
        s = s[1:]
    if not re.fullmatch(r"\d+(\.\d{1,2})?", s):
        raise ValueError(f"not an amount: {text!r}")
    try:
        cents = int(Decimal(s) * 100)
    except InvalidOperation:
        raise ValueError(f"not an amount: {text!r}") from None
    return -cents if negative else cents


def fmt(cents):
    """Display: 123450 -> '$1,234.50'; negatives as '-$12.34'; None -> ''."""
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    whole, part = divmod(abs(cents), 100)
    return f"{sign}${whole:,}.{part:02d}"


def pct_of(cents, percent):
    """`percent` (a float like 0.35) of an amount, rounded to the nearest cent."""
    return int((Decimal(cents) * Decimal(str(percent))).quantize(Decimal(1)))
