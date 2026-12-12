import asyncio
import json
import subprocess
import sys
from html import escape
from types import SimpleNamespace
from xml.etree import ElementTree

import httpx
import ipywidgets as widgets
import pandas as pd
import pytest

from openui_jupyter import render
from openui_jupyter._browser import BrowserBehavior
from openui_jupyter.chat import Chat
from openui_jupyter.lang import CallableTools, serialize
from openui_jupyter.llm import LLM
from openui_jupyter.render import Renderer
from openui_jupyter.tools import MCPTools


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


def test_rejected_custom_button_actions_are_inert(library):
    events = []
    view = Renderer(library=library, on_action=events.append)
    try:
        view.set_response(
            'root = Stack([Button("Copy", @CopyToClipboard(12)), '
            'Button("Bound copy", @CopyToClipboard($text)), Button("Bare")])\n$text = 12'
        )
        literal, bound, bare = view.children[-1].children
        literal.click()
        bound.click()
        assert events == []
        assert {error.source for error in view.runtime.frame.errors} == {"parser", "runtime"}

        bare.click()
        assert [(event["type"], event["humanFriendlyMessage"]) for event in events] == [
            ("continue_conversation", "Bare")
        ]
        events.clear()
        view.runtime.set_state("$text", "Now valid")
        bound.click()
        assert [(event["type"], event["params"]) for event in events] == [
            ("CopyToClipboard", {"text": "Now valid"})
        ]
    finally:
        view.close()


def test_rejected_builtin_button_actions_do_not_send_the_label():
    events = []
    view = Renderer(on_action=events.append)
    try:
        view.set_response(
            'root = Stack([Button("Run", @Run(missing)), Button("Set", @Set(wrong, 1)), '
            'Button("Reset", @Reset()), Button("Mixed", @Reset($x, "oops")), '
            'Button("Bare")])\n$x = "default"'
        )
        view.runtime.set_state("$x", "changed")
        run, set_, reset, mixed, bare = descendants(view, widgets.Button)
        for button in (run, set_, reset, mixed):
            button.click()
        assert not events
        assert view.runtime.state["$x"] == "default"
        bare.click()
        assert [(event["type"], event["humanFriendlyMessage"]) for event in events] == [
            ("continue_conversation", "Bare")
        ]
    finally:
        view.close()


@pytest.mark.parametrize("streaming", [False, True], ids=["batch", "stream"])
def test_query_accepts_component_arguments(streaming):
    calls = []

    def read(item):
        button, = item["components"]
        message, context = button.props["action"].steps[0].args
        calls.append((button.type, message, context))
        return message

    async def scenario():
        view = Renderer(tools={"read": read})
        source = (
            'root = TextContent(result)\n'
            '$label = "Original"\n'
            'button = Button("Send", @ToAssistant($label, {tags: ["demo"]}))\n'
            'result = Query("read", {item: {components: [button]}}, "Preview")'
        )
        try:
            if streaming:
                view.push(source)
                assert "Preview" in view.children[-1].value
                assert calls == []
                view.end()
            else:
                view.set_response(source)
            await view.wait_idle()
            assert "Original" in view.children[-1].value
            assert calls == [("Button", "Original", {"tags": ["demo"]})]

            view.apply_patch('root = TextContent("Result: " + result)')
            await view.wait_idle()
            assert "Result: Original" in view.children[-1].value
            assert len(calls) == 1

            view.runtime.set_state("$label", "Updated")
            await view.wait_idle()
            assert "Result: Updated" in view.children[-1].value
            assert calls[-1] == ("Button", "Updated", {"tags": ["demo"]})
            assert len(calls) == 2
        finally:
            await view.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("update", ["replace", "stream", "patch", "queued"])
def test_mutation_action_continues_only_in_the_same_response(update):
    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        events = []

        async def save(_args):
            started.set()
            await release.wait()

        view = Renderer(tools={"save": save}, on_action=events.append)
        mutation = '\nsave = Mutation("save", {})'
        try:
            view.set_response(
                'root = Button("Save", Action([@Run(save), @ToAssistant("saved")]))' + mutation
            )
            next(descendants(view, widgets.Button)).click()
            if update != "queued":
                await asyncio.wait_for(started.wait(), timeout=2)
            replacement = 'root = TextContent("New")' + mutation
            if update == "patch":
                view.apply_patch(replacement)
            elif update == "stream":
                view.push(replacement)
                view.end()
            else:
                view.set_response(replacement)
            release.set()
            await view.wait_idle()
            assert started.is_set() == (update != "queued")
            assert [event["humanFriendlyMessage"] for event in events] == (
                ["saved"] if update == "patch" else []
            )
        finally:
            await view.aclose()

    asyncio.run(scenario())


