"""Build a validated program from statements and keep stable streaming syntax cached."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from typing import Any

from .model import Action, Component, Discard, Element, OpenUIError, Program
from .schema import (
    ACTIONS,
    BUILTINS,
    LibrarySpec,
    Schema,
    Signature,
    alternatives,
    json_type,
    ref_name,
    scalar_matches,
)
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
    ParseDiagnostic,
    Ref,
    Rejection,
    Scan,
    Statement,
    Unary,
    prepare,
    scan,
)


def path_at(path: str, name: str | int) -> str:
    return f"{path}/" + str(name).replace("~", "~0").replace("/", "~1")


def references(expr: Expr, locals_: frozenset[str] = frozenset()) -> Iterator[str]:
    """Yield free references, respecting the scope of an inline @Each template."""
    if isinstance(expr, Ref):
        # A state token at the stream boundary may still be growing.
        if not expr.provisional and expr.name not in locals_:
            yield expr.name
    elif isinstance(expr, Assign):
        yield expr.name
        yield from references(expr.value, locals_ | {"$value"})
    elif isinstance(expr, Call):
        for index, arg in enumerate(expr.args):
            scope = locals_
            if expr.function and expr.name == "Each" and index == 2:
                name = expr.args[1]
                if isinstance(name, Literal) and isinstance(name.value, str):
                    scope = locals_ | {name.value}
            if (
                expr.function
                and expr.name == "Run"
                and index == 0
                and isinstance(arg, Ref)
                and not arg.provisional
                and arg.name.startswith("$")
            ):
                # @Run names a tool statement even if its id starts with $.
                yield arg.name
            else:
                yield from references(arg, scope)
    else:
        children: Iterable[Expr] = ()
        if isinstance(expr, Array):
            children = expr.items
        elif isinstance(expr, (Object, Component)):
            children = (
                value for _, value in (expr.items if isinstance(expr, Object) else expr.props)
            )
        elif isinstance(expr, Unary):
            children = (expr.value,)
        elif isinstance(expr, Binary):
            children = (expr.left, expr.right)
        elif isinstance(expr, Conditional):
            children = (expr.condition, expr.yes, expr.no)
        elif isinstance(expr, Access):
            children = (expr.value, expr.key)
        for child in children:
            yield from references(child, locals_)


def _reachable(
    statements: Mapping[str, Statement], roots: Iterable[str]
) -> tuple[set[str], tuple[str, ...]]:
    reached: set[str] = set()
    unresolved: dict[str, None] = {}
    active: set[str] = set()
    # A finish marker makes the current DFS path explicit without recursing through aliases.
    todo = [(name, False) for name in reversed(list(roots))]
    while todo:
        name, finish = todo.pop()
        if finish:
            active.remove(name)
        elif name in active or name not in statements:
            if not name.startswith("$"):
                unresolved[name] = None
        elif name not in reached:
            active.add(name)
            reached.add(name)
            todo.append((name, True))
            # References to tool results are resolved by the data lifecycle, not as value cycles.
            children = [
                ref
                for ref in references(statements[name].value)
                if not ref.startswith("$")
                and not (ref in statements and statements[ref].kind in (Kind.QUERY, Kind.MUTATION))
            ]
            todo.extend((ref, False) for ref in reversed(children))
    return reached, tuple(unresolved)


def _query_reads(
    tool: Call, statements: Mapping[str, Statement]
) -> tuple[frozenset[str], frozenset[str]]:
    pending = [name for arg in tool.args[:2] for name in references(arg)]
    seen: set[str] = set()
    query: set[str] = set()
    state: set[str] = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        statement = statements.get(name)
        if name.startswith("$"):
            state.add(name)
        elif statement and statement.kind == Kind.QUERY:
            query.add(name)
        elif statement and statement.kind == Kind.VALUE:
            pending.extend(references(statement.value))
    return frozenset(query), frozenset(state)


def _cycle_groups(
    dependencies: Mapping[str, frozenset[str]],
) -> Iterator[tuple[str, ...]]:
    # Use forward/reverse reachability to report one error per strongly connected group.
    remaining = set(dependencies)
    reverse: dict[str, set[str]] = {name: set() for name in dependencies}
    for name, targets in dependencies.items():
        for target in targets:
            reverse[target].add(name)

    def visit(start: str, graph: Mapping[str, Iterable[str]]) -> set[str]:
        reached: set[str] = set()
        pending = list(graph[start])
        while pending:
            name = pending.pop()
            if name not in reached:
                reached.add(name)
                pending.extend(graph[name])
        return reached

    for name in dependencies:
        if name not in remaining:
            continue
        forward = visit(name, dependencies)
        if name in forward:
            group = forward & visit(name, reverse)
            remaining.difference_update(group)
            yield tuple(key for key in dependencies if key in group)


def _as_data(expr: Expr, library: LibrarySpec) -> Any:
    if isinstance(expr, Literal):
        return expr.value
    if isinstance(expr, Array):
        return []
    if isinstance(expr, Object):
        return {}
    if isinstance(expr, Component):
        return Element(expr.name, {}, "", expr.component_id)
    if isinstance(expr, Call) and (
        expr.name == "Action"
        or (expr.function and (expr.name in library.actions or expr.name in ACTIONS))
    ):
        return Action(())
    return _UNKNOWN


_UNKNOWN = object()


def _default_ast(value: Any) -> Expr:
    if isinstance(value, list):
        return Array(tuple(map(_default_ast, value)))
    if isinstance(value, dict):
        return Object(tuple((key, _default_ast(item)) for key, item in value.items()))
    return Literal(value)


def _contains_action(value: Any) -> bool:
    return isinstance(value, Action) or (
        isinstance(value, list) and all(isinstance(item, Action) for item in value)
    )


def expected_type(schema: Schema) -> str:
    if name := ref_name(schema):
        return name
    if options := alternatives(schema):
        return " or ".join(map(expected_type, options))
    if "enum" in schema:
        return "one of " + repr(schema["enum"])
    if "const" in schema:
        return repr(schema["const"])
    kind = schema.get("type") or "value matching the schema"
    return " or ".join(kind) if isinstance(kind, list) else kind


def actual_type(value: Any) -> str:
    if isinstance(value, Element):
        return value.type
    if isinstance(value, Action):
        return "Action"
    return json_type(value) or type(value).__name__


def value_matches(value: Any, schema: Schema, library: LibrarySpec, *, final: bool) -> bool:
    """Check a runtime value, including nested data and the language's special slots."""
    schema = library.data_schema(schema)
    slot = library.slot(schema)
    if slot == "component":
        return isinstance(value, Element)
    if slot == "action":
        if _contains_action(value):
            return True
        if isinstance(value, dict) and isinstance(value.get("type"), str):
            # LibrarySpec represents legacy action objects with ordinary JSON schemas.
            if (name := schema.get("$ref")) and name.startswith("#/$defs/"):
                schema = library.definitions.get(name.removeprefix("#/$defs/"), {})
        else:
            return False
    if (options := alternatives(schema)) and not any(
        value_matches(value, option, library, final=final) for option in options
    ):
        return False
    if not all(
        value_matches(value, option, library, final=final) for option in schema.get("allOf", ())
    ):
        return False
    if not scalar_matches(value, schema, final=final):
        return False
    if isinstance(value, list) and isinstance(items := schema.get("items"), dict):
        return all(
            (item is None and library.slot(items) == "component")
            or value_matches(item, items, library, final=final)
            for item in value
        )
    if isinstance(value, dict):
        props = schema.get("properties", {})
        if any(name not in value for name in schema.get("required", ())):
            return False
        for name, item in value.items():
            rule = props.get(name, schema.get("additionalProperties", {}))
            if rule is False or (
                isinstance(rule, dict) and not value_matches(item, rule, library, final=final)
            ):
                return False
    return True


