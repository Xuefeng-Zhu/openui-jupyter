"""Native ipywidgets view of a streaming OpenUI runtime."""

from __future__ import annotations

import asyncio
import inspect
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, suppress
from copy import deepcopy
from dataclasses import dataclass, field, fields, is_dataclass
from html import escape
from itertools import zip_longest
from typing import Any, Literal, TypeVar

import ipywidgets as widgets

from ._browser import BrowserBehavior
from ._components import render_component
from ._editable_table import render_editable_table
from ._inputs import INPUTS, FieldLabel, render_input
from ._plots import CHARTS, render_chart
from ._theme import STYLE
from ._widget_text import widget_text
from .lang import (
    Action,
    ActionStep,
    Binding,
    Element,
    Field,
    Kind,
    LibrarySpec,
    OpenUIError,
    ParseDiagnostic,
    Runtime,
    StreamingParser,
)
from .lang.evaluation import Function
from .lang.model import Program
from .lang.runtime import Frame
from .lang.values import string
from .library import ComponentFactory, Library, library_spec
from .tools import NotebookTools, Tools

_Path = tuple[str | int, ...]
_Widget = TypeVar("_Widget", bound=widgets.Widget)
_ErrorHandler = Callable[[tuple[OpenUIError, ...]], None]
_GAPS = ("none", "xs", "s", "l", "xl", "2xl")
_TEXT_COMPONENTS = {"TextContent", "MarkDownRenderer"}
_LAYOUT_COMPONENTS = {"Stack", "Card", "Form", "Buttons"}


def _contains_element(value: Any) -> bool:
    if isinstance(value, (list, tuple)):
        return any(map(_contains_element, value))
    return isinstance(value, Element)


def _cell_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(map(_cell_text, value))
    return escape(string(value))


def _same_render_value(left: Any, right: Any) -> bool:
    if left is right:
        return True
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(
            _same_render_value(value, right[key]) for key, value in left.items()
        )
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(map(_same_render_value, left, right))
    if is_dataclass(left) and not isinstance(left, type):
        return all(
            _same_render_value(getattr(left, attr.name), getattr(right, attr.name))
            for attr in fields(left)
        )
    return left == right


@dataclass
class _Control:
    field: Field
    form: str | None
    read: Callable[[], Any]


@dataclass
class _Click:
    action: Any
    form: str | None
    validate: bool
    before: Callable[[], None] | None = None


@dataclass
class _DrawState:
    controls: dict[widgets.Widget, _Control]
    clicks: dict[widgets.Button, _Click]
    errors: list[OpenUIError]
    retired: set[widgets.Widget] = field(default_factory=set)
    paths: list[_Path] = field(default_factory=list)
    reads: list[tuple[Field, str | None, Any]] = field(default_factory=list)
    uncached: int = 0


@dataclass
class _Painted:
    node: Element
    context: tuple[int, bool, str | None, FieldLabel | None]
    widget: widgets.Widget
    paths: tuple[_Path, ...]
    reads: tuple[tuple[Field, str | None, Any], ...]
    controls: dict[widgets.Widget, _Control]
    clicks: dict[widgets.Button, _Click]