@pytest.mark.parametrize("declared_prefix", ["", "$d = 3\n"])
def test_streamed_state_identifier_splits_match_batch_in_store_and_event(declared_prefix):
    before = declared_prefix + 'root = Stack([Button("Send"), TextContent("" + '
    identifier = "$days"
    after = ")])\n$days = 7"
    events = []
    with_batch = Renderer(on_action=events.append)
    try:
        with_batch.set_response(before + identifier + after)
        next(descendants(with_batch, widgets.Button)).click()
        [expected_event] = events
        expected_state = with_batch.runtime.state
        assert expected_state == ({"$d": 3, "$days": 7} if declared_prefix else {"$days": 7})
    finally:
        with_batch.close()

    for split in range(len(identifier) + 1):
        events.clear()
        view = Renderer(on_action=events.append)
        try:
            view.push(before + identifier[:split])
            assert view.runtime.state == ({"$d": 3} if declared_prefix else {})
            view.push(identifier[split:] + after)
            view.end()
            assert view.runtime.state == expected_state
            next(descendants(view, widgets.Button)).click()
            assert events == [expected_event]
        finally:
            view.close()


def test_complete_state_reference_survives_a_provisional_reference_to_the_same_key():
    view = Renderer()
    try:
        view.push('root = TextContent("" + $d + $d')
        assert view.runtime.state == {"$d": None}
        view.push("ays")
        assert view.runtime.state == {"$d": None}
        view.end()
        assert view.runtime.state == {"$d": None, "$days": None}
    finally:
        view.close()


def test_replaced_stream_framing_drops_only_transient_page_defaults():
    events = []
    view = Renderer(on_action=events.append)
    try:
        view.set_response('root = Button("Old")\n$committed = "kept"')
        view.push('root = Button("Speculative")\n$draft = "old"\n$type = "default"\n')
        assert view.runtime.state["$draft"] == "old"
        view.runtime.set_state("$type", "typed")
        view.push('```openui\nroot = Button("Send")\n$live = "new"\n```')
        view.end()
        next(descendants(view, widgets.Button)).click()
        assert events[0]["formState"] == {"$committed": "kept", "$type": "typed", "$live": "new"}
        view.apply_patch('root = Button("Patched")\n$live = null')
        assert view.runtime.state["$live"] == "new"
    finally:
        view.close()


def test_explicit_input_binding_transforms_writes_and_updates_dependent_heading():
    view = Renderer()
    try:
        view.set_response(
            'root = Stack([Input("transform", null, "text", null, $count = $value + $suffix), '
            'Input("plain", null, "text", null, $count), TextContent($count)])\n'
            '$count = "before"\n$suffix = "!"'
        )
        transformed, plain = descendants(view, widgets.Text)
        heading = view.children[-1].children[-1]
        assert transformed.value == plain.value == "before"

        transformed.value = "after"
        assert view.runtime.state == {"$count": "after!", "$suffix": "!"}
        assert plain.value == "after!"
        assert "after!" in heading.value

        plain.value = "unchanged"
        assert view.runtime.state["$count"] == "unchanged"
        assert transformed.value == "unchanged"
        assert "unchanged" in heading.value

        view.runtime.set_state("$suffix", "?")
        transformed.value = "again"
        assert view.runtime.state["$count"] == "again?"
        assert "again?" in heading.value

        saved = serialize(view.runtime.frame.root, view.library, state=view.runtime.state)
        view.set_response(saved)
        transformed.value = "restored"
        assert view.runtime.state["$count"] == "restored?"
    finally:
        view.close()


def test_legacy_assignment_in_non_bindable_prop_reads_current_state():
    view = Renderer()
    try:
        view.set_response('root = TextContent($city = "Rome")\n$city = "Paris"')
        heading = view.children[-1]
        assert "Paris" in heading.value
        view.runtime.set_state("$city", "Tokyo")
        assert view.children[-1] is heading
        assert "Tokyo" in heading.value
    finally:
        view.close()


