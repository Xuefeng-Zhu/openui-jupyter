"""State and evaluated frames shared by interactive and headless hosts."""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from typing import Any, TypeVar

from .evaluation import Context, Evaluator, Function
from .model import Action, Binding, Deferred, Discard, Element, OpenUIError, Pending, Program
from .parser import _merge, parse
from .schema import LibrarySpec
from .syntax import Call, Kind, Literal, ParseDiagnostic, Ref
from .tools import CallableTools, Tool, ToolManager, ToolProvider
from .validation import validate_field
from .values import MISSING

_View = TypeVar("_View")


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
    if (
        value is MISSING
        or isinstance(value, Pending)
        or (isinstance(value, float) and not math.isfinite(value))
    ):
        return None
    return value


@dataclass(frozen=True)
class Frame:
    """An evaluated component tree, state and diagnostics for a single render."""

    program: Program
    root: Element | None
    state: Mapping[str, Any]
    errors: tuple[OpenUIError, ...]
    _evaluate_deferred: Callable[[Deferred], Any] = dataclass_field(repr=False, compare=False)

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


@dataclass(frozen=True)
class Field:
    """A native input participating in a form or page scope."""

    name: str
    component_type: str
    value: Any = None
    rules: Mapping[str, Any] | None = None


class Runtime:
    """Evaluate programs with persistent state, independently of ipywidgets."""

    def __init__(
        self,
        library: LibrarySpec,
        *,
        functions: Mapping[str, Function] | None = None,
        state: Mapping[str, Any] | None = None,
        tools: Mapping[str, Tool] | ToolProvider | None = None,
        on_event: Callable[[dict[str, Any]], Any] | None = None,
        form_state: Mapping[str | None, Mapping[str, Any]] | None = None,
        on_errors: Callable[[tuple[OpenUIError, ...]], None] | None = None,
        keep_pending: bool = False,
    ):
        self.library = library
        self.program = Program({}, None)
        self.frame: Frame | None = None
        self._source: str | None = None
        self._functions = dict(functions or {})
        self._keep_pending = keep_pending
        self._state = deepcopy(dict(state or {}))
        self._written = set(self._state)
        self._stream_defaults: set[str] = set()
        self._defaults: dict[str, Any] = {}
        provider = CallableTools(tools) if tools is None or isinstance(tools, Mapping) else tools
        self._tools = ToolManager(provider, lambda: self._evaluator(live_queries=True), self._render)
        self._on_event = on_event
        self._event_tasks: set[asyncio.Future[Any]] = set()
        self._event_errors: tuple[OpenUIError, ...] = ()
        self._render_errors: tuple[OpenUIError, ...] = ()
        self._last_view: Any = None
        self._forms = deepcopy(dict(form_state or {}))
        self.field_errors: dict[str | None, dict[str, str]] = {}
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

    @property
    def diagnostics(self) -> tuple[ParseDiagnostic, ...]:
        """Return source diagnostics for statements rejected by the parser."""
        return self.program.diagnostics

    @property
    def source(self) -> str:
        """Return the current program source, reconstructing it for parsed input."""
        if self._source is not None:
            return self._source
        return "\n".join(statement.source for statement in self.program.statements.values())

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
            self._render_errors = ()
            self._publish_errors(())
        self.program = program
        self._tools.load(program)
        self._event_errors = ()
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
        if program.final:
            for name in self._stream_defaults - defaults.keys() - self._written:
                self._state.pop(name, None)
            self._stream_defaults.clear()
        else:
            self._stream_defaults.update(defaults.keys() - self._state.keys())
        self._defaults = defaults
        for name, value in defaults.items():
            if name not in self._written:
                self._state[name] = deepcopy(value)
        return self._update()

    def apply_patch(self, patch: str) -> Frame:
        """Merge a complete model patch into the program, preserving user-entered state."""
        source, diagnostics = _merge(self.source, patch, self.library, complete_only=True)
        if diagnostics:
            program = parse(source, self.library)
            return self.load(replace(program, diagnostics=diagnostics))
        return self.load(source)

    def start(self) -> Frame:
        """Enable tool execution on the running asyncio loop."""
        self._tools.start()
        return self._render()

    async def wait_idle(self, *, include_events: bool = False) -> None:
        """Wait for queries and, optionally, asynchronous host event handlers."""
        if include_events:
            current = asyncio.current_task()
            pending = self._event_tasks - {current}
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        await self._tools.wait_idle()

    async def aclose(self) -> None:
        """Stop tool tasks and timers and cancel pending asynchronous event handlers."""
        await self._tools.close()
        tasks = self._event_tasks - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def query_status(self, name: str) -> dict[str, Any]:
        """Return host-only loading, refetching, and error metadata for a query."""
        return self._tools.query_status(name)

    def retry_query(self, name: str) -> None:
        """Retry a failed query after start(), keeping its last result and error meanwhile."""
        self._tools.retry_query(name)

    def render_view(
        self,
        renderer: Callable[[Frame], _View],
        *,
        component_errors: Sequence[OpenUIError] = (),
    ) -> _View | None:
        """Render a host view and publish the component errors collected during the draw."""
        frame = self.frame
        if frame is None:
            return None
        previous_errors = self._render_errors
        try:
            self._last_view = renderer(frame)
        except Exception as error:
            self._render_errors = (OpenUIError("runtime", "render-error", str(error)),)
        else:
            self._render_errors = tuple(component_errors)
        if self.frame is frame and previous_errors != self._render_errors:
            errors = tuple(error for error in frame.errors if error not in previous_errors)
            errors += self._render_errors
            self.frame = replace(frame, errors=errors)
            if frame.program.final:
                self._publish_errors(errors)
        return self._last_view

    def set_state(self, name: str, value: Any) -> Frame:
        """Write a state key and immediately update the evaluated tree."""
        if not name.startswith("$"):
            raise ValueError("OpenUI state keys start with $")
        return self._write({name: value})

    def write_binding(self, binding: Binding, value: Any) -> Frame:
        """Write a field value, evaluating the binding's transform if present."""
        return self._assign_state(binding.name, binding.write_value(value))

    def _assign_state(self, name: str, value: Any) -> Frame:
        if isinstance(value, Deferred):
            evaluator = self._evaluator()
            value = evaluator.deferred(value)
            self._event_errors = tuple(evaluator.errors)
        return self.set_state(name, None if value is MISSING else value)

    def reset_state(self, *names: str) -> Frame:
        """Restore the declarations' defaults for the given keys."""
        self._written.difference_update(names)
        self._state.update((name, deepcopy(self._defaults.get(name))) for name in names)
        return self._update()

    def _write(self, values: Mapping[str, Any]) -> Frame:
        self._written.update(values)
        self._state.update(deepcopy(dict(values)))
        return self._update()

    def _update(self) -> Frame:
        self._tools.refresh()
        return self._render()

    def _evaluator(self, *, live_queries: bool = False) -> Evaluator:
        query_values, mutations = self._tools.snapshot()
        program = self.program
        resolving: set[str] = set()

        def result(name: str) -> Any:
            stmt = program.statements[name]
            if stmt.kind == Kind.MUTATION:
                return mutations.get(name, {"status": "idle", "data": None, "error": None})
            value = self._tools.query_result(name) if live_queries else query_values.get(name, MISSING)
            if value is not MISSING:
                return deepcopy(value) if live_queries else value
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
            keep_pending=self._keep_pending,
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
        if program.final:
            for diagnostic in program.diagnostics:
                lines = diagnostic.statement.split("\n")
                end_column = (diagnostic.column if len(lines) == 1 else 1) + len(lines[-1])
                errors.append(OpenUIError(
                    "parser", "rejected-statement", diagnostic.reason,
                    source_range=(
                        diagnostic.line, diagnostic.column,
                        diagnostic.line + len(lines) - 1, end_column,
                    ),
                ))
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
                elif not isinstance(entry.value, Discard) and not any(
                    error.code == "no-root" for error in program.errors
                ):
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
        errors.extend(self._tools.errors())
        errors.extend(self._event_errors)
        errors.extend(self._render_errors)
        snapshot = tuple(errors)
        self.frame = Frame(program, root, evaluator.state, snapshot, evaluator.deferred)
        for listener in tuple(self._listeners):
            listener(self.frame)
        self._publish_errors(self.frame.errors if self.frame.program.final else ())
        return self.frame

    def write_field(self, field: Field, value: Any, *, form: str | None = None) -> Frame:
        """Store a native field edit and update its binding, if it has one."""
        self.validate_form([field], form=form, partial=True, override={field.name: value})
        if isinstance(field.value, Binding):
            return self.write_binding(field.value, value)
        fields = self._forms.setdefault(form, {})
        fields[field.name] = {"value": deepcopy(value), "componentType": field.component_type}
        return self._render()

    def read_field(self, field: Field, *, form: str | None = None) -> Any:
        """Return the current value of a native field, including unbound edits."""
        if isinstance(field.value, Binding):
            return self.read(field.value)
        return deepcopy(self._forms.get(form, {}).get(field.name, {}).get("value", field.value))

    def form_values(self) -> dict[str | None, dict[str, Any]]:
        """Snapshot persisted unbound field values, grouped by form name."""
        return {
            form: {name: deepcopy(field["value"]) for name, field in fields.items()}
            for form, fields in self._forms.items()
        }

    def validate_form(
        self,
        fields: Sequence[Field],
        *,
        form: str | None = None,
        partial: bool = False,
        override: Mapping[str, Any] | None = None,
    ) -> bool:
        """Check current field values, retaining messages for native controls."""
        errors = self.field_errors.setdefault(form, {})
        if not partial:
            errors.clear()
        for field in fields:
            if override is not None and field.name in override:
                value = override[field.name]
            else:
                value = self.read_field(field, form=form)
            error = validate_field(value, field.rules)
            if error:
                errors[field.name] = error
            else:
                errors.pop(field.name, None)
        return not errors

    async def dispatch(
        self,
        action: Any,
        *,
        form: str | None = None,
        fields: Sequence[Field] = (),
        validate: bool = True,
        is_current: Callable[[], bool] | None = None,
    ) -> bool:
        """Execute one action plan using the current state and nearest form."""
        if not self.program.final or not isinstance(action, (Action, dict)):
            return False
        if validate and fields and not self.validate_form(fields, form=form):
            return False
        if self._event_errors:
            self._event_errors = ()
            self._render()
        if is_current is not None and not is_current():
            return False
        if isinstance(action, dict):
            return self._legacy_event(action, form, fields)
        for step in action.steps:
            if is_current is not None and not is_current():
                return False
            args = step.args
            if step.name == "Set":
                self._assign_state(args[0], args[1])
            elif step.name == "Reset":
                self.reset_state(*args)
            elif step.name == "Run":
                if not await self._tools.run(args[0]):
                    return False
            elif step.name == "ToAssistant":
                params = {"context": args[1]} if len(args) > 1 else {}
                self._emit("continue_conversation", args[0], params, form, fields)
            elif step.name == "OpenUrl":
                self._emit("open_url", "", {"url": args[0]}, form, fields)
            else:
                self._emit(step.name, "", dict(step.params), form, fields)
        return True

    def _legacy_event(
        self, action: dict[str, Any], form: str | None, fields: Sequence[Field]
    ) -> bool:
        kind = action.get("type")
        if not isinstance(kind, str):
            return False
        raw_params = action.get("params")
        params = dict(raw_params) if isinstance(raw_params, Mapping) else {}
        if kind == "open_url" and "url" in action:
            params["url"] = action["url"]
        if kind == "continue_conversation" and "context" in action:
            params["context"] = action["context"]
        self._emit(kind, action.get("humanFriendlyMessage", ""), params, form, fields)
        return True

    def _emit(
        self,
        kind: str,
        message: str,
        params: dict[str, Any],
        form: str | None,
        controls: Sequence[Field],
    ) -> None:
        if self._on_event is None:
            return
        fields = deepcopy(self._forms.get(form, {}))
        for control in controls:
            if isinstance(control.value, Binding):
                if form is not None:
                    fields[control.name] = {
                        "value": self.read(control.value),
                        "componentType": control.component_type,
                    }
            elif control.name in fields:
                fields[control.name]["componentType"] = control.component_type
            elif control.value is not None:
                fields[control.name] = {
                    "value": deepcopy(control.value), "componentType": control.component_type,
                }
        event = {"type": kind, "humanFriendlyMessage": message, "params": deepcopy(params)}
        if form is None:
            event["formState"] = {**self.state, **fields}
        else:
            event["formName"] = form
            event["formState"] = {form: fields}
        try:
            result = self._on_event(event)
        except Exception as error:
            self._report_event_error(error)
            return
        if inspect.isawaitable(result):
            task = asyncio.ensure_future(result)
            self._event_tasks.add(task)
            task.add_done_callback(self._finish_event)

    def _finish_event(self, task: asyncio.Future[Any]) -> None:
        self._event_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self._report_event_error(error)

    def _report_event_error(self, error: BaseException) -> None:
        self._event_errors += (OpenUIError("runtime", "runtime-error", str(error)),)
        self._render()
