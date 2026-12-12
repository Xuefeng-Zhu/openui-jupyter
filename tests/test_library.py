"""Extend the renderer and model prompt with the same Python library."""

import asyncio
from dataclasses import replace

import ipywidgets as widgets
import pytest

from openui_jupyter import Library, library_spec, prompt
from openui_jupyter.chat import Chat
from openui_jupyter.lang import Action, ActionStep, Binding
from openui_jupyter.lang.schema import Signature
from openui_jupyter.llm import LLM
from openui_jupyter.render import Renderer

TEXT = {"type": "string"}
TEXT_PARAMS = {"type": "object", "properties": {"text": TEXT}, "required": ["text"]}
SOURCE = """$draft = "hello"
root = NotebookField($draft, title, @Remember("draft"))
title = TextContent(@Uppercase("note"))
"""


@pytest.fixture
def author_library():
    library = Library()

    @library.component(
        "NotebookField",
        params={
            "type": "object",
            "properties": {
                "value": TEXT,
                "header": {"$ref": "#/$defs/TextContent"},
                "action": {"$ref": "#/$defs/ActionExpression"},
            },
            "required": ["value", "header", "action"],
        },
        signature="NotebookField(value: $binding<string>, header: TextContent, action: ActionExpression)",
        description="Edit a notebook draft.",
        group="Notebook controls",
    )
    def field(ctx, props):
        entry = ctx.widget(widgets.Text, key="input")
        entry.value = ctx.read(props["value"]) or ""
        entry.disabled = not ctx.final
        if isinstance(props["value"], Binding):
            ctx.bind(entry, props["value"])
        save = ctx.widget(widgets.Button, key="save", description="Remember")
        ctx.on_click(save, props["action"])
        box = ctx.widget(widgets.VBox)
        box.children = (*ctx.children("header"), entry, save)
        return box

    @library.function("Uppercase", params=TEXT_PARAMS, returns=TEXT, description="Uppercase text.")
    def uppercase(args):
        return args["text"].upper()

    library.action("Remember", params=TEXT_PARAMS, description="Save a draft.")
    return library


def test_custom_factory_children_binding_and_action(author_library):
    events = []
    view = Renderer(author_library, on_action=events.append)
    try:
        main, title = SOURCE.rsplit("title =", 1)
        view.push(main)
        box = view.children[-1]
        entry, save = box.children
        assert entry.value == "hello"
        assert entry.disabled and save.disabled
        save.click()
        assert events == []

        view.push("title =" + title)
        header, same_entry, same_save = box.children
        assert "NOTE" in header.value
        assert same_entry.model_id == entry.model_id
        assert same_save.model_id == save.model_id
        view.end()

        entry.value = "edited"
        assert view.state["$draft"] == "edited"
        view.runtime.set_state("$draft", "kernel")
        assert entry.value == "kernel"
        save.click()
        assert events[0]["type"] == "Remember"
        assert events[0]["params"] == {"text": "draft"}
        assert events[0]["formState"]["$draft"] == "kernel"
    finally:
        view.close()


def test_nested_factory_slots_share_form_scope_and_validate_custom_fields():
    library = Library()
    events = []

    @library.component(
        "Shell",
        params={"type": "object", "properties": {
            "content": {"type": "object", "properties": {
                "buttons": {"type": "array", "items": {"$ref": "#/$defs/Button"}},
            }},
            "value": TEXT,
        }},
        signature="Shell(content: object, value: $binding<string>)",
    )
    def shell(ctx, props):
        assert ctx.form == "profile"
        field = ctx.widget(widgets.Text, key="field")
        field.value = ctx.read(props["value"])
        ctx.bind(field, props["value"], rules={"required": True})
        box = ctx.widget(widgets.VBox)
        box.children = (field, *ctx.children("content.buttons.0"))
        return box

    view = Renderer(library, on_action=events.append)
    try:
        view.set_response(
            'root = Form("profile", Buttons([]), [Shell({buttons: [Button("Submit")]}, $name)])\n'
            '$name = ""'
        )
        box = view.children[-1].children[0]
        field, button = box.children
        button.click()
        assert not events
        assert view.runtime.field_errors["profile"] == {"name": "This field is required"}
        field.value = "River"
        assert box.children == (field, button)
        button.click()
        assert events[0]["formState"] == {
            "profile": {"name": {"value": "River", "componentType": "Shell"}}
        }
    finally:
        view.close()