def test_utf16_index_results_are_safe_to_send_to_native_widgets():
    view = Renderer()
    try:
        view.set_response(
            'root = Stack([TextContent("😀"[0]), TextContent("😀"[0] + "😀"[1]), '
            'Input("note", "😀"[1], "text", null, $value), Button("😀"[1])])\n'
            '$value = "😀"[0]'
        )
        first, pair, field, button = view.children[-1].children
        assert "�" in first.value
        assert "😀" in pair.value
        assert (field.value, field.placeholder, button.description) == ("�", "�", "�")
        assert view.runtime.state["$value"] == "\ud83d"
        for model in (first, pair, field, button):
            json.dumps(model.get_state(), ensure_ascii=False).encode("utf-8")
    finally:
        view.close()


def test_matplotlib_chart_repaints_when_empty_data_returns():
    pytest.importorskip("matplotlib")
    view = Renderer()
    try:
        view.set_response('root = RadialChart(["A"], $values)\n$values = [4]')
        chart, = descendants(view, widgets.Output)
        assert len(chart.outputs) == 1
        view.runtime.set_state("$values", [])
        assert chart.outputs == ()
        view.runtime.set_state("$values", [4])
        assert tuple(descendants(view, widgets.Output)) == (chart,)
        [output] = chart.outputs
        assert "image/png" in output["data"]
    finally:
        view.close()


def test_chart_theme_change_repaints_the_same_canvas():
    pytest.importorskip("matplotlib")
    auto, dark = Renderer(), Renderer(theme="dark")
    try:
        source = 'root = RadialChart(["A"], [4])'
        auto.set_response(source)
        dark.set_response(source)
        canvas, = descendants(auto, widgets.Output)
        explicit_canvas, = descendants(dark, widgets.Output)
        light = canvas.outputs
        assert explicit_canvas.outputs != light
        browser, = descendants(auto, BrowserBehavior)
        browser.dark = True
        assert next(descendants(auto, widgets.Output)) is canvas
        assert canvas.outputs == explicit_canvas.outputs
        browser.dark = False
        assert canvas.outputs == light
    finally:
        auto.close()
        dark.close()


def test_required_checkbox_group_needs_a_selection_on_submit():
    events = []
    view = Renderer(on_action=events.append)
    try:
        view.set_response(
            'root = Form("prefs", Buttons([Button("Save")]), '
            '[FormControl("Options", CheckBoxGroup("choices", '
            '[CheckBoxItem("A", "", "a")], {required: true}))])'
        )
        checkbox, = descendants(view, widgets.Checkbox)
        save, = descendants(view, widgets.Button)
        save.click()
        assert events == []
        assert view.runtime.field_errors["prefs"]["choices"] == "At least one option is required"
        checkbox.value = True
        save.click()
        assert len(events) == 1
        assert view.state["forms"]["prefs"]["choices"] == {"a": True}
        checkbox.value = False
        save.click()
        assert len(events) == 1
    finally:
        view.close()


def test_renderer_reports_final_rejected_statement_range_and_recovery():
    seen = []
    view = Renderer(on_error=seen.append)
    try:
        view.push('root = TextContent("OK")\n  broken = 1 +')
        assert seen == []
        view.end()
        [(error,)] = seen
        assert error.code == "rejected-statement"
        assert error.as_dict()["range"] == {
            "start": {"line": 2, "column": 3}, "end": {"line": 2, "column": 15},
        }
        view.set_response('root = TextContent("Recovered")')
        assert seen[-1] == ()
    finally:
        view.close()


def test_renderer_snapshot_restores_first_query_and_scoped_fields():
    calls, changes, events = [], [], []
    source = (
        'root = Stack([Input("filter", null, "text", null, $term), Input("note"), '
        'Form("details", Buttons([Button("Send")]), [Input("note")]), TextContent(rows)])\n'
        '$term = "default"\nrows = Query("find", {term: $term}, "waiting")'
    )
    original = Renderer(tools={"find": lambda term: term}, on_state_change=changes.append)
    try:
        original.set_response(source)
        filter_, page, form = descendants(original, widgets.Text)
        filter_.value, page.value, form.value = "restored", "page text", "form text"
        snapshot = original.state
        assert changes[-1] == snapshot
        assert changes[0]["$term"] == "default"
    finally:
        original.close()

    def find(term):
        calls.append(term)
        return term

    restored = Renderer(initial_state=snapshot, tools={"find": find}, on_action=events.append)
    try:
        restored.set_response(source)
        assert calls == ["restored"]
        assert [field.value for field in descendants(restored, widgets.Text)] == [
            "restored", "page text", "form text",
        ]
        assert restored.state == snapshot
        next(descendants(restored, widgets.Button)).click()
        assert events[0]["formState"] == {
            "details": {"note": {"value": "form text", "componentType": "input"}}
        }
    finally:
        restored.close()


