"""T1–T3: parsing helpers. Rules: TASKS.md and DATASET.md."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

TASHKENT_TZ = dt.timezone(dt.timedelta(hours=5))

_EMPTY_AMOUNT_TOKENS = frozenset({"", "-", "n/a", "na", "null", "none"})
_CURRENCY_RE = re.compile(r"(?i)(?:so'm|som|uzs|usd|kzt|\$)")
_WHITESPACE_RE = re.compile(r"[\s\u00a0\u202f\u2009]+")

_DT_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:\d{2})?$"
)
_DT_EU_RE = re.compile(
    r"^(\d{2})\.(\d{2})\.(\d{4}) (\d{2}):(\d{2})(?::(\d{2}))?$"
)
_DT_US_RE = re.compile(
    r"^(\d{2})/(\d{2})/(\d{4}) (\d{2}):(\d{2})(?::(\d{2}))?$"
)
_EPOCH_RE = re.compile(r"^\d{9,11}$")

_DATE_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DATE_EU_RE = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})$")
_DATE_US_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")

_WEIGHT_RE = re.compile(r"^\s*(-?\d+(?:[.,]\d+)?)\s*(kg|g)?\s*$", re.IGNORECASE)


def _validate_thousands_groups(int_part: str, sep: str) -> str:
    groups = int_part.split(sep)
    if not groups[0].isdigit() or not (1 <= len(groups[0]) <= 3):
        raise ValueError(f"Invalid thousands grouping: {int_part!r}")
    for g in groups[1:]:
        if not (g.isdigit() and len(g) == 3):
            raise ValueError(f"Invalid thousands grouping: {int_part!r}")
    return "".join(groups)


def parse_amount(value) -> Decimal | None:
    """T1. A money string (or int/Decimal) -> Decimal with exactly 2 decimals, None if empty, ValueError if invalid."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid amount type: {type(value).__name__}")
    if isinstance(value, int):
        return Decimal(value).quantize(Decimal("0.01"))
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite Decimal amount: {value!r}")
        q = value.quantize(Decimal("0.01"))
        if q != value:
            raise ValueError(f"Amount has more than 2 decimal places: {value!r}")
        return Decimal("0.00") if q == 0 else q
    if not isinstance(value, str):
        raise ValueError(f"Invalid amount type: {type(value).__name__}")

    raw = value.strip()
    if raw.casefold() in _EMPTY_AMOUNT_TOKENS:
        return None

    cleaned = _CURRENCY_RE.sub("", raw)
    cleaned = _WHITESPACE_RE.sub("", cleaned)

    neg = False
    if cleaned.startswith("-"):
        neg = True
        cleaned = cleaned[1:]

    if not cleaned or re.search(r"[^0-9.,]", cleaned):
        raise ValueError(f"Invalid amount: {value!r}")

    has_dot = "." in cleaned
    has_comma = "," in cleaned

    if has_dot and has_comma:
        dec_sep = "." if cleaned.rfind(".") > cleaned.rfind(",") else ","
        thou_sep = "," if dec_sep == "." else "."
        if cleaned.count(dec_sep) != 1:
            raise ValueError(f"Multiple decimal separators in amount: {value!r}")
        int_part, frac_part = cleaned.split(dec_sep)
        if not (1 <= len(frac_part) <= 2 and frac_part.isdigit()):
            raise ValueError(f"Invalid decimal part in amount: {value!r}")
        digits_int = _validate_thousands_groups(int_part, thou_sep)
    elif has_dot or has_comma:
        sep = "." if has_dot else ","
        count = cleaned.count(sep)
        if count == 1:
            left, right = cleaned.split(sep)
            if not left.isdigit() or not right.isdigit():
                raise ValueError(f"Invalid amount: {value!r}")
            if 1 <= len(right) <= 2:
                digits_int, frac_part = left, right
            elif len(right) == 3:
                if not (1 <= len(left) <= 3):
                    raise ValueError(f"Invalid thousands grouping in amount: {value!r}")
                digits_int, frac_part = left + right, "00"
            else:
                raise ValueError(f"Invalid fractional/grouping digits in amount: {value!r}")
        else:
            digits_int = _validate_thousands_groups(cleaned, sep)
            frac_part = "00"
    else:
        if not cleaned.isdigit():
            raise ValueError(f"Invalid amount: {value!r}")
        digits_int, frac_part = cleaned, "00"

    result = Decimal(f"{'-' if neg else ''}{digits_int}.{frac_part.ljust(2, '0')}").quantize(
        Decimal("0.01")
    )
    return Decimal("0.00") if result == 0 else result


