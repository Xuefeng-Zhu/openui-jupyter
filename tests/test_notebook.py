import asyncio
import json
import subprocess
import sys

import httpx
import ipywidgets as widgets
import pandas as pd
import pytest

from openui_jupyter.chat import Chat
from openui_jupyter.llm import LLM
from openui_jupyter.render import Renderer


def descendants(widget, cls):
    if isinstance(widget, cls):
        yield widget
    if isinstance(widget, widgets.Box):
        for child in widget.children:
            yield from descendants(child, cls)


def test_renderer_can_survive_until_python_exits():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            'from openui_jupyter.render import Renderer; view = Renderer(); '
            'view.set_response("root = Stack([])")',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Exception ignored in" not in result.stderr
    assert "was never awaited" not in result.stderr


def test_streaming_bar_chart_opens_with_scales(monkeypatch):
    bqplot = pytest.importorskip("bqplot")
    original_open = bqplot.Bars.open
    opened = []

    def record_scales(mark):
        opened.append((mark, set(mark.scales)))
        original_open(mark)

    monkeypatch.setattr(bqplot.Bars, "open", record_scales)
    view = Renderer()
    try:
        view.push('root = Stack([BarChart(["Mon", "Tue"], [series])])\n')
        view.push('series = Series("Orders", [4, 7])')
        view.end()
        [(mark, scales)] = opened
        assert scales == {"x", "y"}
        assert mark.y.tolist() == [[4.0, 7.0]]
        assert (mark.scales["y"].min, mark.scales["y"].max) == (0.0, 7.0)
    finally:
        view.close()


def test_native_form_runs_mutation_and_exposes_values():
    saved = []
    events = []

    async def save_note(note: str) -> str:
        """Save a note in the notebook."""
        saved.append(note)
        return note

    async def run():
        view = Renderer(tools=[save_note])
        try:
            view.on_action(events.append)
            view.set_response(
                """root = Stack([form])
form = Form("notes", buttons, [field])
buttons = Buttons([submit])
submit = Button("Save", Action([@Run(save), @ToAssistant("Saved")]))
field = FormControl("Note", note)
note = Input("note", "", "text", {required: true}, $note)
$note = ""
save = Mutation("save_note", {note: $note})"""
            )
            button = next(descendants(view, widgets.Button))
            button.click()
            await view.wait_idle()
            assert not events and not saved
            next(descendants(view, widgets.Text)).value = "Widget values are live"
            button.click()
            await view.wait_idle()
            assert saved == ["Widget values are live"]
            assert view.state["$note"] == saved[0]
            assert view.state["forms"]["notes"]["note"] == saved[0]
            assert events[0]["formState"]["notes"]["note"]["value"] == saved[0]
        finally:
            await view.aclose()

    asyncio.run(run())


def test_dataframe_query_opt_in_and_tracks_namespace():
    namespace = {"sales": pd.DataFrame({"team": ["Ops"], "amount": [1]})}
    assert not Renderer(namespace=namespace).tool_descriptions

    async def run():
        view = Renderer(dataframes=True, namespace=namespace)
        try:
            namespace["sales"] = pd.DataFrame({"team": ["Lab", "Ops"], "amount": [2, 3]})
            view.set_response(
                """root = Stack([table])
table = Table([Col("Amount", data.rows.amount)])
data = Query("query_sales", {where: {team: "Lab"}, columns: ["amount"], limit: 1}, {rows: []})"""
            )
            await view.wait_idle()
            assert not view.runtime.frame.errors
            columns = view.runtime.frame.root.props["children"][0].props["columns"]
            assert columns[0].props["data"] == [2]
        finally:
            await view.aclose()

    asyncio.run(run())


def test_chat_action_streams_new_answer_with_form_context_and_history():
    requests = []
    answers = iter(
        [
            """]]>openui:content
root = Stack([form])
form = Form("order", buttons, [field])
buttons = Buttons([submit])
submit = Button("Continue", @ToAssistant("Confirm the order", {id: 42}))
field = FormControl("Name", Input("name"))
]]>openui:context
{"internal":true}
]]>openui:end""",
            'root = Stack([TextContent("Confirmed")])',
        ]
    )

    def status(order_id: int) -> str:
        """Look up a notebook order."""
        return f"Order {order_id}"

    def handler(request):
        requests.append(json.loads(request.content)["messages"])
        chunk = {"choices": [{"delta": {"content": next(answers)}}]}
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n",
        )

    async def run():
        chat = Chat(llm=LLM(model="fake", transport=httpx.MockTransport(handler)), tools=[status])
        try:
            first = await chat.ask("Show the order")
            next(descendants(first, widgets.Text)).value = "Morgan"
            assert first.state["forms"]["order"] == {"name": "Morgan"}
            next(descendants(first, widgets.Button)).click()
            await first.wait_idle()
            assert len(chat.answers) == 2
            assert chat.answers[0] is first
            assert chat.answers[1].runtime.frame.root.type == "Stack"
            assert len(chat.messages) == 4
            assert "status(order_id: number)" in requests[0][0]["content"]
            assert "Look up a notebook order." in requests[0][0]["content"]
            assert "internal" not in requests[1][2]["content"]
            assert "]]>openui:" not in requests[1][2]["content"]
            _, payload = requests[1][3]["content"].split("context and form values = ")
            assert json.loads(payload)[1]["order"]["name"]["value"] == "Morgan"
            assert json.loads(payload)[2] == {"id": 42}
        finally:
            chat.close()

    asyncio.run(run())