def test_editable_table_labels_cells_and_saves_only_dirty_rows():
    events = []
    view = Renderer(on_action=events.append)
    source = (
        'root = EditableTable("roster", [{type: "text", key: "name", header: "Name"}], '
        '[{id: "r1", values: ["Ada"]}, {id: "r2", values: ["Jo"]}])'
    )
    try:
        view.push(source)
        first, second = descendants(view, widgets.Text)
        save, = descendants(view, widgets.Button)
        assert (first.description, second.description) == ("Name, row r1", "Name, row r2")
        assert first.disabled and save.disabled
        view.end()
        assert not first.disabled and save.disabled
        save.click()
        assert not events
        first.value = "AVA"
        assert not save.disabled
        first.value = "Ada"
        assert save.disabled
        first.value = "Ava"
        save.click()
        assert save.disabled
        save.click()
        assert len(events) == 1
        assert events[0]["formState"]["roster"]["roster"]["value"] == [
            {"id": "r1", "values": ["Ava"]}, {"id": "r2", "values": ["Jo"]},
        ]
    finally:
        view.close()


@pytest.mark.parametrize(
    ("name", "category", "resolved"),
    [
        ("map-pin", "", "map-pin"),
        ("ambulance", "", "ambulance"),
        ("MapPin", "", "map-pin"),
        ("circleCheck", "", "circle-check"),
        ("ArrowUp10", "", "arrow-up-1-0"),
        ("Grid2x2", "", "grid-2x2"),
        ("arrow-down-up", "", "arrow-down-up"),
        ("down-up-arrow", "", "arrow-up-down"),
        ("map-pin-extra", "", "map-pin"),
        ("zigzag-unique", " Finance ", "dollar-sign"),
        ('"></svg><img src=x onerror="alert(1)">', "", "circle-dot"),
    ],
)
def test_lucide_icon_names_render_inline(name, category, resolved):
    view = Renderer()
    try:
        view.set_response(f"root = Icon({json.dumps(name)}, {json.dumps(category)})")
        markup = view.children[-1].value
        assert markup.startswith("<svg ")
        assert f'data-lucide="{resolved}"' in markup
        assert f'aria-label="{escape(name)}"' in markup
        assert 'stroke="currentColor"' in markup
        assert "<img" not in markup
        assert len(ElementTree.fromstring(markup)) > 0
        assert not view.runtime.frame.errors
    finally:
        view.close()


@pytest.mark.parametrize(
    ("component", "icon", "title"),
    [
        ('IconText(Icon("MapPin"), "info", "md", "& Nearby", "Locations")', "map-pin", "& Nearby"),
        ('Tag("& Ready", Icon("CircleCheck"))', "circle-check", "& Ready"),
    ],
)
def test_lucide_icon_with_a_label(component, icon, title):
    view = Renderer()
    try:
        view.set_response(f"root = {component}")
        markup = view.children[-1].value
        assert f'data-lucide="{icon}"' in markup
        assert 'aria-hidden="true"' in markup
        assert escape(title) in markup
        assert not view.runtime.frame.errors
    finally:
        view.close()


def test_lucide_icon_button_keeps_its_native_action():
    events = []
    view = Renderer(on_action=events.append)
    try:
        view.push('root = IconButton("Open details", glyph, @ToAssistant("Continue now"))\n')
        view.push('glyph = Icon("ArrowRight")\n')
        button = next(descendants(view, widgets.Button))
        assert button.disabled
        view.end()
        assert next(descendants(view, widgets.Button)) is button
        assert button.description == "Open details"
        assert not button.disabled
        assert any(
            'data-lucide="arrow-right"' in item.value for item in descendants(view, widgets.HTML)
        )
        button.click()
        assert [event["humanFriendlyMessage"] for event in events] == ["Continue now"]
    finally:
        view.close()