class ComponentContext:
    """Services for one component factory invocation."""

    def __init__(self, view: Renderer, node: Element, path: _Path, form: str | None):
        self._view = view
        self._node = node
        self._path = path
        self._form = form
        self._managed: set[widgets.Widget] = set()

    @property
    def final(self) -> bool:
        """Whether this response has finished streaming."""
        return self._view._interactive

    def widget(self, cls: type[_Widget], *, key: str = "main", **initial: Any) -> _Widget:
        """Get a stable widget model. Initial traits apply only when it is created."""
        widget = self._view._widget((*self._path, "factory", key), cls, **initial)
        self._managed.add(widget)
        return widget

    @property
    def form(self) -> str | None:
        """The name of the surrounding form, or None for the page scope."""
        return self._form

    def children(self, slot: str | _Path) -> tuple[widgets.Widget, ...]:
        """Render a slot such as `content.button` or `('sections', 0, 'body')`."""
        parts = slot
        if isinstance(slot, str):
            parts = (slot,) if slot in self._node.props else tuple(slot.split("."))
        value: Any = self._node.props
        for part in parts:
            if isinstance(value, Mapping):
                value = value.get(part)
            elif isinstance(value, (list, tuple)):
                if isinstance(part, str) and part.isascii() and part.isdecimal():
                    part = int(part) if len(part) <= len(str(len(value))) else -1
                value = value[part] if isinstance(part, int) and 0 <= part < len(value) else None
            else:
                return ()
        children = self._view._children((*self._path, "factory-slot", *parts), value, self._form)
        self._managed.update(children)
        return children

    def read(self, value: Any) -> Any:
        """Return a prop value, dereferencing state bindings."""
        if isinstance(value, Binding):
            return self.read_field(Field(value.name, self._node.type, value))
        return value

    def bind(
        self, widget: widgets.ValueWidget, binding: Binding, *, name: str | None = None,
        rules: Mapping[str, Any] | None = None,
    ) -> None:
        """Write edits on a widget from widget() back to state after streaming."""
        self.register_field(
            widget, Field(name or binding.name.removeprefix("$"), self._node.type, binding, rules)
        )

    def read_field(self, field: Field) -> Any:
        """Read the field value in this factory's form scope."""
        value = self._view.runtime.read_field(field, form=self._form)
        if self._view._drawing is not None:
            self._view._drawing.reads.append((field, self._form, deepcopy(value)))
        return value

    def register_field(self, widget: widgets.ValueWidget, field: Field) -> None:
        """Register a widget's value for edits, form payloads and validation."""
        if self.final:
            self._view._bind(widget, field, self._form, lambda: widget.value)

    def on_click(self, button: widgets.Button, action: Any, *, validate: bool = False) -> None:
        """Wire a button from widget() to an action and disable it while streaming."""
        button.disabled = not self.final
        self._view._clicks[button] = _Click(action, self._form, validate)

    def dispatch(self, action: Any, *, validate: bool = False) -> None:
        """Dispatch an action from a custom widget event after streaming."""
        self._view._queue_action(_Click(action, self._form, validate))


