"""Editable cells backed by widgets and submitted as OpenUI form values."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from typing import TYPE_CHECKING, Any

import ipywidgets as widgets

from ._inputs import _date
from ._widget_text import widget_text
from .lang import Field
from .lang.values import string

if TYPE_CHECKING:
    from .render import Renderer, _Path


def _cell(
    view: Renderer, path: _Path, column: Mapping[str, Any], value: Any, label: str,
) -> widgets.ValueWidget:
    kind = column["type"]
    if kind == "select":
        cell = view._widget(path, widgets.Dropdown)
        options = [
            (widget_text(option["label"]), option["value"]) for option in column.get("options", ())
        ]
        cell.options = [("", None), *options]
        value = value if value in [option for _, option in options] else None
    elif kind == "number":
        cell = view._widget(path, widgets.FloatText)
        value = float(value) if isinstance(value, (float, int)) else 0.0
    elif kind == "date-single":
        cell = view._widget(path, widgets.DatePicker)
        value = _date(value)
    else:
        cell = view._widget(path, widgets.Text)
        value = widget_text(value)
    if not hasattr(cell, "_openui_saved_value"):
        cell.observe(_edit_changed, names="value")
    if getattr(cell, "_openui_saved_value", None) != value:
        cell.value = value
    cell._openui_saved_value = value
    cell.description = widget_text(label)
    cell.add_class("openui-cell-editor")
    cell.disabled = not view.runtime.program.final
    cell.layout.width = "100%"
    return cell


def _edit_changed(change: Any) -> None:
    if update := getattr(change.owner, "_openui_update_save", None):
        update()


def render_editable_table(
    view: Renderer,
    path: _Path,
    props: Mapping[str, Any],
) -> widgets.Widget:
    name = string(props.get("name"))
    columns = props.get("columns", ())
    table = view._widget((*path, "grid"), widgets.GridBox)
    table.add_class("openui-table")
    table.layout.grid_template_columns = f"repeat({max(1, len(columns))}, minmax(8em, 1fr))"
    table.layout.overflow = "auto"
    headers = [
        view._html(
            (*path, "heading", index), f"<strong>{escape(column.get('header', ''))}</strong>"
        )
        for index, column in enumerate(columns)
    ]
    for header in headers:
        header.add_class("openui-table-header")
    field = Field(name, "EditableTable", props.get("data", []))
    saved = view.runtime.read_field(field, form=name)
    rows = []
    for index, row in enumerate(saved):
        values = row.get("values", ())
        cells = [
            _cell(
                view,
                (*path, "cell", row["id"], index, i),
                column,
                values[i] if i < len(values) else None,
                f"{column.get('header') or column['key']}, row {row['id'] or index + 1}",
            )
            for i, column in enumerate(columns)
        ]
        rows.append((row["id"], cells))
    view._set_children(table, (*headers, *(cell for _, cells in rows for cell in cells)))

    def save() -> None:
        data = []
        for row_id, cells in rows:
            values = [
                (cell.value.isoformat() if cell.value is not None else "")
                if isinstance(cell, widgets.DatePicker)
                else (cell.value if cell.value is not None else "")
                for cell in cells
            ]
            data.append({"id": row_id, "values": values})
        view.runtime.write_field(field, data, form=name)

    save_button = view._button((*path, "save"), {"label": "Save Changes"}, name, before=save)
    editors = [cell for _, cells in rows for cell in cells]

    def update_save() -> None:
        save_button.disabled = not view.runtime.program.final or not any(
            cell.value != cell._openui_saved_value for cell in editors
        )

    for cell in editors:
        cell._openui_update_save = update_save
    update_save()
    result = view._widget(path, widgets.VBox)
    view._set_children(result, (table, save_button))
    return result