class _Compiler:
    def __init__(self, library: LibrarySpec, final: bool, errors: list[OpenUIError]):
        self.library = library
        self.final = final
        self.errors = errors
        self.statement = ""
        self.component_index = 0

    def report(
        self, code: str, name: str, path: str = "", signature: Signature | None = None,
        *, expected: str | None = None, actual: str | None = None,
    ) -> None:
        available = (
            self.library.components
            if code == "unknown-component"
            else sorted(
                BUILTINS | ACTIONS | self.library.functions.keys() | self.library.actions.keys()
            )
        )
        hint = signature.hint(name) if signature else ", ".join(available)
        detail = f" for {path}" if path else ""
        message = f"{name}: {code.replace('-', ' ')}{detail}"
        if expected is not None:
            message = f"{name}: {path} expects {expected}, got {actual}"
        self.errors.append(
            OpenUIError(
                "parser",
                code,
                message,
                self.statement,
                name,
                path or None,
                hint or None,
                expected=expected,
                actual=actual,
            )
        )

    def compile(self, statement: Statement) -> Statement:
        self.statement = statement.name
        self.component_index = 0
        expr = statement.value
        if statement.kind in (Kind.QUERY, Kind.MUTATION) and isinstance(expr, Call):
            value = replace(expr, args=tuple(self.expr(arg) for arg in expr.args))
        else:
            value = self.expr(expr, top=True)
        return replace(statement, value=value)

    def checked(
        self,
        expr: Expr,
        schema: Schema,
        name: str,
        path: str,
        signature: Signature,
        *,
        keep_null: bool = False,
    ) -> tuple[Expr, bool]:
        if isinstance(expr, Discard):
            return expr, False
        schema = self.library.data_schema(schema)
        if keep_null and isinstance(expr, Literal) and expr.value is None:
            return expr, False

        def mismatch() -> tuple[Expr, bool]:
            self.report(
                "type-mismatch", name, path, signature,
                expected=expected_type(schema), actual=actual_type(value),
            )
            return Discard(expr), True

        slot = self.library.slot(schema)
        value = _as_data(expr, self.library)
        if value is _UNKNOWN:
            return expr, False
        if slot == "action" and isinstance(expr, (Array, Object)):
            # An action list is plain data. Legacy action objects are checked after evaluation.
            return expr, False
        if slot and not value_matches(value, schema, self.library, final=self.final):
            return mismatch()
        if isinstance(expr, (Array, Object)):
            if not scalar_matches(value, {"type": schema.get("type")}, final=self.final):
                return mismatch()
            if alternatives(schema):
                return expr, False
        if isinstance(expr, Array):
            items = schema.get("items")
            if isinstance(items, dict):
                checked = [
                    self.checked(item, items, name, path_at(path, i), signature, keep_null=True)
                    for i, item in enumerate(expr.items)
                ]
                return Array(tuple(item for item, _ in checked)), any(bad for _, bad in checked)
        elif isinstance(expr, Object):
            return self.object(expr, schema, name, path, signature)
        elif not value_matches(value, schema, self.library, final=self.final):
            return mismatch()
        return expr, False

    def object(
        self, expr: Object, schema: Schema, name: str, path: str, signature: Signature
    ) -> tuple[Expr, bool]:
        props = schema.get("properties", {})
        required = dict.fromkeys(schema.get("required", ()))
        values = {}
        invalid = False
        for key, item in dict(expr.items).items():
            rule = props.get(key, schema.get("additionalProperties", {}))
            item_path = path_at(path, key)
            if rule is False:
                self.report("type-mismatch", name, item_path, signature)
                invalid = True
                continue
            if not isinstance(rule, dict):
                values[key] = item
                continue
            checked, bad = self.checked(item, rule, name, item_path, signature)
            invalid |= bad
            if isinstance(checked, Discard):
                if "default" in rule:
                    checked = _default_ast(rule["default"])
                elif key in required:
                    return Discard(expr), True
                else:
                    continue
            values[key] = checked
        for key in required:
            if key in values:
                continue
            self.report("missing-required", name, path_at(path, key), signature)
            invalid = True
            rule = props.get(key, {})
            if "default" not in rule:
                return Discard(expr), True
            values[key] = _default_ast(rule["default"])
        return Object(tuple(values.items())), invalid

    def parameters(
        self, call: Call, signature: Signature, args: tuple[Expr, ...], *, action: bool = False
    ) -> tuple[tuple[tuple[str, Expr], ...], bool]:
        if len(args) > len(signature.params):
            self.report("excess-args", call.name, signature=signature)
        values = []
        failed = False
        for index, parameter in enumerate(signature.params):
            path = path_at("", parameter.name)
            schema = parameter.schema
            arg = args[index] if index < len(args) else None
            if arg is None or isinstance(arg, Literal) and arg.value is None:
                if parameter.required:
                    self.report(
                        "missing-required" if arg is None else "null-required",
                        call.name,
                        path,
                        signature,
                    )
                    failed |= not parameter.has_default or (action and arg is not None)
                if parameter.has_default:
                    values.append((parameter.name, _default_ast(schema["default"])))
                continue
            value, bad = self.checked(arg, schema, call.name, path, signature)
            failed |= action and bad
            if isinstance(value, Discard):
                if parameter.has_default:
                    value = _default_ast(schema["default"])
                elif parameter.required and (bad or self.final):
                    failed = True
                elif not self.final:
                    values.append((parameter.name, value))
                    continue
            values.append((parameter.name, value))
        return tuple(values), failed

    def expr(self, value: Expr, *, position: bool = False, top: bool = False) -> Expr:
        if isinstance(value, Call):
            name = value.name
            if not value.function and name in ("Query", "Mutation"):
                if position:
                    self.report("inline-reserved", name)
                    return Discard(value)
                return Literal(None)
            if value.function or name == "Action":
                args = tuple(self.expr(arg) for arg in value.args)
                if name in BUILTINS or name in ACTIONS or name == "Action":
                    return replace(value, args=args)
                custom_action = name in self.library.actions
                signature = self.library.functions.get(name) or self.library.actions.get(name)
                if signature is None:
                    self.report("unknown-function", name)
                    return Literal(None)
                values, failed = self.parameters(value, signature, args, action=custom_action)
                if failed:
                    # Keep a rejected action distinct from an omitted button action.
                    return Call("Action", ()) if custom_action else Literal(None)
                by_name = dict(values)
                return replace(
                    value,
                    args=tuple(
                        by_name.get(param.name, Literal(None)) for param in signature.params
                    ),
                )
            signature = self.library.components.get(name)
            if signature is None:
                self.report("unknown-component", name)
                return Discard(value)
            component_id = self.statement
            if not top:
                component_id = f"{self.statement}.{self.component_index}"
                self.component_index += 1
            args = tuple(
                self.expr(arg, position=True) for arg in value.args[: len(signature.params)]
            )
            # Count extra arguments without compiling anything that will be dropped.
            args += value.args[len(signature.params) :]
            props, failed = self.parameters(value, signature, args)
            component = Component(name, props, component_id)
            return Discard(component) if failed else component
        if isinstance(value, Array):
            return Array(tuple(self.expr(item, position=True) for item in value.items))
        if isinstance(value, Object):
            return Object(tuple((key, self.expr(item)) for key, item in value.items))
        if isinstance(value, Unary):
            return replace(value, value=self.expr(value.value))
        if isinstance(value, Binary):
            return replace(value, left=self.expr(value.left), right=self.expr(value.right))
        if isinstance(value, Conditional):
            return Conditional(
                *(self.expr(part) for part in (value.condition, value.yes, value.no))
            )
        if isinstance(value, Access):
            return replace(value, value=self.expr(value.value), key=self.expr(value.key))
        if isinstance(value, Assign):
            return replace(value, value=self.expr(value.value))
        return value