class Renderer(widgets.VBox):
    """Display OpenUI in a notebook and update it with responses or patches.

    The renderer owns one runtime. Its state survives subsequent responses and
    can also be read or changed through the public runtime attribute.
    """

    def __init__(
        self,
        library: Library | LibrarySpec | None = None,
        *,
        tools: Tools | None = None,
        dataframes: bool = False,
        namespace: Mapping[str, Any] | None = None,
        on_action: Callable[[dict[str, Any]], Any] | None = None,
        functions: Mapping[str, Function] | None = None,
        on_error: _ErrorHandler | None = None,
        initial_state: Mapping[str, Any] | None = None,
        on_state_change: Callable[[dict[str, Any]], None] | None = None,
        theme: Literal["auto", "light", "dark"] = "auto",
    ):
        if theme not in {"auto", "light", "dark"}:
            raise ValueError("theme must be 'auto', 'light', or 'dark'")
        super().__init__()
        self.add_class("openui-renderer")
        if theme != "auto":
            self.add_class(f"openui-theme-{theme}")
        self._theme = theme
        self.layout.width = "100%"
        self._factories = library.factories if isinstance(library, Library) else {}
        self._memoized_components = library.memoized_components if isinstance(library, Library) else ()
        if isinstance(library, Library):
            functions = {**library.functions, **(functions or {})}
            library = library.spec
        self._setup_error: OpenUIError | None = None
        if library is None:
            try:
                library = library_spec()
            except Exception as error:
                resource = "data/openui-library.json"
                self._setup_error = OpenUIError(
                    "runtime", "library-error",
                    f"Could not load {resource}. {type(error).__name__}: {error}",
                    path=resource,
                )
                library = LibrarySpec({}, {}, {}, {})
        self._tools = (
            tools
            if isinstance(tools, NotebookTools) and not dataframes
            else NotebookTools(tools, dataframes=dataframes, namespace=namespace)
        )
        self._action_handlers: list[Callable[[dict[str, Any]], Any]] = []
        if on_action is not None:
            self.on_action(on_action)
        self._error_handlers: list[_ErrorHandler] = []
        if on_error is not None:
            self.on_error(on_error)
        self._errors: tuple[OpenUIError, ...] = ()
        self._stream_error: OpenUIError | None = None
        self._stream_status: Literal["idle", "streaming", "complete", "failed"] = "idle"
        self._response_generation = 0
        bindings = dict(initial_state or {})
        page_fields = bindings.pop("fields", {})
        forms = {None: page_fields, **bindings.pop("forms", {})}
        self._on_state_change = on_state_change
        self._last_state: dict[str, Any] | None = None
        self.runtime = Runtime(
            library,
            tools=self._tools,
            on_event=self._notify_action,
            functions=functions,
            state=bindings,
            form_state={
                form: {name: {"value": value} for name, value in fields.items()}
                for form, fields in forms.items() if fields
            },
        )
        self._parser = StreamingParser(library)
        self._widgets: dict[_Path, widgets.Widget] = {}
        self._text_props: dict[_Path, Mapping[str, Any]] = {}
        self._factory_outputs: dict[_Path, widgets.Widget] = {}
        self._painted: dict[_Path, _Painted] = {}
        self._seen: set[_Path] = set()
        self._controls: dict[widgets.Widget, _Control] = {}
        self._clicks: dict[widgets.Button, _Click] = {}
        self._drawing: _DrawState | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._actions: set[asyncio.Task[None]] = set()
        self._dismissals: dict[_Path, tuple[Binding, asyncio.TimerHandle]] = {}
        self._content: tuple[widgets.Widget, ...] = ()
        self._last_drawn: Frame | None = None
        self._status = widgets.VBox()
        self._status_message = widgets.HTML()
        self._status_message.add_class("openui-field-error")
        self._retries: dict[str, widgets.Button] = {}
        self._unsubscribe = self.runtime.subscribe(self._render)
        if self._setup_error is not None:
            self._stream_status = "failed"
            self.runtime.load(Program({}, None, errors=(self._setup_error,)))

    @property
    def library(self) -> LibrarySpec:
        """Return the active schema snapshot used for rendering and prompts."""
        return self.runtime.library

    @property
    def _dark_chart_theme(self) -> bool:
        if self._theme == "auto":
            browser = self._widgets.get(("browser",))
            return isinstance(browser, BrowserBehavior) and browser.dark
        return self._theme == "dark"

    @property
    def diagnostics(self) -> tuple[ParseDiagnostic, ...]:
        """Return parse diagnostics for the current response."""
        return self.runtime.diagnostics

    @property
    def state(self) -> dict[str, Any]:
        """Snapshot bindings, page fields and named forms using plain Python values."""
        forms = self.runtime.form_values()
        for control in self._controls.values():
            forms.setdefault(control.form, {})[control.field.name] = self.runtime.read_field(
                control.field, form=control.form
            )
        fields = forms.pop(None, {})
        return {**self.runtime.state, "fields": fields, "forms": forms}

    @property
    def tool_descriptions(self) -> list[str | dict[str, Any]]:
        """Describe the tools exposed to OpenUI and the model."""
        return self._tools.describe()

    @property
    def source(self) -> str:
        """Return the current OpenUI program, without the model's response framing."""
        return self.runtime.source

    def on_action(self, callback: Callable[[dict[str, Any]], Any], *, remove: bool = False) -> None:
        """Register or remove a sync or async OpenUI action callback."""
        if callback in self._action_handlers:
            if remove:
                self._action_handlers.remove(callback)
        elif not remove:
            self._action_handlers.append(callback)

    def on_error(self, callback: _ErrorHandler, *, remove: bool = False) -> None:
        """Listen for changed error snapshots. An empty tuple signals full recovery."""
        if callback in self._error_handlers:
            if remove:
                self._error_handlers.remove(callback)
        elif not remove:
            self._error_handlers.append(callback)

    @property
    def stream_status(self) -> Literal["idle", "streaming", "complete", "failed"]:
        """Report the lifecycle of the response or patch stream."""
        return self._stream_status

    @property
    def _editing(self) -> bool:
        return self._stream_status == "streaming" and self.runtime.program.final

    @property
    def _interactive(self) -> bool:
        return self._stream_status != "streaming" and self.runtime.program.final

    def _begin_edit(self) -> int:
        self._response_generation += 1
        generation = self._response_generation
        self._stream_error = None
        self._stream_status = "streaming"
        self._render()
        return generation

    def _owns_edit(self, generation: int, program: Program) -> bool:
        return (
            self.comm is not None and self._editing and generation == self._response_generation
            and self.runtime.program is program
        )

    async def _notify_action(self, event: dict[str, Any]) -> None:
        for handler in tuple(self._action_handlers):
            result = handler(event)
            if inspect.isawaitable(result):
                await result

    def push(self, chunk: str) -> None:
        """Append a chunk. After end(), the next chunk starts a fresh response."""
        if self._setup_error is not None:
            return
        if self._stream_status != "streaming" or self._editing:
            self._response_generation += 1
        self._stream_error = None
        self._stream_status = "streaming"
        self._load(self._parser.push(chunk))

    def end(self) -> None:
        """Finalize the current response and enable actions and queries."""
        if self._stream_status in {"complete", "failed"} or self._editing:
            return
        self._stream_status = "complete"
        self._load(self._parser.end())

    def set_response(self, text: str) -> None:
        """Replace the source with a complete response."""
        if self._setup_error is not None:
            return
        self._response_generation += 1
        self._stream_error = None
        self._stream_status = "complete"
        self._parser = StreamingParser(self.runtime.library)
        self._load(self._parser.push(text, final=True))

    def apply_patch(self, patch_source: str) -> None:
        """Merge a complete patch in place, retaining state and unchanged query results."""
        if self._setup_error is not None:
            return
        self._stream_error = None
        self._stream_status = "complete"
        self._parser = StreamingParser(self.runtime.library)
        self.runtime.apply_patch(patch_source)
        self._start_queries()

    def fail_stream(self, error: BaseException) -> None:
        """Show an interrupted response as failed and leave its partial UI visible."""
        if self.comm is None:
            return
        message = str(error) or "request cancelled"
        failure = OpenUIError("stream", "stream-error", f"Response interrupted: {message}")
        if self._stream_error != failure:
            self._stream_error = failure
            self._stream_status = "failed"
            self._parser = StreamingParser(self.runtime.library)
            self._render()

    def _load(self, program: Program) -> None:
        self.runtime.load(program)
        if program.final:
            self._start_queries()

    def _start(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self.runtime.start()

    def _start_queries(self) -> None:
        if not self.runtime.program.query_dependencies:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.wait_idle())
        else:
            self._start()

    async def wait_idle(self) -> None:
        """Wait for widget-triggered actions and active queries."""
        self._start()
        while self._actions:
            await asyncio.gather(*tuple(self._actions))
        await self.runtime.wait_idle(include_events=True)

    async def aclose(self) -> None:
        """Close the widgets and wait for the renderer's background work to stop."""
        self._close_widgets()
        actions = tuple(self._actions)
        for task in actions:
            task.cancel()
        if actions:
            await asyncio.gather(*actions, return_exceptions=True)
        await self.runtime.aclose()

    def close(self) -> None:
        if sys.is_finalizing() or not self._close_widgets():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self.aclose())
        else:
            loop.create_task(self.aclose())

    def _close_widgets(self) -> bool:
        if self.comm is None:
            return False
        unsubscribe = getattr(self, "_unsubscribe", None)
        if unsubscribe is not None:
            self._response_generation += 1
            unsubscribe()
            self._controls.clear()
            self._clicks.clear()
            self._action_handlers.clear()
            self._error_handlers.clear()
            for _, timer in self._dismissals.values():
                timer.cancel()
            self._dismissals.clear()
            self.children = ()
            self._content = ()
            self._last_drawn = None
            for widget in (self._status, self._status_message, *self._retries.values()):
                self._dispose(widget)
            self._retries.clear()
            for widget in self._widgets.values():
                self._dispose(widget)
            self._widgets.clear()
            self._text_props.clear()
            self._factory_outputs.clear()
            self._painted.clear()
        super().close()
        self.layout.close()
        return unsubscribe is not None

    def _render(self, _frame: Frame | None = None) -> None:
        component_errors: list[OpenUIError] = []
        self.runtime.render_view(
            lambda frame: self._draw(frame, component_errors), component_errors=component_errors
        )
        frame = self.runtime.frame
        errors = (
            tuple(
                error
                for error in frame.errors
                if frame.program.final or error.code == "render-error"
            )
            if frame is not None
            else ()
        )
        if self._stream_error is not None:
            errors += (self._stream_error,)
        self._show_status(errors)
        if self._on_state_change is not None:
            state = self.state
            if state != self._last_state:
                self._last_state = deepcopy(state)
                try:
                    self._on_state_change(state)
                except Exception:
                    self.log.exception("OpenUI state callback failed")
        if errors != self._errors:
            self._errors = errors
            for callback in tuple(self._error_handlers):
                try:
                    callback(errors)
                except Exception:
                    self.log.exception("OpenUI error callback failed")

    def _show_status(self, errors: tuple[OpenUIError, ...]) -> None:
        visible = tuple(error for error in errors if error.severity != "warning")
        queries = {
            error.statement_id: self.runtime.query_status(error.statement_id)
            for error in visible
            if error.source == "query" and error.statement_id is not None
        }
        for name, status in queries.items():
            if name not in self._retries:
                button = self._retries[name] = widgets.Button(layout=widgets.Layout(width="auto"))
                button.on_click(lambda _, name=name: self._retry_clicked(name))
            button = self._retries[name]
            button.description = "Retry" if len(queries) == 1 else f"Retry {name}"
            button.tooltip = f"Retry query {name}"
            button.disabled = status["__openui_loading"] or status["__openui_refetching"]
        for name in self._retries.keys() - queries.keys():
            self._dispose(self._retries.pop(name))
        status_widgets: tuple[widgets.Widget, ...] = ()
        if visible:
            messages = "".join(f"<div>{escape(error.message)}</div>" for error in visible)
            self._status_message.value = f'<div role="alert">{messages}</div>'
            self._set_children(self._status, (self._status_message, *self._retries.values()))
            status_widgets = (self._status,)
        else:
            self._set_children(self._status, ())
        self._set_children(self, (*status_widgets, *self._content))

    def _retry_clicked(self, name: str) -> None:
        async def retry() -> None:
            self._start()
            self.runtime.retry_query(name)
            await self.runtime.wait_idle()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(retry())
        else:
            self._track_action(loop.create_task(retry()))

    def _draw(self, frame: Frame, component_errors: list[OpenUIError]) -> None:
        try:
            self._content = self._paint(frame, component_errors)
        except Exception:
            if self._last_drawn is not None:
                # A failed frame can already have changed models shared with the last view.
                with suppress(Exception):
                    self._content = self._paint(self._last_drawn, [])
            raise
        self._last_drawn = frame

    def _paint(self, frame: Frame, component_errors: list[OpenUIError]) -> tuple[widgets.Widget, ...]:
        self._seen.clear()
        draw = _DrawState(self._controls, self._clicks, component_errors)
        self._controls, self._clicks = {}, {}
        self._drawing = draw
        try:
            css = self._widget(("style",), widgets.HTML, value=STYLE)
            css.layout.display = "none"
            browser = self._widget(("browser",), BrowserBehavior)
            browser.layout.display = "none"
            if frame.root is not None:
                children = (self._element(frame.root, ("root", frame.root.type), None),)
            elif not frame.program.final and self._stream_error is None:
                children = (self._placeholder(("pending-root",)),)
            else:
                children = ()
            for path in self._widgets.keys() - self._seen:
                draw.retired.add(self._widgets.pop(path))
                self._text_props.pop(path, None)
                self._cancel_dismissal(path)
            return (css, browser, *children)
        except Exception:
            self._controls, self._clicks = draw.controls, draw.clicks
            raise
        finally:
            self._drawing = None
            if draw.retired or self._factory_outputs:
                live = set(self._widgets.values())
                for widget in draw.retired - live:
                    self._dispose(widget)
                self._factory_outputs = {
                    path: widget for path, widget in self._factory_outputs.items() if widget in live
                }
            for path, entry in tuple(self._painted.items()):
                if not entry.paths or entry.paths[0] not in self._seen:
                    del self._painted[path]

    @staticmethod
    def _dispose(widget: widgets.Widget) -> None:
        widget.close()
        for name in ("layout", "style"):
            model = getattr(widget, name, None)
            if isinstance(model, widgets.Widget):
                model.close()

    def _widget(self, path: _Path, cls: type[_Widget], **initial: Any) -> _Widget:
        self._seen.add(path)
        if self._drawing is not None:
            self._drawing.paths.append(path)
        widget = self._widgets.get(path)
        if not isinstance(widget, cls):
            if widget is not None:
                assert self._drawing is not None
                self._drawing.retired.add(widget)
            widget = self._widgets[path] = cls(**initial)
            if isinstance(widget, widgets.DOMWidget):
                widget.add_class(f"openui-model-{widget.model_id}")
            if isinstance(widget, BrowserBehavior):
                widget.observe(self._browser_theme_changed, names="dark")
            elif isinstance(widget, widgets.Button):
                widget.on_click(self._clicked)
            elif isinstance(widget, widgets.ValueWidget) and not isinstance(widget, widgets.HTML):
                widget.observe(self._changed, names="value")
        return widget

    def _browser_theme_changed(self, _change: dict[str, Any]) -> None:
        if self._theme == "auto" and self.comm is not None:
            self._render()

    @staticmethod
    def _set_children(box: widgets.Box, children: tuple[widgets.Widget, ...]) -> None:
        if box.children != children:
            box.children = children

    def _html(self, path: _Path, markup: str) -> widgets.HTML:
        widget = self._widget(path, widgets.HTML)
        widget.value = widget_text(markup)
        return widget

    def _with_icon(self, path: _Path, button: widgets.DOMWidget, svg: str) -> widgets.Box:
        wrapper = self._widget(path, widgets.HBox)
        wrapper.add_class("openui-icon-control")
        button.add_class("openui-icon-control-button")
        icon = self._html((*path, "icon"), svg)
        icon.add_class("openui-control-icon")
        self._set_children(wrapper, (button, icon))
        return wrapper

    def _placeholder(self, path: _Path) -> widgets.HTML:
        return self._html(
            path, '<span class="openui-pending" role="status" aria-label="Loading">…</span>'
        )

    @staticmethod
    def _child_paths(path: _Path, values: Iterable[Any]) -> Iterator[tuple[Any, _Path]]:
        """Keep component models keyed to their identity even when siblings move."""
        occurrences: Counter[tuple[str, str]] = Counter()
        for index, value in enumerate(values):
            if isinstance(value, Element):
                key = (value.component_id, value.type)
                yield value, (*path, *key, occurrences[key])
                occurrences[key] += 1
            elif value is not None:
                yield value, (*path, index)

    def _cancel_dismissal(self, path: _Path) -> None:
        if dismissal := self._dismissals.pop(path, None):
            dismissal[1].cancel()

    def _dismiss_later(self, path: _Path, binding: Binding) -> None:
        if not self.runtime.program.final:
            self._cancel_dismissal(path)
            return
        previous = self._dismissals.get(path)
        if previous is not None and previous[0] == binding:
            return
        self._cancel_dismissal(path)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def dismiss() -> None:
            self._dismissals.pop(path, None)
            self.runtime.write_binding(binding, False)

        self._dismissals[path] = (binding, loop.call_later(3, dismiss))

    def _children(
        self, path: _Path, values: Any, form: str | None, *, field_label: FieldLabel | None = None,
    ) -> tuple[widgets.Widget, ...]:
        result: list[widgets.Widget] = []
        for value, child_path in self._child_paths(
            path, values if isinstance(values, (list, tuple)) else [values]
        ):
            if isinstance(value, Element):
                result.append(self._element(value, child_path, form, field_label=field_label))
            elif isinstance(value, (list, tuple)):
                result.extend(self._children(child_path, value, form, field_label=field_label))
            else:
                result.append(self._html(child_path, escape(string(value))))
        return tuple(result)

    def _element(
        self, node: Element, path: _Path, form: str | None, *, field_label: FieldLabel | None = None,
    ) -> widgets.Widget:
        draw = self._drawing
        assert draw is not None
        if node.type not in _LAYOUT_COMPONENTS and node.type not in self._memoized_components:
            if node.type not in _TEXT_COMPONENTS:
                draw.uncached += 1
            return self._paint_element(node, path, form, field_label)

        context = (self._response_generation, self._interactive, form, field_label)
        former = self._painted.pop(path, None)
        if (
            former is not None and former.context == context and _same_render_value(former.node, node)
            and all(
                _same_render_value(self.runtime.read_field(field, form=scope), value)
                for field, scope, value in former.reads
            )
        ):
            self._seen.update(former.paths)
            draw.paths.extend(former.paths)
            draw.reads.extend(former.reads)
            self._controls.update(former.controls)
            self._clicks.update(former.clicks)
            self._painted[path] = former
            return former.widget

        first_path, first_read = len(draw.paths), len(draw.reads)
        uncached, errors = draw.uncached, len(draw.errors)
        widget = self._paint_element(node, path, form, field_label)
        if draw.uncached == uncached and len(draw.errors) == errors:
            paths = tuple(dict.fromkeys(draw.paths[first_path:]))
            models = {self._widgets[key] for key in paths}
            self._painted[path] = _Painted(
                deepcopy(node), context, widget, paths, tuple(draw.reads[first_read:]),
                {model: self._controls[model] for model in models if model in self._controls},
                {model: self._clicks[model] for model in models if model in self._clicks},
            )
        return widget

    def _paint_element(
        self, node: Element, path: _Path, form: str | None, field_label: FieldLabel | None,
    ) -> widgets.Widget:
        props = node.props
        if factory := self._factories.get(node.type):
            widget = self._factory_widget(factory, node, path, form)
        elif node.type in _LAYOUT_COMPONENTS:
            widget = self._widget(path, widgets.Box)
            widget.add_class("openui-box")
            for gap in _GAPS:
                self._toggle_class(widget, f"openui-gap-{gap}", props.get("gap") == gap)
            if node.type == "Card":
                self._toggle_class(widget, "openui-card", props.get("variant") != "clear")
                self._toggle_class(widget, "openui-card-sunk", props.get("variant") == "sunk")
            if node.type == "Form":
                form = string(props.get("name"))
            children = self._children((*path, "children"), props.get("children"), form)
            children += self._children((*path, "fields"), props.get("fields"), form)
            children += self._children((*path, "buttons"), props.get("buttons"), form)
            if title := props.get("title"):
                children = (
                    self._html((*path, "title"), f"<strong>{escape(string(title))}</strong>"),
                    *children,
                )
            direction = props.get("direction", "row" if node.type == "Buttons" else "column")
            widget.layout.flex_flow = f"{direction} {'wrap' if props.get('wrap') else 'nowrap'}"
            align = props.get("align")
            justify = props.get("justify")
            widget.layout.align_items = {"start": "flex-start", "end": "flex-end"}.get(align, align)
            widget.layout.justify_content = {
                "start": "flex-start",
                "end": "flex-end",
                "between": "space-between",
                "around": "space-around",
                "evenly": None,
            }.get(justify, justify)
            self._toggle_class(widget, "openui-justify-evenly", justify == "evenly")
            self._set_children(widget, children)
        elif node.type == "Button":
            widget = self._button(path, props, form)
        elif node.type in INPUTS:
            widget = render_input(self, path, node, form, field_label)
        elif node.type == "EditableTable":
            widget = render_editable_table(self, path, props)
        elif node.type == "Table":
            widget = self._table(path, props.get("columns", []), form)
        elif node.type in CHARTS:
            widget = render_chart(self, path, node)
        elif node.type in _TEXT_COMPONENTS:
            # These leaves are fully determined by their evaluated props.
            if self._text_props.get(path) == props:
                widget = self._widget(path, widgets.HTML)
            else:
                widget = render_component(self, path, node, form)
                self._text_props[path] = props
        else:
            widget = render_component(self, path, node, form)
        widget._openui_component_id = node.component_id
        return widget

    def _factory_widget(
        self, factory: ComponentFactory, node: Element, path: _Path, form: str | None
    ) -> widgets.Widget:
        draw = self._drawing
        assert draw is not None
        # Root paths include the component type. Keep the previous type's entire
        # subtree available until a replacement factory succeeds.
        scope = ("root",) if path == ("root", node.type) else path
        depth = len(scope)
        former_widgets = {
            key: widget for key, widget in self._widgets.items() if key[:depth] == scope
        }
        former_outputs = {
            key: widget for key, widget in self._factory_outputs.items() if key[:depth] == scope
        }
        models = set(former_widgets.values())
        for widget in tuple(models):
            for name in ("layout", "style"):
                model = getattr(widget, name, None)
                if isinstance(model, widgets.Widget):
                    models.add(model)

        first_error = len(draw.errors)
        with ExitStack() as hold:
            states = {model: model.trait_values(sync=True) for model in models}
            for model in models:
                hold.enter_context(model.hold_sync())
            try:
                context = ComponentContext(self, node, path, form)
                widget = factory(context, node.props)
                if not isinstance(widget, widgets.Widget):
                    raise TypeError("A component factory must return a widget")
                if widget not in context._managed:
                    key = (*path, "factory-output")
                    previous = self._widgets.get(key)
                    if previous is not None and previous is not widget:
                        draw.retired.add(previous)
                    self._widgets[key] = widget
                    self._seen.add(key)
                    draw.paths.append(key)
                self._factory_outputs[path] = widget
                return widget
            except Exception as error:
                del draw.errors[first_error:]
                draw.errors.append(
                    OpenUIError(
                        "runtime", "render-error",
                        f"Could not render {node.type} {node.component_id!r}. {error}",
                        node.statement_id, node.type, component_id=node.component_id,
                    )
                )

            # Roll back this subtree before any retired models are closed.
            for key in tuple(self._seen):
                if key[:depth] == scope:
                    widget = self._widgets.pop(key)
                    draw.retired.add(widget)
                    self._controls.pop(widget, None)
                    self._clicks.pop(widget, None)
                    self._seen.remove(key)
                    self._text_props.pop(key, None)
                    self._cancel_dismissal(key)
            self._widgets.update(former_widgets)
            self._seen.update(former_widgets)
            for key in tuple(self._factory_outputs):
                if key[:depth] == scope:
                    del self._factory_outputs[key]
            self._factory_outputs.update(former_outputs)
            for key in tuple(self._painted):
                if key[:depth] == scope:
                    del self._painted[key]
            for model, state in states.items():
                with model.hold_trait_notifications():
                    for name, value in state.items():
                        model.set_trait(name, value)
            for widget in former_widgets.values():
                control = draw.controls.get(widget)
                click = draw.clicks.get(widget)
                if self._interactive:
                    if control is not None:
                        self._controls[widget] = control
                    if click is not None:
                        self._clicks[widget] = click
                elif (control is not None or click is not None) and hasattr(widget, "disabled"):
                    widget.disabled = True
        if scope == ("root",) and former_widgets:
            return self._content[-1]
        return former_outputs.get(path) or self._html((*path, "factory-error"), "")

    @staticmethod
    def _toggle_class(widget: widgets.DOMWidget, name: str, enabled: bool) -> None:
        if enabled:
            widget.add_class(name)
        else:
            widget.remove_class(name)

    def _button(
        self,
        path: _Path,
        props: Mapping[str, Any],
        form: str | None,
        *,
        validate: bool | None = None,
        before: Callable[[], None] | None = None,
    ) -> widgets.Button:
        widget = self._widget(path, widgets.Button)
        widget.add_class("openui-button")
        widget.layout.width = "fit-content"
        widget.layout.height = "auto"
        label = string(props.get("label"))
        widget.description = widget_text(label) or "…"
        primary = props.get("variant", "primary") == "primary"
        widget.button_style = (
            "danger" if props.get("type") == "destructive" else ("primary" if primary else "")
        )
        widget.disabled = not self._interactive
        action = props.get("action", props.get("share"))
        if action is None:
            action = Action((ActionStep("ToAssistant", (label,)),))
        if validate is None:
            validate = primary and self._validates(action)
        self._clicks[widget] = _Click(action, form, validate, before)
        return widget

    def _validates(self, action: Any) -> bool:
        if not isinstance(action, Action):
            return True
        for step in action.steps:
            if step.name == "Run":
                statement = self.runtime.program.statements.get(step.args[0])
                if statement is not None and statement.kind == Kind.MUTATION:
                    return True
            elif step.name not in {"OpenUrl", "Set", "Reset"}:
                return True
        return False

    def _bind(
        self, widget: widgets.Widget, field: Field, form: str | None, read: Callable[[], Any]
    ) -> None:
        self._controls[widget] = _Control(field, form, read)

    def _table(self, path: _Path, columns: list[Any], form: str | None) -> widgets.Widget:
        column_props = [
            (col.props, key)
            for col, key in self._child_paths((*path, "column"), columns)
            if isinstance(col, Element)
        ]
        data = [
            (col["data"] if isinstance(col.get("data"), list) else [], key)
            for col, key in column_props
        ]
        if not (
            any(col.get("type") == "action" for col, _ in column_props)
            or any(_contains_element(column) for column, _ in data)
        ):
            headings = "".join(
                f'<th scope="col">{escape(string(col.get("label")))}</th>'
                for col, _ in column_props
            )
            rows = "".join(
                "<tr>" + "".join(f"<td>{_cell_text(value)}</td>" for value in row) + "</tr>"
                for row in zip_longest(*(column for column, _ in data))
            )
            return self._html(
                path, f'<div class="openui-table"><table><thead><tr>{headings}</tr></thead>'
                f"<tbody>{rows}</tbody></table></div>",
            )
        table = self._widget(path, widgets.GridBox)
        table.add_class("openui-table")
        headers = [
            self._html((*key, "head"), f"<strong>{escape(string(col.get('label')))}</strong>")
            for col, key in column_props
        ]
        for header in headers:
            header.add_class("openui-table-header")
        cells = []
        for row in range(max((len(column) for column, _ in data), default=0)):
            for column, key in data:
                cell_path = (*key, "cell", row)
                cell = self._widget(cell_path, widgets.VBox)
                cell.add_class("openui-table-cell")
                value = column[row] if row < len(column) else None
                self._set_children(cell, self._children((*cell_path, "data"), value, form))
                cells.append(cell)
        table.layout.grid_template_columns = f"repeat({max(1, len(headers))}, minmax(0, 1fr))"
        self._set_children(table, (*headers, *cells))
        return table

    def _changed(self, change: dict[str, Any]) -> None:
        control = self._controls.get(change["owner"])
        if control is None or self._drawing is not None or not self._interactive:
            return
        self.runtime.write_field(control.field, control.read(), form=control.form)
        self._start_queries()

    def _clicked(self, button: widgets.Button) -> None:
        click = self._clicks.get(button)
        if click is None or button.disabled:
            return
        self._queue_action(click)

    def _queue_action(self, click: _Click) -> None:
        if self._drawing is not None or not self._interactive:
            return
        fields = tuple(
            {
                control.field.name: control.field
                for control in self._controls.values()
                if control.form == click.form
            }.values()
        )
        generation = self._response_generation
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self._dispatch(click, fields, generation, wait=True))
        else:
            # Widget callbacks land on the kernel loop.
            self._track_action(loop.create_task(self._dispatch(click, fields, generation)))

    def _track_action(self, task: asyncio.Task[None]) -> None:
        self._actions.add(task)
        task.add_done_callback(self._actions.discard)

    async def _dispatch(
        self, click: _Click, fields: tuple[Field, ...], generation: int, *, wait: bool = False
    ) -> None:
        def is_current() -> bool:
            return generation == self._response_generation

        if not is_current():
            return
        self._start()
        try:
            if click.before is not None:
                click.before()
            await self.runtime.dispatch(
                click.action, form=click.form, fields=fields, validate=click.validate,
                is_current=is_current,
            )
            if wait:
                await self.runtime.wait_idle(include_events=True)
        finally:
            self._render()
