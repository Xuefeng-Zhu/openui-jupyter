"""Native ipywidgets view of a streaming OpenUI runtime."""

from __future__ import annotations

import asyncio
import inspect
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from html import escape
from typing import Any, TypeVar

import ipywidgets as widgets

from ._components import render_component
from ._editable_table import render_editable_table
from ._inputs import INPUTS, render_input
from ._plots import CHARTS, render_chart
from ._theme import STYLE
from .lang import (
    Action,
    ActionStep,
    Binding,
    Element,
    Field,
    Kind,
    LibrarySpec,
    Runtime,
    StreamingParser,
)
from .lang.evaluation import Function
from .lang.model import Program
from .lang.runtime import Frame
from .lang.values import string
from .library import library_spec
from .tools import NotebookTools, Tools

_Path = tuple[str | int, ...]
_Widget = TypeVar("_Widget", bound=widgets.Widget)
_GAPS = ("none", "xs", "s", "l", "xl", "2xl")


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


class Renderer(widgets.VBox):
    """Display OpenUI in a notebook and feed it with push(), end() or set_response().

    The renderer owns one runtime. Its state survives subsequent responses and
    can also be read or changed through the public runtime attribute.
    """

    def __init__(
        self,
        library: LibrarySpec | None = None,
        *,
        tools: Tools | None = None,
        dataframes: bool = False,
        namespace: Mapping[str, Any] | None = None,
        on_action: Callable[[dict[str, Any]], Any] | None = None,
        functions: Mapping[str, Function] | None = None,
    ):
        super().__init__()
        self.add_class("openui-renderer")
        self.layout.width = "100%"
        library = library if library is not None else library_spec()
        self._tools = (
            tools
            if isinstance(tools, NotebookTools) and not dataframes
            else NotebookTools(tools, dataframes=dataframes, namespace=namespace)
        )
        self._action_handlers: list[Callable[[dict[str, Any]], Any]] = []
        if on_action is not None:
            self.on_action(on_action)
        self.runtime = Runtime(
            library,
            tools=self._tools,
            on_event=self._notify_action,
            functions=functions,
        )
        self._parser = StreamingParser(library)
        self._widgets: dict[_Path, widgets.Widget] = {}
        self._seen: set[_Path] = set()
        self._controls: dict[widgets.Widget, _Control] = {}
        self._clicks: dict[widgets.Button, _Click] = {}
        self._updating = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._actions: set[asyncio.Task[None]] = set()
        self._dismissals: dict[_Path, asyncio.TimerHandle] = {}
        self._unsubscribe = self.runtime.subscribe(self._render)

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

    def on_action(self, callback: Callable[[dict[str, Any]], Any], *, remove: bool = False) -> None:
        """Register or remove a sync or async OpenUI action callback."""
        if callback in self._action_handlers:
            if remove:
                self._action_handlers.remove(callback)
        elif not remove:
            self._action_handlers.append(callback)

    async def _notify_action(self, event: dict[str, Any]) -> None:
        for handler in tuple(self._action_handlers):
            result = handler(event)
            if inspect.isawaitable(result):
                await result

    def push(self, chunk: str) -> None:
        """Append a chunk. After end(), the next chunk starts a fresh response."""
        self._load(self._parser.push(chunk))

    def end(self) -> None:
        """Finalize the current response and enable actions and queries."""
        self._load(self._parser.end())

    def set_response(self, text: str) -> None:
        """Replace the source with a complete response."""
        self._parser = StreamingParser(self.runtime.library)
        self._load(self._parser.push(text, final=True))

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
            unsubscribe()
            self._controls.clear()
            self._clicks.clear()
            self._action_handlers.clear()
            for timer in self._dismissals.values():
                timer.cancel()
            self._dismissals.clear()
            self.children = ()
            for widget in self._widgets.values():
                self._dispose(widget)
            self._widgets.clear()
        super().close()
        self.layout.close()
        return unsubscribe is not None

    def _render(self, _frame: Frame) -> None:
        self.runtime.render_view(self._draw)

    def _draw(self, frame: Frame) -> Renderer:
        self._seen.clear()
        self._controls.clear()
        self._clicks.clear()
        self._updating = True
        try:
            css = self._widget(("style",), widgets.HTML, value=STYLE)
            css.layout.display = "none"
            if frame.root is not None:
                children = (self._element(frame.root, ("root", frame.root.type), None),)
            elif not frame.program.final:
                children = (self._placeholder(("pending-root",)),)
            elif frame.errors:
                status = self._html(
                    ("error",), f'<span role="alert">{escape(frame.errors[0].message)}</span>'
                )
                status.add_class("openui-field-error")
                children = (status,)
            else:
                children = ()
            self._set_children(self, (css, *children))
        finally:
            self._updating = False
        for path in self._widgets.keys() - self._seen:
            self._dispose(self._widgets.pop(path))
            self._cancel_dismissal(path)
        return self

    @staticmethod
    def _dispose(widget: widgets.Widget) -> None:
        widget.close()
        for name in ("layout", "style"):
            model = getattr(widget, name, None)
            if isinstance(model, widgets.Widget):
                model.close()

    def _widget(self, path: _Path, cls: type[_Widget], **initial: Any) -> _Widget:
        self._seen.add(path)
        widget = self._widgets.get(path)
        if not isinstance(widget, cls):
            if widget is not None:
                self._dispose(widget)
            widget = self._widgets[path] = cls(**initial)
            if isinstance(widget, widgets.Button):
                widget.on_click(self._clicked)
            elif isinstance(widget, widgets.ValueWidget) and not isinstance(widget, widgets.HTML):
                widget.observe(self._changed, names="value")
        return widget

    @staticmethod
    def _set_children(box: widgets.Box, children: tuple[widgets.Widget, ...]) -> None:
        if box.children != children:
            box.children = children

    def _html(self, path: _Path, markup: str) -> widgets.HTML:
        widget = self._widget(path, widgets.HTML)
        widget.value = markup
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
        if timer := self._dismissals.pop(path, None):
            timer.cancel()

    def _dismiss_later(self, path: _Path, binding: Binding) -> None:
        if path in self._dismissals or not self.runtime.program.final:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        def dismiss() -> None:
            self._dismissals.pop(path, None)
            self.runtime.set_state(binding.name, False)

        self._dismissals[path] = loop.call_later(3, dismiss)

    def _children(self, path: _Path, values: Any, form: str | None) -> tuple[widgets.Widget, ...]:
        result: list[widgets.Widget] = []
        for value, child_path in self._child_paths(
            path, values if isinstance(values, (list, tuple)) else [values]
        ):
            if isinstance(value, Element):
                result.append(self._element(value, child_path, form))
            elif isinstance(value, (list, tuple)):
                result.extend(self._children(child_path, value, form))
            else:
                result.append(self._html(child_path, escape(string(value))))
        return tuple(result)

    def _element(self, node: Element, path: _Path, form: str | None) -> widgets.Widget:
        props = node.props
        if node.type in {"Stack", "Card", "Form", "Buttons"}:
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
            widget = render_input(self, path, node, form)
        elif node.type == "EditableTable":
            widget = render_editable_table(self, path, props)
        elif node.type == "Table":
            widget = self._table(path, props.get("columns", []), form)
        elif node.type in CHARTS:
            widget = render_chart(self, path, node)
        else:
            widget = render_component(self, path, node, form)
        widget._openui_component_id = node.component_id
        return widget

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
        widget.description = label or "…"
        primary = props.get("variant", "primary") == "primary"
        widget.button_style = (
            "danger" if props.get("type") == "destructive" else ("primary" if primary else "")
        )
        widget.disabled = not self.runtime.program.final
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
        table = self._widget(path, widgets.GridBox)
        table.add_class("openui-table")
        column_props = [
            (col.props, key)
            for col, key in self._child_paths((*path, "column"), columns)
            if isinstance(col, Element)
        ]
        headers = [
            self._html((*key, "head"), f"<strong>{escape(string(col.get('label')))}</strong>")
            for col, key in column_props
        ]
        for header in headers:
            header.add_class("openui-table-header")
        data = [
            (col["data"] if isinstance(col.get("data"), list) else [], key)
            for col, key in column_props
        ]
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
        if control is None or self._updating:
            return
        self.runtime.write_field(control.field, control.read(), form=control.form)
        self._start_queries()

    def _clicked(self, button: widgets.Button) -> None:
        click = self._clicks.get(button)
        if click is None or button.disabled:
            return
        fields = tuple(
            {
                control.field.name: control.field
                for control in self._controls.values()
                if control.form == click.form
            }.values()
        )
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self._dispatch(click, fields, wait=True))
        else:
            # Widget callbacks land on the kernel loop.
            task = loop.create_task(self._dispatch(click, fields))
            self._actions.add(task)
            task.add_done_callback(self._actions.discard)

    async def _dispatch(
        self, click: _Click, fields: tuple[Field, ...], *, wait: bool = False
    ) -> None:
        self._start()
        try:
            if click.before is not None:
                click.before()
            await self.runtime.dispatch(
                click.action, form=click.form, fields=fields, validate=click.validate
            )
            if wait:
                await self.runtime.wait_idle(include_events=True)
        finally:
            self.runtime.render_view(self._draw)