def _deduplicate(statements: Iterable[Statement]) -> dict[str, Statement]:
    return {item.name: item for item in statements}


def _non_values(statements: Mapping[str, Statement]) -> list[str]:
    return [name for name, statement in statements.items() if statement.kind != Kind.VALUE]


def _static_non_component(entry: str, statements: Mapping[str, Statement]) -> bool:
    seen: set[str] = set()
    while entry in statements:
        statement = statements[entry]
        if statement.kind != Kind.VALUE:
            return entry == "root"
        value = statement.value
        if not isinstance(value, Ref):
            return isinstance(value, (Literal, Array, Object))
        seen.add(entry)
        entry = value.name
        if entry.startswith("$") or entry in seen:
            return False
    return True


def _program(
    statements: Mapping[str, Statement],
    library: LibrarySpec,
    *,
    final: bool,
    incomplete: bool,
    has_text: bool,
    diagnostics: tuple[ParseDiagnostic, ...],
    compile_cache: dict[str, tuple[Statement, Statement, tuple[OpenUIError, ...]]],
    stable: Mapping[str, Statement],
) -> Program:
    entry = (
        "root"
        if "root" in statements
        else next(
            (
                name
                for name, stmt in statements.items()
                if stmt.kind == Kind.VALUE
                and isinstance(stmt.value, Call)
                and not stmt.value.function
                and stmt.value.name == library.root
            ),
            None,
        )
    )
    reached, unresolved = _reachable(
        statements, ([entry] if entry else []) + _non_values(statements)
    )
    orphans = tuple(name for name in statements if name not in reached) if entry else ()
    state_names: dict[str, None] = {}
    query_deps: dict[str, frozenset[str]] = {}
    state_reads: dict[str, frozenset[str]] = {}
    for name, statement in statements.items():
        if statement.kind == Kind.STATE:
            state_names[name] = None
        state_names.update(
            (ref, None) for ref in references(statement.value) if ref.startswith("$")
        )
        if statement.kind == Kind.QUERY and isinstance(statement.value, Call):
            query_deps[name], state_reads[name] = _query_reads(statement.value, statements)

    errors: list[OpenUIError] = []
    cyclic_queries: set[str] = set()
    for group in _cycle_groups(query_deps):
        cyclic_queries.update(group)
        errors.append(OpenUIError("parser", "query-cycle", ", ".join(group), group[0], "Query"))
    compiler = _Compiler(library, final, [])
    compiled: dict[str, Statement] = {}
    for name, statement in statements.items():
        cached = None if final else compile_cache.get(name)
        if cached is not None and cached[0] is statement:
            _, result, issues = cached
        else:
            result = compiler.compile(statement)
            issues = tuple(compiler.errors)
            compiler.errors.clear()
            if not final and stable.get(name) is statement:
                compile_cache[name] = (statement, result, issues)
        compiled[name] = result
        if name in reached:
            errors.extend(issues)
    if final and not statements and has_text:
        errors.append(OpenUIError("parser", "parse-failed", "No statements in the response"))
    elif final and entry is None:
        errors.append(OpenUIError("parser", "no-root", "No entry statement"))
    elif final and entry is not None and _static_non_component(entry, compiled):
        errors.append(
            OpenUIError("parser", "no-root", "Entry does not evaluate to a component", entry)
        )
    return Program(
        compiled,
        entry,
        tuple(errors),
        unresolved,
        orphans,
        incomplete,
        final,
        tuple(state_names),
        query_deps,
        state_reads,
        frozenset(cyclic_queries),
        diagnostics,
    )


