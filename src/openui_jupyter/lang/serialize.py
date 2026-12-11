"""Serialize evaluated OpenUI component trees in positional argument order."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from .model import Action, Binding, Component, Deferred, Discard, Element
from .schema import LibrarySpec
from .syntax import (
    Access,
    Array,
    Assign,
    Binary,
    Call,
    Conditional,
    Expr,
    Literal,
    Object,
    Ref,
    Unary,
)

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def serialize(
    root: Element | None, library: LibrarySpec, *, state: Mapping[str, Any] | None = None
) -> str:
    """Serialize a rendered tree with its entry first and optional state declarations last."""
    if root is None:
        return ""
    statements: dict[str, str] = {}
    used: dict[str, str] = {}

    def arguments(name: str, props: Mapping[str, Any]) -> str:
        parameters = library.components[name].params
        args = [props.get(parameter.name) for parameter in parameters]
        while args and args[-1] is None and not parameters[len(args) - 1].required:
            args.pop()
        return f"{name}({', '.join(value(arg) for arg in args)})"

    def value(item: Any) -> str:
        if isinstance(item, Element):
            call = arguments(item.type, item.props)
            name = item.component_id
            if name != "root" and _NAME.fullmatch(name):
                if name not in used or used[name] == call:
                    statements[name] = used[name] = call
                    return name
            return call
        if isinstance(item, Binding):
            if item.transform is not None:
                return f"{item.name} = {value(item.transform)}"
            return item.name
        if isinstance(item, Deferred):
            return expression(item.expr, item.locals)
        if isinstance(item, Action):
            calls = []
            for step in item.steps:
                args = []
                for index, arg in enumerate(step.args):
                    target = step.name in ("Run", "Reset") or (step.name == "Set" and index == 0)
                    args.append(str(arg) if target else value(arg))
                calls.append(f"@{step.name}({', '.join(args)})")
            return calls[0] if len(calls) == 1 else f"Action([{', '.join(calls)}])"
        if isinstance(item, list):
            return f"[{', '.join(map(value, item))}]"
        if isinstance(item, dict):
            return "{" + ", ".join(f"{key_text(key)}: {value(v)}" for key, v in item.items()) + "}"
        if isinstance(item, float) and not float("-inf") < item < float("inf"):
            return "null"
        return json.dumps(item, ensure_ascii=True, allow_nan=False)

    def expression(expr: Expr, locals_: Mapping[str, Any]) -> str:
        def render(part: Expr) -> str:
            return expression(part, locals_)

        if isinstance(expr, Literal):
            return value(expr.value)
        if isinstance(expr, Ref):
            return value(locals_[expr.name]) if expr.name in locals_ else expr.name
        if isinstance(expr, Array):
            return f"[{', '.join(map(render, expr.items))}]"
        if isinstance(expr, Object):
            return "{" + ", ".join(f"{key_text(key)}: {render(v)}" for key, v in expr.items) + "}"
        if isinstance(expr, Call):
            prefix = "@" if expr.function else ""
            return f"{prefix}{expr.name}({', '.join(map(render, expr.args))})"
        if isinstance(expr, Component):
            slots = dict(expr.props)
            args = [
                render(slots[p.name]) if p.name in slots else "null"
                for p in library.components[expr.name].params
            ]
            return f"{expr.name}({', '.join(args)})"
        if isinstance(expr, Unary):
            return f"{expr.op}({render(expr.value)})"
        if isinstance(expr, Binary):
            return f"({render(expr.left)} {expr.op} {render(expr.right)})"
        if isinstance(expr, Conditional):
            return f"({render(expr.condition)} ? {render(expr.yes)} : {render(expr.no)})"
        if isinstance(expr, Access):
            key = render(expr.key)
            suffix = f".{key}" if expr.member else f"[{key}]"
            return f"({render(expr.value)}){suffix}"
        if isinstance(expr, Assign):
            return f"{expr.name} = {render(expr.value)}"
        if isinstance(expr, Discard):
            return "null"
        raise TypeError(f"Unsupported expression: {expr!r}")

    entry = arguments(root.type, root.props)
    entries = [f"root = {entry}"]
    entries.extend(f"{name} = {call}" for name, call in statements.items())
    entries.extend(f"{name} = {value(item)}" for name, item in (state or {}).items())
    return "\n".join(entries)


def key_text(key: str) -> str:
    return key if _NAME.fullmatch(key) else json.dumps(key, ensure_ascii=True)