def test_lucide_choice_icons_keep_native_form_values():
    view = Renderer()
    try:
        view.set_response(
            """root = Form("settings", Buttons([]), [FormControl("Mode", mode), FormControl("Sites", sites)])
mode = Chips("mode", "single", [fast, slow, unavailable], {}, "fast")
fast = ChipItem("fast", "Fast", Icon("Zap"))
slow = ChipItem("slow", "Slow")
unavailable = ChipItem("unavailable", "Unavailable", Icon("ban"), true)
sites = OptionCards("sites", "multiple", [local, remote], {}, ["local"])
local = OptionCard("local", "Local", "Nearby", Icon("MapPin"))
remote = OptionCard("remote", "Remote", "Elsewhere", Icon("globe"))"""
        )
        assert not view.runtime.frame.errors
        markup = "".join(item.value for item in descendants(view, widgets.HTML))
        for icon in ("zap", "ban", "map-pin", "globe"):
            assert f'data-lucide="{icon}"' in markup
        fast, slow, unavailable, local, remote = descendants(view, widgets.ToggleButton)
        assert fast.value and local.value and unavailable.disabled
        slow.value = True
        assert slow.value and not fast.value
        remote.value = True
        assert view.state["forms"]["settings"] == {"mode": "slow", "sites": ["local", "remote"]}
        local.value = False
        assert view.state["forms"]["settings"] == {"mode": "slow", "sites": ["remote"]}
    finally:
        view.close()


def test_streaming_mixed_scalar_children_keep_order():
    view = Renderer()
    try:
        view.push('root = Stack(["badge", null, [42, missing, false], TextContent("tail")])')
        content = [item.value for item in descendants(view.children[-1], widgets.HTML)]
        assert content[:-1] == ["badge", "42", "false"]
        assert "tail" in content[-1]
    finally:
        view.close()


_PIXEL = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="


@pytest.mark.parametrize(
    ("component", "prop", "values"),
    [
        ("TagBlock({})", "tags", ["A", None, "B"]),
        (
            "ImageGallery({})",
            "images",
            [{"src": _PIXEL, "alt": "A"}, None, {"src": _PIXEL, "alt": "B"}],
        ),
        ('Slider("score","discrete",0,10,1,{},"Scores")', "defaultValue", [1, None, 3]),
    ],
)
def test_nullable_lists_keep_streamed_sibling(component, prop, values):
    block = component.format(json.dumps(values))
    view = Renderer()
    try:
        view.push(f'root = Stack([block,TextContent("OK")])\nblock = {block}')
        for final in (False, True):
            if final:
                view.end()
            frame = view.runtime.frame
            assert not frame.errors
            assert frame.root.props["children"][0].props[prop] == values
            content = [item.value for item in descendants(view.children[-1], widgets.HTML)]
            assert "OK" in content[-1]
            if prop == "images":
                assert content[0].count("<img ") == 2
                assert content[0].index('alt="A"') < content[0].index('alt="B"')
            elif prop == "tags":
                assert content[0].count("openui-tag ") == 2
                assert content[0].index(">A<") < content[0].index(">B<")
            elif prop == "defaultValue":
                (slider,) = descendants(view, widgets.FloatRangeSlider)
                assert slider.value == (1, 3)
                if final:
                    slider.value = (1, 4)
                    assert view.state["fields"]["score"] == [1, 4]
                    assert next(descendants(view, widgets.FloatRangeSlider)).value == (1, 4)
                    assert not view.runtime.frame.errors
    finally:
        view.close()


def test_streaming_omits_unresolved_array_children_and_keeps_existing_models():
    view = Renderer()
    pending = 'class="openui-pending"'
    try:
        view.push("root = dashboard\n")
        assert any(pending in item.value for item in descendants(view, widgets.HTML))

        view.push(
            "dashboard = Stack([later, ready, table])\n"
            'ready = Button("Ready")\n'
            'table = Table([column, Col("Second", [2])])\n'
        )
        stack = view.children[-1]
        ready, table = stack.children
        assert isinstance(ready, widgets.Button)
        assert isinstance(table, widgets.HTML)
        assert "Second" in table.value
        assert all(pending not in item.value for item in descendants(view, widgets.HTML))

        view.push('later = Button("First")\ncolumn = Col("First", [1])\n')
        view.end()
        first, retained, retained_table = stack.children
        assert first.description == "First"
        assert retained is ready
        assert retained_table is table
        assert table.value.index("First") < table.value.index("Second")
    finally:
        view.close()


@pytest.mark.parametrize(
    ("panel", "item"), [(widgets.Tab, "TabItem"), (widgets.Accordion, "AccordionItem")]
)
def test_prepended_page_preserves_models_and_selection(panel, item):
    view = Renderer()
    try:
        kind = "Tabs" if panel is widgets.Tab else "Accordion"
        view.push(
            f"root = {kind}([first, page, page])\n"
            f'page = {item}("page", "Existing", [TextContent("Content")])\n'
        )
        navigation = next(descendants(view, panel))
        first_occurrence, second_occurrence = navigation.children
        assert first_occurrence.model_id != second_occurrence.model_id
        navigation.selected_index = 1

        view.push(f'first = {item}("first", "Prepended", [TextContent("First")])\n')
        view.end()
        assert next(descendants(view, panel)) is navigation
        assert navigation.children[1:] == (first_occurrence, second_occurrence)
        assert navigation.titles == ("Prepended", "Existing", "Existing")
        assert navigation.selected_index == 2
        assert navigation.children[navigation.selected_index] is second_occurrence
    finally:
        view.close()