def test_memoized_factory_reuses_widgets_and_keeps_binding_and_click_callbacks():
    library = Library()
    painted, events = [], []

    @library.component(
        "Meter", params={"type": "object", "properties": {"value": TEXT}},
        signature="Meter(value: $binding<string>)", memoize=True,
    )
    def meter(ctx, props):
        value = ctx.read(props["value"])
        painted.append(value)
        field = ctx.widget(widgets.Text, key="field")
        field.value = value
        field.disabled = not ctx.final
        if isinstance(props["value"], Binding):
            ctx.bind(field, props["value"])
        button = ctx.widget(widgets.Button, key="button", description="Send")
        ctx.on_click(button, Action((ActionStep("ToAssistant", (value,)),)))
        box = ctx.widget(widgets.VBox)
        box.children = (field, button)
        return box

    view = Renderer(library, on_action=events.append)
    try:
        names = [f"fixed{i}" for i in range(100)]
        source = 'root = Stack([' + ", ".join([*names, "bound", "tail"]) + '])\n'
        source += 'bound = Meter($value)\n$value = "before"\n'
        source += "".join(f'{name} = Meter("{name}")\n' for name in names)
        view.push(source + 'tail = TextContent("')
        first, bound = view.children[-1].children[0], view.children[-1].children[-2]
        painted.clear()
        for _ in range(25):
            view.push("x")
        assert painted == []
        view.end()
        field, button = bound.children
        assert not field.disabled and not button.disabled
        painted.clear()
        view.apply_patch('tail = TextContent("Patched")')
        assert painted == []
        assert view.children[-1].children[0] is first
        assert view.children[-1].children[-2] is bound
        button.click()
        assert events[-1]["humanFriendlyMessage"] == "before"
        field.value = "after"
        assert painted == ["after"]
        assert view.runtime.state["$value"] == "after"
        assert bound.children == (field, button)
        button.click()
        assert events[-1]["humanFriendlyMessage"] == "after"
    finally:
        view.close()


def test_memoized_subtree_distinguishes_boolean_and_numeric_props():
    library = Library()

    @library.component(
        "KindLabel", params={"type": "object", "properties": {"value": {}}}, memoize=True,
    )
    def label(ctx, props):
        widget = ctx.widget(widgets.Label)
        widget.value = type(props["value"]).__name__
        return widget

    view = Renderer(library)
    try:
        view.set_response('root = Stack([Card([KindLabel($value)])])\n$value = 1')
        widget = view.children[-1].children[0].children[0]
        assert widget.value == "int"
        view.runtime.set_state("$value", True)
        assert view.children[-1].children[0].children[0] is widget
        assert widget.value == "bool"
    finally:
        view.close()


def test_failed_factory_keeps_its_last_widget_while_siblings_advance():
    library = Library()
    failed_widgets = []

    @library.component("Sometimes", params=TEXT_PARAMS)
    def sometimes(ctx, props):
        box = ctx.widget(widgets.VBox)
        if props["text"] == "Broken":
            box.layout.width = "200px"
            replacement = ctx.widget(widgets.HTML, key="content", value="Unfinished")
            failed_widgets.append(replacement)
            box.children = (replacement,)
            raise ValueError("Could not draw")
        box.layout.width = "100px"
        button = ctx.widget(widgets.Button, key="content")
        button.description = props["text"]
        ctx.on_click(button, Action((ActionStep("ToAssistant", (props["text"],)),)))
        box.children = (button,)
        return box

    errors = []
    events = []
    view = Renderer(library, on_error=errors.append, on_action=events.append)
    try:
        view.set_response(
            'root = Stack([healthy, unstable])\n'
            'healthy = TextContent("Before")\nunstable = Sometimes("Last good")'
        )
        healthy, unstable = view.children[-1].children
        [button] = unstable.children
        view.apply_patch('healthy = TextContent("After")\nunstable = Sometimes("Broken")')
        assert view.children[-1].children == (healthy, unstable)
        assert "After" in healthy.value
        assert unstable.children == (button,)
        assert unstable.layout.width == "100px"
        assert failed_widgets[0].comm is None
        [(error,)] = errors
        assert error.code == "render-error"
        assert (error.statement_id, error.component, error.component_id) == (
            "unstable", "Sometimes", "unstable"
        )
        assert "Could not draw" in error.message
        button.click()
        assert [event["humanFriendlyMessage"] for event in events] == ["Last good"]

        view.apply_patch('unstable = Sometimes("Recovered")')
        assert view.children[-1].children == (healthy, unstable)
        assert unstable.children == (button,)
        assert button.description == "Recovered"
        assert errors[-1] == ()
        assert not view.runtime.frame.errors
    finally:
        view.close()


def test_active_library_in_render_edit_and_chat_prompts(author_library):
    def check(system):
        assert "### Notebook controls" in system
        assert "NotebookField(value: $binding<string>" in system
        assert "Edit a notebook draft." in system
        assert "@Uppercase(text: string) → string" in system
        assert "@Remember(text: string)" in system
        assert "Stack(" in system

    class OfflineLLM(LLM):
        async def stream(self, messages, *, system_prompt=None):
            check(system_prompt)
            if "## Edit Mode" in system_prompt:
                yield 'title = TextContent("Changed")'
            else:
                yield SOURCE

    async def run():
        llm = OfflineLLM()
        view = Renderer(author_library)
        chat = Chat(library=author_library, llm=llm)
        try:
            await llm.render(view, "Show a draft")
            await llm.edit(view, "Change title")
            assert "Changed" in view.children[-1].children[0].value
            answer = await chat.ask("Show a draft")
            assert answer.children[-1].children[1].value == "hello"
        finally:
            await view.aclose()
            chat.close()

    check(prompt(library=author_library))
    asyncio.run(run())


