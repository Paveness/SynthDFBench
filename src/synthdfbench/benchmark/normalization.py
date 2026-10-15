"""Deterministic, configured scalar conversions applied on both sides."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from ..adapters.csv_adapter import CSVAdapterOptions, TimestampRule
from ..errors import SynthDFBenchError


def _number(value: str) -> Decimal:
    # Decimal otherwise permits whitespace, NaN, and infinity. No implicit trim.
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", value):
        raise ValueError("expected a finite decimal number")
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError("expected a finite decimal number")
    return result


def _timestamp(value: str, rule: TimestampRule, *, side: str) -> str:
    fmt = rule.truth_format if side == "truth" else rule.result_format
    if fmt == "iso8601":
        if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}", value):
            raise ValueError("expected an ISO timestamp including seconds")
        # datetime silently truncates more than six fractional digits; reject it.
        if re.search(r"[.,]\d{7,}", value):
            raise ValueError("timestamp precision finer than microseconds is unsupported")
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            if rule.naive_timezone is None:
                raise ValueError("naive timestamp requires an explicit naive_timezone")
            if rule.naive_timezone == "UTC":
                zone = timezone.utc
            else:
                sign = 1 if rule.naive_timezone[0] == "+" else -1
                hours, minutes = map(int, rule.naive_timezone[1:].split(":"))
                zone = timezone(sign * timedelta(hours=hours, minutes=minutes))
            parsed = parsed.replace(tzinfo=zone)
    else:
        scale = {"unix_s": Decimal(1_000_000), "unix_ms": Decimal(1000), "chrome_us": Decimal(1)}[fmt]
        numeric = _number(value)
        # Avoid Decimal context rounding in timestamp arithmetic for large inputs.
        if len(numeric.as_tuple().digits) > 24 or abs(numeric.adjusted()) > 18:
            raise ValueError("timestamp is outside supported precision/range")
        micros = numeric * scale
        if micros != micros.to_integral_value():
            raise ValueError("timestamp precision finer than microseconds is unsupported")
        epoch = datetime(1601 if fmt == "chrome_us" else 1970, 1, 1, tzinfo=timezone.utc)
        parsed = epoch + timedelta(microseconds=int(micros))
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")


def canonical_scalar(value: object, field: str, options: CSVAdapterOptions, *, side: str) -> str | None:
    """Null stays distinct internally; text otherwise retains case and whitespace.

    The default CSV null spelling is the empty string. JSON booleans become
    lowercase true/false, while numbers use their JSON/Python scalar spelling.
    Typed number/boolean normalization only occurs for explicitly named fields.
    """
    try:
        if isinstance(value, (dict, list)):
            raise ValueError("only scalar fields are supported")
        if value is None:
            return None
        text = str(value).lower() if isinstance(value, bool) else str(value)
        if field in options.strip_fields:
            text = text.strip()
        if text in options.null_values:
            return None
        if field in options.timestamp_fields:
            return _timestamp(text, options.timestamp_fields[field], side=side)
        kind = options.field_types.get(field)
        if kind == "boolean":
            # Explicitly documented spellings, independent of truth contents.
            lowered = text.casefold()
            if lowered not in {"true", "false", "1", "0"}:
                raise ValueError("expected boolean true/false/1/0")
            return "true" if lowered in {"true", "1"} else "false"
        if kind in {"integer", "number"}:
            numeric = _number(text)
            if kind == "integer" and numeric != numeric.to_integral_value():
                raise ValueError("expected an integer")
            # Normalized tuple spelling avoids exponents that allocate huge strings.
            sign, digits, exponent = numeric.as_tuple()
            values = list(digits)
            while values and values[-1] == 0:
                values.pop()
                exponent += 1
            return "0" if not values else f"{'-' if sign else ''}{''.join(map(str, values))}e{exponent}"
        return text
    except (ValueError, OverflowError, InvalidOperation) as exc:
        raise SynthDFBenchError(f"invalid {side} value for field {field!r}: {exc}") from exc