def test_streaming_only_paints_new_or_changed_text_siblings(monkeypatch):
    painted = []
    original = render.render_component

    def count_text(view, path, node, form):
        if node.type == "TextContent":
            painted.append(node.component_id)
        return original(view, path, node, form)

    monkeypatch.setattr(render, "render_component", count_text)

    async def replay():
        view = Renderer(tools={"load": lambda: "Query result"})
        try:
            names = [f"text{i}" for i in range(25)]
            view.push(
                'root = Stack([input, stateHeading, queryHeading, ' + ", ".join(names) + '])\n'
                'input = Input("name", null, "text", null, $name)\n'
                'stateHeading = TextContent($name)\n'
                'queryHeading = TextContent(result)\n'
                'result = Query("load", {}, "Default")\n$name = "First"\n'
            )
            root = view.children[-1]
            entry, state_heading, query_heading = root.children
            first_model = None
            for i, name in enumerate(names):
                painted.clear()
                view.push(f'{name} = TextContent("Sibling {i}")\n')
                assert painted == [name]
                if first_model is None:
                    first_model = root.children[3].model_id
                assert root.children[3].model_id == first_model

            painted.clear()
            view.end()
            await view.wait_idle()
            assert painted == ["queryHeading"]
            assert root.children[2] is query_heading
            assert "Query result" in query_heading.value

            painted.clear()
            entry.value = "Edited"
            assert painted == ["stateHeading"]
            assert root.children[1] is state_heading
            assert "Edited" in state_heading.value
        finally:
            await view.aclose()

    asyncio.run(replay())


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


@pytest.mark.parametrize("structured", [True, False])
def test_mcp_session_runs_queries_and_surfaces_failed_mutations(structured):
    class Session:
        def __init__(self):
            self.cursors = []
            self.calls = []

        async def list_tools(self, cursor=None):
            self.cursors.append(cursor)
            name = "lookup" if cursor is None else "save"
            tool = SimpleNamespace(
                name=name,
                description=f"Notebook {name}",
                inputSchema={"type": "object", "properties": {"id": {"type": "number"}}},
            )
            return SimpleNamespace(tools=[tool], nextCursor="second" if cursor is None else None)

        async def call_tool(self, name, arguments):
            self.calls.append((name, arguments))
            if name == "lookup":
                return SimpleNamespace(
                    content=[SimpleNamespace(type="text", text='{"title": "Text result"}')],
                    structuredContent={"title": "Structured result"} if structured else None,
                    isError=False,
                )
            return SimpleNamespace(
                content=[
                    SimpleNamespace(type="text", text="Write rejected"),
                    SimpleNamespace(type="text", text="Try a different ID"),
                ],
                structuredContent={"ignored": True},
                isError=True,
            )

    async def scenario():
        session, events = Session(), []
        tools = await MCPTools.from_session(session)
        assert session.cursors == [None, "second"]
        assert tools.names() == ("lookup", "save")
        view = Renderer(tools=tools, on_action=events.append)
        try:
            assert view.tool_descriptions[0]["inputSchema"]["properties"] == {"id": {"type": "number"}}
            view.set_response(
                'root = Stack([TextContent(details.title), TextContent(saved.status), '
                'Button("Save", Action([@Run(saved), @ToAssistant("Saved")]))])\n'
                'details = Query("lookup", {id: 4}, {title: "Loading"})\n'
                'saved = Mutation("save", {id: 4})'
            )
            await view.wait_idle()
            content, status, save = view.children[-1].children
            assert ("Structured result" if structured else "Text result") in content.value
            assert session.calls == [("lookup", {"id": 4})]
            assert "idle" in status.value

            save.click()
            await view.wait_idle()
            assert "error" in status.value
            assert session.calls == [("lookup", {"id": 4}), ("save", {"id": 4})]
            [error] = view.runtime.frame.errors
            assert (error.source, error.code, error.tool_name) == (
                "mutation", "mcp-error", "save"
            )
            assert "Write rejected\nTry a different ID" in error.message
            assert events == []
        finally:
            await view.aclose()

    asyncio.run(scenario())