def parse(source: str, library: LibrarySpec) -> Program:
    """Parse a complete model response, using the same grammar as streaming and edits."""
    return StreamingParser(library).push(source, final=True)


class StreamingParser:
    """Push text chunks and call end(). The next push starts a new response."""

    def __init__(self, library: LibrarySpec):
        self.library = library
        self._unprefixed = BUILTINS | ACTIONS | library.functions.keys() | library.actions.keys()
        self._source = ""
        self._prefix = ""
        self._statements: dict[str, Statement] = {}
        self._compile_cache: dict[str, tuple[Statement, Statement, tuple[OpenUIError, ...]]] = {}
        self._rejected: list[Rejection] = []
        self._finished: Program | None = None

    def push(self, chunk: str, *, final: bool = False) -> Program:
        if self._finished is not None:
            self._finished = None
            self._source = self._prefix = ""
            self._statements.clear()
            self._compile_cache.clear()
            self._rejected.clear()
        self._source += chunk
        try:
            source = prepare(self._source, final=final)
            offset = len(self._prefix)
            suffix = source[offset:]
            # A comment or marker can disappear during preparation, exposing a
            # ternary continuation just after what looked like a stable prefix.
            if not source.startswith(self._prefix) or (offset and suffix.lstrip().startswith("?")):
                self._prefix = ""
                self._statements.clear()
                self._compile_cache.clear()
                self._rejected.clear()
                offset, suffix = 0, source
            frame = scan(suffix, self._unprefixed, final=final)
            self._prefix = source[: offset + frame.consumed]
            self._statements.update((stmt.name, stmt) for stmt in frame.completed)
            rejected = self._rejected.copy()
            for entry in frame.rejected:
                absolute = Rejection(entry.start + offset, entry.end + offset, entry.reason)
                rejected.append(absolute)
                if entry.end < frame.consumed:
                    self._rejected.append(absolute)
            current = self._statements.copy()
            if frame.tail and (final or not frame.incomplete or frame.tail.name not in current):
                current[frame.tail.name] = frame.tail
            result = _program(
                current,
                self.library,
                final=final,
                incomplete=frame.incomplete,
                has_text=bool(source.strip()),
                diagnostics=_diagnostics(self._source, rejected),
                compile_cache=self._compile_cache,
                stable=self._statements,
            )
        except RecursionError:
            result = Program(
                {},
                None,
                (OpenUIError("parser", "parse-exception", "Program exceeds the nesting limit"),),
                final=final,
            )
        if final:
            self._compile_cache.clear()
            self._finished = result
        return result

    def end(self) -> Program:
        """Finalize an incomplete tail and return the batch-equivalent program."""
        return self._finished if self._finished is not None else self.push("", final=True)


