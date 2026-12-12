"""Native form controls and their OpenUI value shapes."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from html import escape
from typing import TYPE_CHECKING, Any

import ipywidgets as widgets

from ._icons import icon_svg
from ._widget_text import widget_text
from .lang import Element, Field
from .lang.values import string

if TYPE_CHECKING:
    from .render import Renderer, _Path


INPUTS = {
    "Input",
    "TextArea",
    "Select",
    "RadioGroup",
    "CheckBoxGroup",
    "SwitchGroup",
    "DatePicker",
    "Slider",
    "Chips",
    "OptionCards",
}


@dataclass(frozen=True)
class FieldLabel:
    text: str
    hint: str


def _date(value: Any) -> date | None:
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    return None


def _range(start: widgets.DatePicker, end: widgets.DatePicker) -> dict[str, str] | None:
    values = {
        key: widget.value.isoformat()
        for key, widget in (("from", start), ("to", end))
        if widget.value
    }
    return values or None


def _selection(
    view: Renderer,
    path: _Path,
    kind: str,
    props: Mapping[str, Any],
    value: Any,
) -> tuple[widgets.Widget, Callable[[], Any]]:
    options = []
    for item in props.get("items", ()):
        if isinstance(item, Element) and "value" in item.props and not item.props.get("disabled"):
            label = item.props.get("label", item.props.get("title"))
            options.append((widget_text(label), item.props["value"]))
    allowed = {val for _, val in options}
    if kind == "Select":
        control = view._widget(path, widgets.Dropdown)
        control.options = [(widget_text(props.get("placeholder")) or "Select…", None), *options]
        control.value = value if isinstance(value, str) and value in allowed else None
    elif kind == "RadioGroup":
        control = view._widget(path, widgets.RadioButtons)
        control.options = options
        control.value = value if isinstance(value, str) and value in allowed else None
    elif props.get("type") == "multiple":
        control = view._widget(path, widgets.SelectMultiple)
        control.options = options
        control.rows = min(6, max(2, len(options)))
        selected = value if isinstance(value, list) else ([] if value is None else [value])
        control.value = tuple(dict.fromkeys(val for val in selected if val in allowed))
        return control, lambda: list(control.value)
    else:
        control = view._widget(path, widgets.ToggleButtons)
        control.options = options
        control.value = value if isinstance(value, str) and value in allowed else None
    return control, lambda: control.value


def _icon_selection(
    view: Renderer, path: _Path, props: Mapping[str, Any], value: Any, label: str
) -> tuple[widgets.VBox, list[tuple[widgets.ToggleButton, bool]], Callable[[], Any]] | None:
    options = [
        (item.props, option_path, icon_svg(item.props.get("icon", item.props.get("topContent"))))
        for item, option_path in view._child_paths((*path, "option"), props.get("items", ()))
        if isinstance(item, Element) and "value" in item.props
    ]
    if not any(svg for _, _, svg in options):
        return None

    multiple = props.get("type") == "multiple"
    selected = value if multiple and isinstance(value, list) else [value]
    controls = []
    enabled = []
    children = []
    for option, option_path, svg in options:
        key = option["value"]
        disabled = bool(option.get("disabled"))
        button = view._widget((*option_path, "button"), widgets.ToggleButton)
        button.description = widget_text(option.get("label", option.get("title")))
        button.tooltip = widget_text(option.get("subtitle"))
        button.layout.width = "fit-content"
        button.value = not disabled and key in selected
        controls.append((button, disabled))
        if not disabled:
            enabled.append((key, button))
        if svg:
            children.append(view._with_icon(option_path, button, svg))
        else:
            button.remove_class("openui-icon-control-button")
            children.append(button)

    def read() -> str | list[str] | None:
        active = [key for key, button in enabled if button.value]
        if multiple:
            return list(dict.fromkeys(active))
        # The native single-select control keeps its selection when clicked again.
        previous = value if any(key == value for key, _ in enabled) else None
        return next((key for key in active if key != previous), previous)

    title = view._html((*path, "label"), escape(label))
    title.add_class("openui-choice-label")
    row = view._widget((*path, "choices"), widgets.Box)
    row.layout.flex_flow = "row wrap"
    view._set_children(row, tuple(children))
    group = view._widget(path, widgets.VBox)
    view._set_children(group, (title, row))
    return group, controls, read


def _slider(
    view: Renderer,
    path: _Path,
    props: Mapping[str, Any],
    value: Any,
) -> tuple[widgets.Widget, Callable[[], list[float]]]:
    lower, upper = props.get("min", 0), props.get("max", 100)
    lower, upper = sorted((lower, upper))
    step = props.get("step", (upper - lower) / 100 if props.get("variant") == "continuous" else 1)
    step = step if math.isfinite(step) and step > 0 else 1
    selected = value if isinstance(value, list) and value else props.get("defaultValue") or [lower]
    points = []
    for point in selected:
        if isinstance(point, (float, int)) and math.isfinite(point):
            points.append(min(upper, max(lower, point)))
            if len(points) == 2:
                break
    if len(points) == 2:
        slider = view._widget(path, widgets.FloatRangeSlider)

        def read() -> list[float]:
            return list(slider.value)

        new_value = tuple(sorted(points))
    else:
        slider = view._widget(path, widgets.FloatSlider)

        def read() -> list[float]:
            return [slider.value]

        new_value = points[0] if points else lower
    with slider.hold_sync():
        # A disjoint range must be moved through an overlapping bound.
        if lower > slider.max:
            slider.max = upper
        slider.min, slider.max = lower, upper
        slider.step = step
        slider.value = new_value
        slider.continuous_update = False
    return slider, read


def render_input(
    view: Renderer,
    path: _Path,
    node: Element,
    form: str | None,
    field_label: FieldLabel | None = None,
) -> widgets.Widget:
    props = node.props
    kind = node.type
    field = Field(
        string(props.get("name")),
        kind.lower(),
        props.get("value", props.get("defaultValue")),
        props.get("rules"),
    )
    value = view.runtime.read_field(field, form=form)
    label = widget_text((field_label.text if field_label else "") or props.get("label") or field.name)
    hint = widget_text(field_label.hint) if field_label else ""
    error = view.runtime.field_errors.get(form, {}).get(field.name)
    feedback = "\n".join(filter(None, (hint, error)))
    widgets_to_bind = []
    if kind in {"CheckBoxGroup", "SwitchGroup"}:
        defaults = value if isinstance(value, dict) else {}
        group = view._widget(path, widgets.VBox)
        children = []
        items = {}
        for item, option_path in view._child_paths((*path, "option"), props.get("items", ())):
            if not isinstance(item, Element):
                continue
            name = string(item.props.get("name"))
            checkbox = view._widget(option_path, widgets.Checkbox)
            checkbox.description = widget_text(item.props.get("label") or name)
            checkbox.tooltip = widget_text(item.props.get("description"))
            checkbox.indent = False
            checkbox.value = bool(defaults.get(name, item.props.get("defaultChecked")))
            widgets_to_bind.append((checkbox, False))
            children.append(checkbox)
            items[name] = checkbox

        def read() -> dict[str, bool]:
            return {key: checkbox.value for key, checkbox in items.items()}

        if value is None and field.value is None:
            field = Field(field.name, field.component_type, read(), field.rules)
        view._set_children(group, tuple(children))
        widget = group
    elif kind == "DatePicker" and props.get("mode") == "range":
        pair = view._widget(path, widgets.HBox)
        start = view._widget((*path, "start"), widgets.DatePicker)
        end = view._widget((*path, "end"), widgets.DatePicker)
        dates = value if isinstance(value, dict) else {}
        start.value, end.value = _date(dates.get("from")), _date(dates.get("to"))
        start.description, end.description = "From", "To"
        start.tooltip = end.tooltip = ""
        view._set_children(pair, (start, end))
        widgets_to_bind.extend(((start, False), (end, False)))

        def read() -> dict[str, str] | None:
            return _range(start, end)

        widget = pair
    elif (
        kind in {"Chips", "OptionCards"}
        and (choice := _icon_selection(view, path, props, value, label)) is not None
    ):
        widget, widgets_to_bind, read = choice
    else:
        if kind in {"Input", "TextArea"}:
            cls = widgets.Text
            if kind == "TextArea":
                cls = widgets.Textarea
            elif props.get("type") == "password":
                cls = widgets.Password
            control = view._widget(path, cls)
            control.placeholder = widget_text(props.get("placeholder"))
            control.value = widget_text(value)
            if kind == "TextArea":
                control.rows = max(1, int(props.get("rows", 3)))

            def read() -> str:
                return control.value

        elif kind == "DatePicker":
            control = view._widget(path, widgets.DatePicker)
            control.value = _date(value)

            def read() -> str | None:
                return control.value.isoformat() if control.value else None

        elif kind == "Slider":
            control, read = _slider(view, path, props, value)
            if field.value is None:
                field = Field(field.name, field.component_type, read(), field.rules)
        else:
            control, read = _selection(view, path, kind, props, value)
        # ipywidgets links its native description with the input. When the
        # visible label is supplied by FormControl, include the visible help
        # and validation text in that native label for assistive technology.
        control.description = " ".join(filter(None, (label, hint, error))) if field_label else label
        widgets_to_bind.append((control, False))
        widget = control

    for control, disabled in widgets_to_bind:
        control.disabled = disabled or not view._interactive
        if control is widget:
            control.tooltip = feedback
        elif field_label is not None:
            control.tooltip = widget_text(
                "\n".join(filter(None, (field_label.text, control.tooltip, feedback)))
            )
        view._bind(control, field, form, read)
        control._openui_component_id = node.component_id

    if not field.rules:
        return widget
    box = view._widget((*path, "validation"), widgets.VBox)
    status = view._html(
        (*path, "validation-message"), f'<span role="alert">{escape(error or "")}</span>'
    )
    status.add_class("openui-field-error")
    status.layout.display = "" if error else "none"
    view._set_children(box, (widget, status))
    return box