def test_query_error_keeps_content_and_can_retry_after_tool_registration():
    provider = CallableTools()
    errors = []
    view = Renderer(tools=provider, on_error=errors.append)
    try:
        view.set_response(
            "root = TextContent(report)\n"
            'report = Query("report", {refresh: $refresh}, "Default report")'
        )
        content = view.children[-1]
        assert "Default report" in content.value
        assert any("No tool named" in item.value for item in descendants(view, widgets.HTML))
        [(missing,)] = errors
        assert (missing.source, missing.code, missing.statement_id, missing.tool_name) == (
            "query",
            "tool-not-found",
            "report",
            "report",
        )
        retry = next(descendants(view, widgets.Button))
        assert retry.description == "Retry"

        provider.tools["report"] = lambda _: "Live report"
        retry.click()
        assert view.children[-1] is content
        assert "Live report" in content.value
        assert not list(descendants(view, widgets.Button))
        assert errors == [(missing,), ()]

        def fail(_args):
            raise ValueError("Service <offline>")

        provider.tools["report"] = fail

        async def refetch():
            view.runtime.start()
            view.runtime.set_state("$refresh", True)
            await view.wait_idle()

        asyncio.run(refetch())
        assert view.children[-1] is content
        assert "Live report" in content.value
        assert any("&lt;offline&gt;" in item.value for item in descendants(view, widgets.HTML))
    finally:
        view.close()


