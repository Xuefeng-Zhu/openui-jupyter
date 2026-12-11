"""Evaluate the program tree against a state and tool-result snapshot."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any

from .model import (
    Action,
    ActionStep,
    Binding,
    Component,
    Deferred,
    Discard,
    Element,
    OpenUIError,
    Pending,
)
from .parser import actual_type, expected_type, path_at, value_matches
from .schema import ACTIONS, BUILTINS, LibrarySpec, Parameter, Schema, Signature, alternatives
from .syntax import (
    Access,
    Array,
    Assign,
    Binary,
    Call,
    Conditional,
    Expr,
    Kind,
    Literal,
    Object,
    Ref,
    Statement,
    Unary,
)
from .values import MISSING, access, binary, builtin, number, string, truthy

Function = Callable[[dict[str, Any]], Any]
ToolResult = Callable[[str], Any]


@dataclass(frozen=True)
class Context:
    statement_id: str
    locals: Mapping[str, Any] = field(default_factory=dict)
    stack: tuple[str, ...] = ()
    component: str | None = None
    path: str = ""

    def child(self, name: str | int) -> Context:
        return replace(self, path=path_at(self.path, name))


class Evaluator:
    def __init__(
        self,
        library: LibrarySpec,
        statements: Mapping[str, Statement],
        state: Mapping[str, Any],
        tool_result: ToolResult,
        *,
        functions: Mapping[str, Function] | None = None,
        final: bool = True,
        defaults: bool = False,
        keep_pending: bool = False,
    ):
        self.library = library
        self.statements = statements
        self.state = state
        self.tool_result = tool_result
        self.functions = functions or {}
        self.final = final
        self.defaults = defaults
        self.keep_pending = keep_pending and not final
        self.errors: list[OpenUIError] = []

    def error(
        self, ctx: Context, message: str, *, hint: str | None = None,
        expected: str | None = None, actual: str | None = None,
    ) -> None:
        if self.final:
            self.errors.append(
                OpenUIError(
                    "runtime",
                    "runtime-error",
                    message,
                    ctx.statement_id,
                    ctx.component,
                    ctx.path or None,
                    hint,
                    expected=expected,
                    actual=actual,
                )
            )

    def value(self, expr: Expr, ctx: Context) -> Any:
        try:
            return self._eval(expr, ctx)
        except Exception as error:
            self.error(ctx, f"Could not evaluate expression: {error}")
            return MISSING

    def reference(self, name: str, ctx: Context) -> Any:
        if name in ctx.locals:
            return ctx.locals[name]
        if name.startswith("$"):
            return self.state.get(name)
        if name in ctx.stack or name not in self.statements:
            return MISSING
        statement = self.statements[name]
        if statement.kind in (Kind.QUERY, Kind.MUTATION):
            return self.tool_result(name)
        return self.value(
            statement.value, replace(ctx, statement_id=name, stack=(*ctx.stack, name))
        )

    def deferred(self, value: Deferred) -> Any:
        return self.value(value.expr, Context(value.statement_id, value.locals, value.stack))

    def _eval(self, expr: Expr, ctx: Context) -> Any:
        if isinstance(expr, Literal):
            return expr.value
        if isinstance(expr, Ref):
            return self.reference(expr.name, ctx)
        if isinstance(expr, Discard):
            return MISSING
        if isinstance(expr, Array):
            return [
                value
                for index, item in enumerate(expr.items)
                if (value := self.value(item, ctx.child(index))) is not MISSING
            ]
        if isinstance(expr, Object):
            return {key: _null(self.value(value, ctx.child(key))) for key, value in expr.items}
        if isinstance(expr, Access):
            return access(
                self.value(expr.value, ctx), self.value(expr.key, ctx), member=expr.member
            )
        if isinstance(expr, Conditional):
            return self.value(expr.yes if truthy(self.value(expr.condition, ctx)) else expr.no, ctx)
        if isinstance(expr, Unary):
            value = self.value(expr.value, ctx)
            return not truthy(value) if expr.op == "!" else -number(value)
        if isinstance(expr, Binary):
            left = self.value(expr.left, ctx)
            if expr.op == "&&":
                return self.value(expr.right, ctx) if truthy(left) else left
            if expr.op == "||":
                return left if truthy(left) else self.value(expr.right, ctx)
            return binary(expr.op, left, self.value(expr.right, ctx))
        if isinstance(expr, Assign):
            return self.state.get(expr.name)
        if isinstance(expr, Component):
            return self._component(expr, ctx)
        if isinstance(expr, Call):
            return self._call(expr, ctx)
        return MISSING

    def _check(
        self,
        value: Any,
        schema: Schema,
        ctx: Context,
        *,
        keep_null: bool = False,
    ) -> tuple[Any, bool]:
        if value is MISSING or isinstance(value, Pending) or (value is None and keep_null):
            return value, False
        schema = self.library.data_schema(schema)
        if (
            isinstance(value, list)
            and isinstance(items := schema.get("items"), dict)
            and not alternatives(schema)
            and self.library.slot(schema) is None
        ):
            recovered = [
                self._check(item, items, ctx.child(index), keep_null=keep_null)
                for index, item in enumerate(value)
            ]
            filtered = [item for item, _ in recovered if item is not MISSING]
            array_schema = {**schema, "items": {}}
            if value_matches(filtered, array_schema, self.library, final=self.final):
                return filtered, any(bad for _, bad in recovered)
        elif value_matches(value, schema, self.library, final=self.final):
            return value, False
        expected, actual = expected_type(schema), actual_type(value)
        self.error(
            ctx, f"{ctx.path or 'Return value'} expects {expected}, got {actual}",
            expected=expected, actual=actual,
        )
        return MISSING, True

    def _parameter(
        self,
        value: Any,
        parameter: Parameter,
        ctx: Context,
        *,
        keep_null: bool = False,
    ) -> tuple[Any, bool]:
        if value is None:
            value = MISSING
        value, bad = self._check(value, parameter.schema, ctx, keep_null=keep_null)
        if value is MISSING and parameter.has_default:
            return deepcopy(parameter.schema["default"]), bad
        return value, bad

    def _view_prop(self, prop: Expr, ctx: Context) -> Any:
        if isinstance(prop, Array):
            return [
                value
                for index, item in enumerate(prop.items)
                if (value := self._view_prop(item, ctx.child(index))) is not MISSING
            ]
        value = self.value(prop, ctx)
        if value is MISSING and isinstance(prop, Ref) and prop.name not in self.statements:
            return Pending(prop.name)
        return value

    def _component(self, expr: Component, ctx: Context) -> Any:
        signature = self.library.components[expr.name]
        ctx = replace(ctx, component=expr.name, path="")
        source = dict(expr.props)
        props = {}
        for parameter in signature.params:
            key = parameter.name
            prop_ctx = ctx.child(key)
            prop = source.get(key)
            if key in signature.bindable:
                if isinstance(prop, Assign):
                    locals_ = {name: value for name, value in ctx.locals.items() if name != "$value"}
                    transform = Deferred(prop.value, ctx.statement_id, locals_, ctx.stack)
                    props[key] = Binding(prop.name, transform)
                    continue
                if isinstance(prop, Ref) and prop.name.startswith("$"):
                    props[key] = Binding(prop.name)
                    continue
            value = MISSING
            if prop is not None:
                schema = parameter.schema
                component_slot = self.library.slot(schema) == "component"
                if schema.get("type") == "array":
                    items = schema.get("items", {})
                    component_slot = not items or self.library.slot(items) == "component"
                evaluate = self._view_prop if self.keep_pending and component_slot else self.value
                value = evaluate(prop, prop_ctx)
            value, bad = self._parameter(value, parameter, prop_ctx, keep_null=True)
            if value is MISSING and parameter.required and (bad or self.final):
                if not bad and prop is not None:
                    self.error(prop_ctx, f"Required prop {key!r} evaluated to null")
                return MISSING
            if value is not MISSING:
                props[key] = value
        return Element(expr.name, props, ctx.statement_id, expr.component_id)

    def _call(self, expr: Call, ctx: Context) -> Any:
        name = expr.name
        if name == "Each":
            if len(expr.args) < 3:
                return []
            source, variable, template = expr.args[:3]
            items, var = self.value(source, ctx), self.value(variable, ctx)
            if not isinstance(items, list) or not isinstance(var, str):
                return []
            return [
                value
                for item in items
                if (value := self.value(template, replace(ctx, locals={**ctx.locals, var: item})))
                is not MISSING
            ]
        if name == "Action":
            if self.defaults:
                return None
            steps = self.value(expr.args[0], ctx) if expr.args else []
            if not isinstance(steps, list):
                return Action(())
            return Action(
                tuple(
                    step for action in steps if isinstance(action, Action) for step in action.steps
                )
            )
        if name in ACTIONS:
            return None if self.defaults else self._action(expr, ctx)
        if name in BUILTINS:
            return builtin(name, [_null(self.value(arg, ctx)) for arg in expr.args])
        if self.defaults:
            return None
        if signature := self.library.actions.get(name):
            params = self._call_params(expr, signature, ctx, action=True)
            if params is None:
                return Action(())
            return Action(
                (ActionStep(name, tuple(params.get(p.name) for p in signature.params), params),)
            )
        if signature := self.library.functions.get(name):
            params = self._call_params(expr, signature, ctx)
            if params is None:
                return None
            function = self.functions.get(name)
            if function is None:
                self.error(ctx, f"No implementation registered for @{name}")
                return None
            try:
                result = function(params)
            except Exception as error:
                self.error(ctx, f"@{name} failed: {error}")
                return None
            if inspect.isawaitable(result):
                if inspect.iscoroutine(result):
                    result.close()
                self.error(ctx, f"@{name} must return synchronously")
                return None
            if signature.returns is not None and not value_matches(
                result, signature.returns, self.library, final=self.final
            ):
                self.error(ctx, f"@{name} returned a value outside its declared schema")
                return None
            return result
        return None

    def _call_params(
        self, expr: Call, signature: Signature, ctx: Context, *, action: bool = False
    ) -> dict[str, Any] | None:
        result = {}
        for parameter, arg in zip(signature.params, expr.args):
            value = self.value(arg, ctx)
            value, bad = self._parameter(value, parameter, ctx)
            if bad and (action or not self.final) or value is MISSING and parameter.required:
                return None
            if value is not MISSING:
                result[parameter.name] = value
        return result

    def _action(self, expr: Call, ctx: Context) -> Action:
        name, args = expr.name, expr.args
        if name == "Reset":
            targets = tuple(
                arg.name for arg in args if isinstance(arg, Ref) and arg.name.startswith("$")
            )
            return Action((ActionStep(name, targets),) if targets else ())
        if name in {"Set", "Run"}:
            if not args or not isinstance(args[0], Ref):
                return Action(())
            target = args[0].name
            if name == "Run":
                stmt = self.statements.get(target)
                if not stmt or stmt.kind not in (Kind.QUERY, Kind.MUTATION):
                    return Action(())
                return Action((ActionStep(name, (target,)),))
            if not target.startswith("$") or len(args) < 2:
                return Action(())
            deferred = Deferred(args[1], ctx.statement_id, dict(ctx.locals), ctx.stack)
            return Action((ActionStep(name, (target, deferred)),))
        values = tuple(_null(self.value(arg, ctx)) for arg in args[:2])
        if not values:
            return Action(())
        if name == "OpenUrl":
            return Action((ActionStep(name, (string(values[0]),)),))
        context = values[1:] if len(values) == 2 and values[1] is not None else ()
        return Action((ActionStep(name, (string(values[0]), *context)),))


def _null(value: Any) -> Any:
    return None if value is MISSING else value
