"""Replay OpenUI interaction fixtures using the same runtime as native renderers."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from .evaluation import Function
from .model import Action, ActionStep, Element, Program
from .runtime import Field, Runtime
from .schema import LibrarySpec
from .tools import CallableTools
from .values import string


@dataclass(frozen=True)
class InteractionResult:
    events: list[dict[str, Any]]
    state: dict[str, Any]
    tool_calls: list[dict[str, Any]]


def _walk(value: Any, form: str | None = None) -> Iterator[tuple[Element, str | None]]:
    if isinstance(value, Element):
        yield value, form
        if value.type == "Form":
            yield from _walk(value.props.get("children"), string(value.props.get("name")))
        else:
            for prop in value.props.values():
                yield from _walk(prop, form)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item, form)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk(item, form)


def _field(element: Element) -> Field:
    props = element.props
    return Field(
        string(props.get("name")), element.type.lower(), props.get("value"), props.get("rules")
    )


def _locate(
    tree: list[tuple[Element, str | None]], name: str, types: tuple[str, ...]
) -> tuple[Element, str | None]:
    for element, form in tree:
        if element.type in types and name in (element.component_id, element.statement_id):
            return element, form
    raise ValueError(f"No rendered {' or '.join(types)} named {name!r}")


async def replay_async(
    program: Program | str,
    library: LibrarySpec,
    interactions: Sequence[Mapping[str, Any]],
    *,
    functions: Mapping[str, Function] | None = None,
    state: Mapping[str, Any] | None = None,
) -> InteractionResult:
    """Replay the fixture library's Input, Select, Form and Button interactions."""
    events: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    provider = CallableTools()
    runtime = Runtime(
        library,
        functions=functions,
        state=state,
        tools=provider,
        on_event=events.append,
    )

    def register(step: Mapping[str, Any]) -> None:
        name, result = step["tool"], step["result"]

        async def tool(args: dict[str, Any]) -> Any:
            calls.append({"tool": name, "args": deepcopy(args)})
            return deepcopy(result)

        provider.tools[name] = tool

    index = 0
    while index < len(interactions) and "tool" in interactions[index]:
        register(interactions[index])
        index += 1

    runtime.load(program)
    runtime.start()
    try:
        await runtime.wait_idle()
        for step in interactions[index:]:
            if "tool" in step:
                register(step)
                continue
            assert runtime.frame is not None
            tree = list(_walk(runtime.frame.root))
            if "type" in step:
                name, value = step["type"]
                element, form = _locate(tree, name, ("Input", "Select"))
                runtime.write_field(_field(element), value, form=form)
            elif "click" in step:
                element, form = _locate(tree, step["click"], ("Button",))
                action = element.props.get("action", element.props.get("share"))
                if action is None:
                    action = Action((ActionStep("ToAssistant", (element.props["label"],)),))
                fields = [
                    _field(node)
                    for node, scope in tree
                    if scope == form and node.type in ("Input", "Select")
                ]
                await runtime.dispatch(action, form=form, fields=fields)
            else:
                raise ValueError(f"Unknown OpenUI interaction {step!r}")
            await runtime.wait_idle()
        return InteractionResult(events, runtime.state, calls)
    finally:
        await runtime.aclose()


def replay(
    program: Program | str,
    library: LibrarySpec,
    interactions: Sequence[Mapping[str, Any]],
    *,
    functions: Mapping[str, Function] | None = None,
    state: Mapping[str, Any] | None = None,
) -> InteractionResult:
    """Synchronous entry point for a fixture runner that owns its event loop."""
    return asyncio.run(
        replay_async(program, library, interactions, functions=functions, state=state)
    )
