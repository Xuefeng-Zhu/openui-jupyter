"""Run the packaged examples in isolated interpreters without pytest."""

import asyncio
import json
import os
import sys
from importlib.resources import files
from pathlib import Path

import ipywidgets as widgets
from IPython.core.interactiveshell import InteractiveShell

from openui_jupyter.render import Renderer


def descendants(widget, cls):
    if isinstance(widget, cls):
        yield widget
    if isinstance(widget, widgets.Box):
        for child in widget.children:
            yield from descendants(child, cls)


def markup(view):
    return "".join(item.value for item in descendants(view, widgets.HTML))


def hello():
    package = files("openui_jupyter")
    for name in ("_browser.js", "data/openui-library.json", "data/lucide-icons.json"):
        assert package.joinpath(name).read_bytes(), name

    readme = Path("README.md").read_text(encoding="utf-8")
    section = readme.split("### Render in a notebook cell", 1)[1]
    code = section.split("```python\n", 1)[1].split("```", 1)[0]
    shell = InteractiveShell.instance()
    shell.run_cell(code).raise_error()
    view = shell.user_ns["view"]
    assert isinstance(view, Renderer)
    assert "Hello from OpenUI" in markup(view)
    assert view.runtime.frame.program.final and not view.runtime.frame.errors
    view.close()


async def demo():
    os.environ.pop("OPENUI_API_KEY", None)
    os.environ.pop("OPENUI_MODEL", None)
    shell = InteractiveShell.instance()
    ns = shell.user_ns
    notebook = json.loads(Path("examples/demo.ipynb").read_text(encoding="utf-8"))
    progress = []
    events = []
    errors = []
    views = []

    def track_renderer(**kwargs):
        view = Renderer(**kwargs)
        views.append(view)
        view.on_error(errors.extend)

        def record_frame(frame):
            if not frame.program.final and view is ns.get("dashboard"):
                html = markup(view)
                if "Fulfillment dashboard" in html:
                    progress.append("Shipments by hub" in html)

        view.runtime.subscribe(record_frame)
        return view

    for cell in notebook["cells"]:
        if cell["cell_type"] != "code":
            continue
        code = "".join(cell["source"])
        result = await shell.run_cell_async(code, transformed_cell=shell.transform_cell(code))
        result.raise_error()
        if "from openui_jupyter.render import Renderer" in code:
            ns["Renderer"] = track_renderer

    assert progress and not progress[0] and progress[-1], "Expected dashboard growth before end()"
    assert "Reno" in markup(ns["dashboard"])
    form = ns["form_view"]
    form.on_action(events.append)
    field, = descendants(form, widgets.Text)
    note = "Confirm Reno pickup"
    field.value = note
    save, = (b for b in descendants(form, widgets.Button) if b.description == "Save note")
    save.click()
    await form.wait_idle()
    assert ns["handoff_notes"] == [note]
    assert ns["status"].value == f"Saved to Python · {note}"
    event, = events
    assert event["type"] == "continue_conversation"
    assert event["formState"]["handoff"]["note"]["value"] == note

    query = ns["query_view"]
    region, = descendants(query, widgets.Dropdown)
    assert region.value == "Pacific" and "<td>Oakland</td>" in markup(query)
    region.value = "Mountain"
    await query.wait_idle()
    table = markup(query)
    assert "<td>Reno</td>" in table and "<td>Salt Lake City</td>" in table
    assert "<td>Oakland</td>" not in table and "<td>Portland</td>" not in table
    assert not errors, errors
    for view in views:
        await view.aclose()


if __name__ == "__main__":
    if sys.argv[1] == "hello":
        hello()
    else:
        asyncio.run(demo())