def test_render_failure_keeps_the_previous_content_and_reports_recovery(monkeypatch):
    errors = []
    view = Renderer(on_error=errors.append)
    try:
        view.set_response('root = Stack([TextContent("Last good content"), TextContent("Tail")])')
        content = view.children[-1].children[0]
        render_element = view._element

        def fail(node, path, form, **kwargs):
            if node.props.get("text") == "Broken":
                raise ValueError("Could not draw")
            return render_element(node, path, form, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(view, "_element", fail)
            view.set_response('root = Stack([TextContent("New content"), TextContent("Broken")])')
        assert view.children[-1].children[0] is content
        assert "Last good content" in content.value
        [(error,)] = errors
        assert error.code == "render-error"
        assert any("Could not draw" in item.value for item in descendants(view, widgets.HTML))

        view.set_response('root = Stack([TextContent("Recovered"), TextContent("Tail")])')
        assert "Recovered" in content.value
        assert errors[-1] == ()
        assert all("Could not draw" not in item.value for item in descendants(view, widgets.HTML))
    finally:
        view.close()


def test_chat_action_streams_new_answer_with_form_context_and_history():
    requests = []
    host_events = []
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
        chat = Chat(
            llm=LLM(model="fake", transport=httpx.MockTransport(handler)),
            tools=[status],
            on_action=host_events.append,
        )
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
            assert host_events == []
        finally:
            chat.close()

    asyncio.run(run())


def test_chat_dispatches_open_url_and_custom_actions_to_async_host(library):
    class Replay(LLM):
        async def stream(self, messages, *, system_prompt=None):
            yield """root = Stack([Form("share", [note, open, copy])])
note = Input("note", "Note")
open = Button("Open", @OpenUrl("https://example.test"))
copy = Button("Copy", @CopyToClipboard("hello"))"""

    async def run():
        events = []

        async def handle(event):
            await asyncio.sleep(0)
            events.append(event)

        chat = Chat(llm=Replay(), library=library, on_action=handle)
        try:
            answer = await chat.ask("Show host actions")
            next(descendants(answer, widgets.Text)).value = "Draft"
            open_button, copy_button = descendants(answer, widgets.Button)
            for button in (open_button, copy_button):
                button.click()
                await answer.wait_idle()
            assert [(event["type"], event["params"]) for event in events] == [
                ("open_url", {"url": "https://example.test"}),
                ("CopyToClipboard", {"text": "hello"}),
            ]
            assert all(event["formState"]["share"]["note"]["value"] == "Draft" for event in events)
            assert not any("<a " in item.value for item in descendants(chat, widgets.HTML))
            assert chat.answers == (answer,)
        finally:
            chat.close()

    asyncio.run(run())


def test_chat_default_open_url_displays_only_http_links():
    allowed = ["http://example.test", "https://example.test/?q=<report>&page=2"]
    rejected = [
        "javascript:alert(1)",
        "data:text/html,<b>Example</b>",
        "file:///tmp/report",
        "//example.test",
        "https://[",
    ]

    class Replay(LLM):
        async def stream(self, messages, *, system_prompt=None):
            buttons = ", ".join(
                f'Button("Open", @OpenUrl({json.dumps(url)}))' for url in rejected + allowed
            )
            yield f"root = Buttons([{buttons}])"

    async def run():
        chat = Chat(llm=Replay())
        try:
            answer = await chat.ask("Show links")
            buttons = list(descendants(answer, widgets.Button))
            assert len(buttons) == len(rejected) + len(allowed)
            for button in buttons[: len(rejected)]:
                button.click()
                await answer.wait_idle()
                assert not any("<a " in item.value for item in descendants(chat, widgets.HTML))
            for button, url in zip(buttons[len(rejected) :], allowed, strict=True):
                button.click()
                await answer.wait_idle()
                [link] = (item for item in descendants(chat, widgets.HTML) if "<a " in item.value)
                assert link.layout.display != "none"
                assert f'href="{escape(url)}"' in link.value
                assert 'target="_blank" rel="noopener noreferrer"' in link.value
            assert chat.answers == (answer,)
        finally:
            chat.close()

    asyncio.run(run())


def test_renderer_exposes_rejected_statements_from_response_and_patch():
    view = Renderer()
    try:
        view.set_response('bad = (\nroot = TextContent("Valid")')
        assert "Valid" in view.children[-1].value
        diagnostic, = view.diagnostics
        assert (diagnostic.line, diagnostic.statement) == (1, "bad = (")
        view.apply_patch('\n  bad = true ?\nroot = TextContent("Patched")')
        assert "Patched" in view.children[-1].value
        assert [(d.line, d.column, d.statement) for d in view.diagnostics] == [
            (2, 3, "bad = true ?"),
        ]
        view.set_response('root = TextContent("Fresh")')
        assert view.diagnostics == ()
    finally:
        view.close()


def test_form_labels_hints_errors_and_field_order():
    view = Renderer()
    try:
        view.set_response(
            'root = Form("profile", Buttons([Button("Save")]), [name, team])\n'
            'name = FormControl("Display name", Input("user", "", "text", {required: true}), '
            '"Use your full name")\n'
            'team = FormControl("Support team", Select("team", [SelectItem("Ops", "ops")]), '
            '"Choose one team")'
        )
        form = view.children[-1]
        name_group, team_group, actions = form.children
        name, = descendants(name_group, widgets.Text)
        team, = descendants(team_group, widgets.Dropdown)
        save, = descendants(actions, widgets.Button)
        assert name.description == "Display name Use your full name"
        assert name.tooltip == "Use your full name"
        assert team.description == "Support team Choose one team"
        assert team.tooltip == "Choose one team"
        assert all(widget.tabbable is None for widget in (name, team, save))
        assert not any(widget.disabled for widget in (name, team, save))

        save.click()
        error = view.runtime.field_errors["profile"]["user"]
        assert error in name.description
        assert name.tooltip.splitlines() == ["Use your full name", error]
        alert, = (
            item for item in descendants(name_group, widgets.HTML) if 'role="alert"' in item.value
        )
        assert error in alert.value
        assert alert.layout.display != "none"
        assert error not in team.description

        name.value = "Ada Lovelace"
        assert name.description == "Display name Use your full name"
        assert name.tooltip == "Use your full name"
        assert alert.layout.display == "none"
    finally:
        view.close()


def test_read_only_table_has_column_headers_and_escapes_data():
    view = Renderer()
    try:
        view.set_response('root = Table([Col("<Cost>", [1, 2]), Col("Name", ["<sample>"])])')
        result = ElementTree.fromstring(view.children[-1].value)
        headers = result.findall("./table/thead/tr/th")
        assert [(item.text, item.attrib.get("scope")) for item in headers] == [
            ("<Cost>", "col"), ("Name", "col"),
        ]
        rows = [[cell.text for cell in row] for row in result.findall("./table/tbody/tr")]
        assert rows == [["1", "<sample>"], ["2", None]]
    finally:
        view.close()


def test_table_with_widget_cells_preserves_clicks():
    events = []
    view = Renderer(on_action=events.append)
    try:
        view.set_response('root = Table([Col("Actions", [Button("Details")], "action")])')
        table = view.children[-1]
        assert isinstance(table, widgets.GridBox)
        button, = descendants(table, widgets.Button)
        button.click()
        assert events[0]["humanFriendlyMessage"] == "Details"
    finally:
        view.close()
