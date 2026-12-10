"""State and evaluated frames shared by interactive and headless hosts."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .evaluation import Context, Evaluator, Function
from .model import Action, Binding, Deferred, Discard, Element, OpenUIError, Program
from .parser import parse
from .schema import LibrarySpec
from .syntax import Call, Kind, Literal, Ref
from .values import MISSING


def _summary(value: Any, deferred: Callable[[Deferred], Any]) -> Any:
    if isinstance(value, Element):
        return {
            "type": value.type,
            "props": {
                name: _summary(prop, deferred)
                for name, prop in value.props.items()
                if prop is not None
            },
        }
    if isinstance(value, Binding):
        return {"$binding": value.name}
    if isinstance(value, Deferred):
        return _summary(deferred(value), deferred)
    if isinstance(value, Action):
        return {
            "actions": [
                {"action": step.name, "args": [_summary(arg, deferred) for arg in step.args]}
                for step in value.steps
            ]
        }
    if isinstance(value, list):
        return [_summary(item, deferred) for item in value]
    if isinstance(value, dict):
        return {key: _summary(item, deferred) for key, item in value.items()}
    if value is MISSING or (isinstance(value, float) and not math.isfinite(value)):
        return None
    return value


@dataclass(frozen=True)
class Frame:
    """An evaluated component tree, state and diagnostics for a single render."""

    program: Program
    root: Element | None
    state: Mapping[str, Any]
    errors: tuple[OpenUIError, ...]
    _evaluate_deferred: Callable[[Deferred], Any] = field(repr=False, compare=False)

    def summary(self) -> dict[str, Any]:
        """Return the JSON-compatible program summary used by OpenUI conformance."""
        return {
            "root": _summary(self.root, self._evaluate_deferred),
            "state": _summary(dict(self.state), self._evaluate_deferred),
            "errors": [error.as_dict() for error in self.errors],
            "unresolved": list(self.program.unresolved),
            "orphans": list(self.program.orphans),
            "incomplete": self.program.incomplete,
        }


class Runtime:
    """Evaluate programs with persistent state, independently of ipywidgets."""

    def __init__(
        self,
        library: LibrarySpec,
        *,
        functions: Mapping[str, Function] | None = None,
        state: Mapping[str, Any] | None = None,
        on_errors: Callable[[tuple[OpenUIError, ...]], None] | None = None,
    ):
        self.library = library
        self.program = Program({}, None)
        self.frame: Frame | None = None
        self._source: str | None = None
        self._functions = dict(functions or {})
        self._state = deepcopy(dict(state or {}))
        self._written = set(self._state)
        self._defaults: dict[str, Any] = {}
        self._query_values: dict[str, Any] = {}
        self._mutations: dict[str, dict[str, Any]] = {}
        self._tool_errors: dict[str, OpenUIError] = {}
        self._listeners: list[Callable[[Frame], None]] = []
        self._on_errors = on_errors
        self._last_errors: tuple[OpenUIError, ...] = ()

    def subscribe(self, listener: Callable[[Frame], None]) -> Callable[[], None]:
        """Subscribe to future evaluated frames and return an unsubscribe function."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    @property
    def state(self) -> dict[str, Any]:
        return deepcopy(self._state)

    def read(self, value: Any) -> Any:
        """Read a component prop, dereferencing a two-way binding when needed."""
        if isinstance(value, Binding):
            return deepcopy(self._state.get(value.name))
        return value

    def load(self, program: Program | str) -> Frame:
        """Load or update the program and evaluate it against the existing state."""
        if isinstance(program, str):
            self._source = program
            program = parse(program, self.library)
        else:
            self._source = None
        if self.program.final and not program.final:
            self._publish_errors(())
        self.program = program
        defaults: dict[str, Any] = {}
        evaluator = Evaluator(
            self.library,
            program.statements,
            defaults,
            lambda _name: None,
            final=False,
            defaults=True,
        )
        for name, statement in program.statements.items():
            if statement.kind == Kind.STATE:
                value = evaluator.value(statement.value, Context(name, stack=(name,)))
                defaults[name] = None if value is MISSING else value
        for name in program.state_names:
            defaults.setdefault(name, None)
        self._defaults = defaults
        for name, value in defaults.items():
            if name not in self._written:
                self._state[name] = deepcopy(value)
        return self._render()

    def set_state(self, name: str, value: Any) -> Frame:
        """Write a state key and immediately update the evaluated tree."""
        if not name.startswith("$"):
            raise ValueError("OpenUI state keys start with $")
        return self._write({name: value})

    def reset_state(self, *names: str) -> Frame:
        """Restore the declarations' defaults for the given keys."""
        self._written.difference_update(names)
        self._state.update((name, deepcopy(self._defaults.get(name))) for name in names)
        return self._render()

    def _write(self, values: Mapping[str, Any]) -> Frame:
        self._written.update(values)
        self._state.update(deepcopy(dict(values)))
        return self._render()

    def _evaluator(self) -> Evaluator:
        query_values = deepcopy(self._query_values)
        mutations = deepcopy(self._mutations)
        program = self.program
        resolving: set[str] = set()

        def result(name: str) -> Any:
            if name in query_values:
                return query_values[name]
            stmt = program.statements[name]
            if stmt.kind == Kind.MUTATION:
                return mutations.get(name, {"status": "idle", "data": None, "error": None})
            if name in resolving or not isinstance(stmt.value, Call) or len(stmt.value.args) < 3:
                return None
            resolving.add(name)
            try:
                value = evaluator.value(stmt.value.args[2], Context(name, stack=(name,)))
                return None if value is MISSING else value
            finally:
                resolving.remove(name)

        evaluator = Evaluator(
            self.library,
            program.statements,
            self.state,
            result,
            functions=self._functions,
            final=program.final,
        )
        return evaluator

    def _publish_errors(self, errors: tuple[OpenUIError, ...]) -> None:
        if errors != self._last_errors:
            self._last_errors = errors
            if self._on_errors:
                self._on_errors(errors)

    def _render(self) -> Frame:
        program = self.program
        evaluator = self._evaluator()
        errors = list(program.errors)
        root = None
        if program.entry is not None:
            entry = program.statements[program.entry]
            if entry.kind == Kind.VALUE:
                value = evaluator.reference(program.entry, Context(program.entry))
                if isinstance(value, Element):
                    root = value
            if program.final and (root is None or program.entry != "root"):
                if program.entry != "root" and root is not None:
                    errors.append(
                        OpenUIError(
                            "parser",
                            "no-root",
                            f"Using {program.entry!r} as the entry",
                            program.entry,
                            severity="warning",
                        )
                    )
                elif not isinstance(entry.value, Discard):
                    source = "parser" if isinstance(entry.value, (Literal, Ref)) else "runtime"
                    errors.append(
                        OpenUIError(
                            source,
                            "no-root",
                            "Entry does not evaluate to a component",
                            program.entry,
                        )
                    )
        errors.extend(evaluator.errors)
        errors.extend(self._tool_errors.values())
        snapshot = tuple(dict.fromkeys(errors))
        self.frame = Frame(program, root, evaluator.state, snapshot, evaluator.deferred)
        self._publish_errors(snapshot if program.final else ())
        for listener in tuple(self._listeners):
            listener(self.frame)
        return self.frame