def _diagnostics(source: str, rejected: list[Rejection]) -> tuple[ParseDiagnostic, ...]:
    if not rejected:
        return ()
    line_starts = [0, *(match.end() for match in re.finditer("\n", source))]
    diagnostics = []
    for entry in rejected:
        line = bisect_right(line_starts, entry.start)
        diagnostics.append(
            ParseDiagnostic(
                line,
                entry.start - line_starts[line - 1] + 1,
                source[entry.start : entry.end].rstrip(),
                entry.reason,
            )
        )
    return tuple(diagnostics)


def merge(current: str, patch: str, library: LibrarySpec | None = None) -> str:
    """Replace and delete named statements, then remove values made unreachable."""
    return _merge(current, patch, library, complete_only=False)[0]


def _merge(
    current: str, patch: str, library: LibrarySpec | None, *, complete_only: bool,
) -> tuple[str, tuple[ParseDiagnostic, ...]]:

    unprefixed = BUILTINS | ACTIONS
    if library is not None:
        unprefixed |= library.functions.keys() | library.actions.keys()

    def statements(result: Scan) -> Iterable[Statement]:
        return [*result.completed, *([result.tail] if result.tail else [])]

    prepared = prepare(patch)
    scanned = scan(prepared, unprefixed)
    if complete_only and scanned.incomplete and scanned.tail:
        start = scanned.consumed
        while prepared[start].isspace():
            start += 1
        scanned.rejected.append(Rejection(start, len(prepared), "Incomplete patch statement"))
        scanned.tail = None
    merged = _deduplicate(statements(scan(prepare(current), unprefixed)))
    for name, statement in _deduplicate(statements(scanned)).items():
        if isinstance(statement.value, Literal) and statement.value.value is None:
            merged.pop(name, None)
        else:
            merged[name] = statement
    kept = set(merged)
    if "root" in merged:
        kept, _ = _reachable(merged, ["root", *_non_values(merged)])
    source = "\n".join(stmt.source for name, stmt in merged.items() if name in kept)
    return source, _diagnostics(patch, scanned.rejected)