def test_schema_only_renderer_falls_back_and_prompts_from_spec():
    base = library_spec()
    spec = replace(
        base,
        components={
            **base.components,
            "SchemaOnly": Signature.from_schema(TEXT_PARAMS),
        },
    )
    view = Renderer(spec)
    try:
        view.set_response('root = SchemaOnly("Still visible")')
        assert "Still visible" in view.children[-1].value
        assert "SchemaOnly(text: string)" in prompt(library=view.library)
    finally:
        view.close()


def test_library_rejects_duplicate_and_reserved_names():
    library = Library()
    with pytest.raises(ValueError, match="already registered"):
        library.action("Stack", params=TEXT_PARAMS)
    with pytest.raises(ValueError, match="reserved"):
        library.action("Set", params=TEXT_PARAMS)


@pytest.mark.parametrize("name", ["inventorySlot", "_Inventory"])
def test_component_rejects_invalid_names(name):
    with pytest.raises(ValueError, match=name):
        Library().component(name, params=TEXT_PARAMS)(lambda ctx, props: widgets.Label())


@pytest.mark.parametrize("params", [
    [],
    {"type": "array"},
    {"properties": []},
    {"properties": {"qty": {"type": "nonsense"}}},
    {"properties": {"qty": {"type": "integer", "default": "one"}}},
    {"properties": {"qty": {"anyOf": [TEXT, {"items": 42}]}}},
    {"properties": {"qty": TEXT}, "required": "qty"},
    {"properties": {"qty": TEXT}, "required": ["missing"]},
])
def test_invalid_schemas_do_not_register(params):
    library = Library()
    with pytest.raises(ValueError):
        library.component("InventorySlot", params=params)(lambda ctx, props: widgets.Label())
    with pytest.raises(ValueError):
        library.action("Record", params=params)
    assert "InventorySlot" not in library.spec.components
    assert "Record" not in library.spec.actions


def test_invalid_function_return_schema_does_not_register():
    library = Library()
    with pytest.raises(ValueError, match="returns"):
        library.function("Quantity", params=TEXT_PARAMS, returns={"type": "nonsense"})(len)
    assert "Quantity" not in library.spec.functions


def test_component_signature_and_default():
    library = Library()

    @library.component("InventorySlot", params={
        "type": "object",
        "properties": {"item": TEXT, "quantity": {"type": "integer", "default": 1}},
        "required": ["item"],
    })
    def inventory(ctx, props):
        label = ctx.widget(widgets.Label)
        label.value = f"{props['item']} x{props['quantity']}"
        return label

    assert "InventorySlot(item: string, quantity?: number)" in prompt(library=library)
    view = Renderer(library)
    try:
        view.set_response('root = InventorySlot("Kit")')
        slot = view.children[-1]
        assert slot.value == "Kit x1"
        view.apply_patch('root = InventorySlot("Kit", 3)')
        assert view.children[-1] is slot
        assert slot.value == "Kit x3"
        assert not view.runtime.frame.errors
    finally:
        view.close()


@pytest.mark.parametrize("root", ['TextContent("Last good")', 'Stack([TextContent("Last good")])'])
def test_failed_root_replacement_preserves_subtree_until_repair(root):
    library = Library()
    attempts = []

    @library.component("Broken", params={"type": "object"})
    def broken(ctx, props):
        attempts.append(ctx.widget(widgets.Label, value="Incomplete"))
        raise ValueError("Cannot draw")

    errors = []
    view = Renderer(library, on_error=errors.append)
    try:
        view.set_response(f"root = {root}")
        previous = view.children[-1]
        leaf = previous.children[0] if isinstance(previous, widgets.Box) else previous
        for _ in range(2):
            view.apply_patch("root = Broken()")
            assert view.children[-1] is previous
            assert leaf.comm is not None and "Last good" in leaf.value
            assert attempts[-1].comm is None
            assert errors == [view.runtime.frame.errors]
        assert len(attempts) == 2
        [(error,)] = errors
        assert error.code == "render-error" and error.component == "Broken"
        assert "Cannot draw" in error.message

        view.apply_patch('root = TextContent("Recovered")')
        assert "Recovered" in view.children[-1].value
        assert not view.runtime.frame.errors
        assert errors == [(error,), ()]
    finally:
        view.close()


def test_missing_library_reports_final_error_and_clean_setup_renders(monkeypatch, tmp_path):
    from openui_jupyter import library

    errors = []
    with monkeypatch.context() as patch:
        patch.setattr(library, "_data", library._data.__wrapped__)
        patch.setattr(library, "files", lambda package: tmp_path)
        view = Renderer(on_error=errors.append)
        try:
            view.set_response('root = TextContent("Hello")')
            assert view.runtime.frame.program.final
            assert errors == [view.runtime.frame.errors]
            [(error,)] = errors
            assert "openui-library.json" in error.message
            assert "FileNotFoundError" in error.message
            assert "openui-library.json" in view.children[0].children[0].value
        finally:
            view.close()

    errors.clear()
    view = Renderer(on_error=errors.append)
    try:
        view.set_response('root = TextContent("Hello")')
        assert "Hello" in view.children[-1].value
        assert not view.runtime.frame.errors
        assert not errors
    finally:
        view.close()
