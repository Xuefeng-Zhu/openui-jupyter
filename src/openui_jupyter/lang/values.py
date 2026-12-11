"""OpenUI's JavaScript-style scalar conversions and built-in functions."""

from __future__ import annotations

import math
import operator
import re
from decimal import Decimal
from functools import cmp_to_key, lru_cache
from typing import Any

from pyuca import Collator

from .schema import json_type

Number = int | float
_JS_NUMBER = re.compile(r"[+-]?(?:Infinity|(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)")
_FLOAT_PREFIX = _JS_NUMBER
_WHITESPACE = "\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
MISSING = object()
QUERY_METADATA = frozenset({"__openui_loading", "__openui_refetching", "__openui_errors"})


def parse_number(value: str) -> float:
    value = value.strip(_WHITESPACE)
    if not value:
        return 0.0
    if _JS_NUMBER.fullmatch(value):
        return float(value)
    if re.fullmatch(r"0(?:[xX][0-9a-fA-F]+|[bB][01]+|[oO][0-7]+)", value):
        try:
            return float(int(value, 0))
        except OverflowError:
            return math.inf
    return math.nan


def parse_float(value: str) -> float:
    prefix = _FLOAT_PREFIX.match(value.lstrip(_WHITESPACE))
    return float(prefix[0]) if prefix else math.nan


def number(value: Any) -> Number:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, str):
        value = parse_number(value)
    if isinstance(value, (int, float)) and not (isinstance(value, float) and math.isnan(value)):
        return value
    return 0


def truthy(value: Any) -> bool:
    if value is MISSING or value is None:
        return False
    if isinstance(value, (bool, int, float, str)):
        return bool(value) and not (isinstance(value, float) and math.isnan(value))
    return True


def _number_text(value: Number) -> str:
    if not value:
        return "0"
    if math.isnan(value):
        return "NaN"
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    digits = repr(float(value))
    if 1e-6 <= abs(value) < 1e21:
        text = format(Decimal(digits), "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    mantissa, exponent = digits.split("e")
    return f"{mantissa.removesuffix('.0')}e{int(exponent):+}"


def string(value: Any) -> str:
    """Convert to the textual value used by expressions and action events."""
    if value is None or value is MISSING:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return _number_text(value)
    if isinstance(value, list):
        return ",".join(map(string, value))
    return "[object Object]"


def equal(left: Any, right: Any) -> bool:
    """ECMAScript loose equality over OpenUI values."""
    if left is MISSING:
        left = None
    if right is MISSING:
        right = None
    left_type, right_type = json_type(left), json_type(right)
    if left_type == right_type:
        return left is right if left_type in ("", "object", "array") else left == right
    if left is None or right is None:
        return False
    if isinstance(left, bool):
        return equal(int(left), right)
    if isinstance(right, bool):
        return equal(left, int(right))
    if left_type == "number" and right_type == "string":
        return left == parse_number(right)
    if right_type == "number" and left_type == "string":
        return parse_number(left) == right
    if left_type in ("object", "array", "") and right_type in ("string", "number"):
        return equal(string(left), right)
    if right_type in ("object", "array", "") and left_type in ("string", "number"):
        return equal(left, string(right))
    return False


_COMPARE = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}
_ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul}


def binary(op: str, left: Any, right: Any) -> Any:
    if op == "+" and (isinstance(left, str) or isinstance(right, str)):
        return string(left) + string(right)
    if op == "==":
        return equal(left, right)
    if op == "!=":
        return not equal(left, right)
    a, b = number(left), number(right)
    if op in _COMPARE:
        return _COMPARE[op](a, b)
    if op in _ARITHMETIC:
        return _ARITHMETIC[op](float(a), float(b))
    if not b:
        return 0
    if op == "/":
        return a / b
    return math.fmod(a, b) if math.isfinite(a) else math.nan


def _property(value: Any, key: str) -> Any:
    if key in QUERY_METADATA:
        return None
    if isinstance(value, dict):
        return value.get(key)
    if isinstance(value, (list, str)):
        units = value.encode("utf-16-le", errors="surrogatepass") if isinstance(value, str) else None
        length = len(units) // 2 if units is not None else len(value)
        if key == "length":
            return length
        if re.fullmatch(r"0|[1-9][0-9]*", key) and len(key) <= len(str(length)):
            index = int(key)
            if index < length:
                if units is not None:
                    return units[2 * index : 2 * index + 2].decode(
                        "utf-16-le", errors="surrogatepass"
                    )
                return value[index]
    return None


def access(value: Any, key: Any, *, member: bool = False) -> Any:
    if key is None or key is MISSING:
        return None
    if isinstance(value, list):
        if member and key != "length":
            return [_property(item, key) for item in value]
        if not member:
            key = number(key)
    return _property(value, string(key))


def _field(value: Any, field: str) -> Any:
    if field:
        for key in field.split("."):
            if isinstance(value, list) and key.isascii() and key.isdigit():
                value = access(value, number(key))
            else:
                value = access(value, key, member=True)
    return value


@lru_cache(maxsize=1)
def _collator() -> Collator:
    return Collator()


def _sort(left: Any, right: Any) -> int:
    def numeric(value: Any) -> Number:
        if isinstance(value, str) and value:
            return parse_number(value)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        return math.nan

    a, b = numeric(left), numeric(right)
    if math.isnan(a) or math.isnan(b):
        a, b = (_collator().sort_key(string(item)) for item in (left, right))
    return (a > b) - (a < b)


def _round(value: Number, decimals: Number) -> Number:
    try:
        factor = 10.0**decimals
        scaled = value * factor
        if not factor or not math.isfinite(scaled):
            return scaled
        lower = math.floor(scaled)
        return (lower + (scaled - lower >= 0.5)) / factor
    except OverflowError:
        return value


def builtin(name: str, args: list[Any]) -> Any:
    first, field, option, target, *_ = [*args, None, None, None, None]
    items = first if isinstance(first, list) else []
    if name == "Count":
        return len(items)
    if name in ("First", "Last"):
        return items[0 if name == "First" else -1] if items else None
    if name in ("Sum", "Avg", "Min", "Max"):
        if not items:
            return 0
        numbers = [number(item) for item in items]
        if name in ("Sum", "Avg"):
            total = 0.0
            for item in numbers:
                total += float(item)
            return total if name == "Sum" else total / len(numbers)
        return min(numbers) if name == "Min" else max(numbers)
    if name == "Sort":
        if not isinstance(first, list):
            return first
        key = string(field)
        return sorted(
            items,
            key=cmp_to_key(lambda left, right: _sort(_field(left, key), _field(right, key))),
            reverse=option == "desc",
        )
    if name == "Filter":
        field_name, op = string(field), "==" if option is None else string(option)
        if op == "contains":
            return [item for item in items if string(target) in string(_field(item, field_name))]
        if op in ("==", "!=", *_COMPARE):
            return [item for item in items if binary(op, _field(item, field_name), target)]
        return []

    def elementwise(value: Any) -> Any:
        if isinstance(value, list):
            return list(map(elementwise, value))
        n = number(value)
        if name == "Abs":
            return abs(n)
        if not math.isfinite(n):
            return n
        if name == "Floor":
            return math.floor(n)
        if name == "Ceil":
            return math.ceil(n)
        return _round(n, number(field))

    return elementwise(first)
