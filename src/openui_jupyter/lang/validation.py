"""Headless validation for native form controls."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from .values import number, parse_float, string


def _is_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlsplit(value)
        return bool(parsed.scheme and parsed.hostname and not re.search(r"\s", parsed.hostname))
    except ValueError:
        return False


def _numeric(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return parse_float(value) if isinstance(value, str) else math.nan


def validate_field(value: Any, rules: Mapping[str, Any] | None = None) -> str | None:
    """Return the first failing rule's message, or None if the value passes."""
    if not isinstance(rules, Mapping):
        return None
    empty = value is None or value == "" or (isinstance(value, (dict, list)) and not value)
    for rule, param in rules.items():
        if param is False or param is None:
            continue
        if rule == "required":
            if empty:
                return "This field is required"
            if isinstance(value, dict) and all(item is False for item in value.values()):
                return "At least one option is required"
        if empty:
            continue
        if rule == "email" and (
            not isinstance(value, str) or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value)
        ):
            return "Please enter a valid email"
        if rule == "url" and not _is_url(value):
            return "Please enter a valid URL"
        if rule == "numeric" and math.isnan(_numeric(value)):
            return "Must be a number"
        if rule in ("min", "max"):
            measured = _numeric(value)
        elif rule in ("minLength", "maxLength") and isinstance(value, str):
            measured = len(value.encode("utf-16-le", errors="surrogatepass")) // 2
        else:
            measured = math.nan
        if not math.isnan(measured):
            if rule.startswith("min") and measured < number(param):
                return f"Must be at least {string(param)}"
            if rule.startswith("max") and measured > number(param):
                return f"Must be no more than {string(param)}"
        if rule == "pattern" and isinstance(param, str) and isinstance(value, str):
            try:
                if re.search(param, value, re.ASCII) is None:
                    return "Invalid format"
            except re.error:
                pass
    return None