def _parse_tz_offset(tz_str: str | None) -> dt.tzinfo | None:
    if tz_str is None:
        return None
    if tz_str == "Z":
        return dt.timezone.utc
    sign = 1 if tz_str[0] == "+" else -1
    hours = int(tz_str[1:3])
    minutes = int(tz_str[4:6])
    if hours > 23 or minutes > 59:
        raise ValueError(f"Invalid timezone offset: {tz_str!r}")
    return dt.timezone(sign * dt.timedelta(hours=hours, minutes=minutes))


def parse_datetime(value) -> dt.datetime | None:
    """T2. Any supported timestamp -> NAIVE datetime in Tashkent local time (UTC+5). None if empty."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid datetime type: {type(value).__name__}")
    if isinstance(value, int):
        s = str(value)
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            return None
    else:
        raise ValueError(f"Invalid datetime type: {type(value).__name__}")

    if _EPOCH_RE.fullmatch(s):
        return (
            dt.datetime.fromtimestamp(int(s), tz=dt.timezone.utc)
            .astimezone(TASHKENT_TZ)
            .replace(tzinfo=None)
        )

    m = _DT_ISO_RE.fullmatch(s)
    if m:
        year, month, day, hour, minute, sec, tz_str = m.groups()
        tz = _parse_tz_offset(tz_str)
        parsed = dt.datetime(
            int(year), int(month), int(day), int(hour), int(minute), int(sec or 0), tzinfo=tz
        )
        if tz is not None:
            return parsed.astimezone(TASHKENT_TZ).replace(tzinfo=None)
        return parsed

    m = _DT_EU_RE.fullmatch(s)
    if m:
        day, month, year, hour, minute, sec = m.groups()
        return dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(sec or 0))

    m = _DT_US_RE.fullmatch(s)
    if m:
        month, day, year, hour, minute, sec = m.groups()
        return dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(sec or 0))

    raise ValueError(f"Invalid datetime: {value!r}")


def parse_date(value) -> dt.date | None:
    """T2. YYYY-MM-DD, DD.MM.YYYY or MM/DD/YYYY -> date. None if empty."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Invalid date type: {type(value).__name__}")
    s = value.strip()
    if not s:
        return None

    m = _DATE_ISO_RE.fullmatch(s)
    if m:
        year, month, day = m.groups()
        return dt.date(int(year), int(month), int(day))

    m = _DATE_EU_RE.fullmatch(s)
    if m:
        day, month, year = m.groups()
        return dt.date(int(year), int(month), int(day))

    m = _DATE_US_RE.fullmatch(s)
    if m:
        month, day, year = m.groups()
        return dt.date(int(year), int(month), int(day))

    raise ValueError(f"Invalid date: {value!r}")


def parse_weight(value) -> float | None:
    """T3. '1.5', '1,5', '2.25 kg', '1500g' -> kilograms rounded to 3 decimals. None if empty."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Invalid weight type: {type(value).__name__}")
    if isinstance(value, (int, float, Decimal)):
        val = float(value)
        if not (val == val and abs(val) != float("inf")):
            raise ValueError(f"Invalid weight: {value!r}")
        return round(val, 3)
    if not isinstance(value, str):
        raise ValueError(f"Invalid weight type: {type(value).__name__}")
    if not value.strip():
        return None

    m = _WEIGHT_RE.fullmatch(value)
    if not m:
        raise ValueError(f"Invalid weight: {value!r}")
    num_str, unit = m.groups()
    kg = float(num_str.replace(",", "."))
    if unit and unit.lower() == "g":
        kg /= 1000.0
    return round(kg, 3)


def normalize_phone(value) -> str | None:
    """T3. Any Uzbek phone spelling -> '+998XXXXXXXXX', or None if it isn't a valid Uzbek number."""
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    if len(digits) == 12 and digits.startswith("998"):
        return f"+{digits}"
    if len(digits) == 9:
        return f"+998{digits}"
    if len(digits) == 10 and digits.startswith("8"):
        return f"+998{digits[1:]}"
    return None
