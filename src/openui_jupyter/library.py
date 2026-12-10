"""LibrarySpec and model instructions for the notebook components."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from functools import lru_cache
from importlib.resources import files
from typing import Any

from .lang import LibrarySpec


@lru_cache(maxsize=1)
def _data() -> dict[str, Any]:
    resource = files("openui_jupyter").joinpath("data", "openui-library.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def library_spec() -> LibrarySpec:
    """Load the bundled OpenUI component signatures and schemas."""
    return LibrarySpec.from_dict(deepcopy(_data()))


def _signature(metadata: Mapping[str, str], prefix: str = "") -> str:
    line = prefix + metadata["signature"]
    if description := metadata.get("description"):
        line += f" — {description}"
    return line


def _component_signatures(spec: Mapping[str, Any]) -> str:
    components = spec["components"]
    remaining = dict(components)
    lines = [
        "## Component Signatures",
        "",
        "Arguments marked with ? are optional. Prefer statement references for subcomponents.",
        "Props marked `$binding<type>` accept a `$variable` for two-way binding.",
        "Props marked `ActionExpression` accept one action step or an Action([...]) plan.",
    ]
    for group in spec["componentGroups"]:
        lines.extend(("", "### " + group["name"]))
        for name in group["components"]:
            if metadata := remaining.pop(name, None):
                lines.append(_signature(metadata))
        lines.extend(group.get("notes", ()))
    if remaining:
        lines.extend(("", "### Other"))
        lines.extend(_signature(item) for item in remaining.values())
    return "\n".join(lines)


def _schema_type(schema: Mapping[str, Any]) -> str:
    if "enum" in schema:
        return " | ".join(json.dumps(value, ensure_ascii=False) for value in schema["enum"])
    if schema.get("type") == "object":
        required = schema.get("required", ())
        fields = [
            f"{name}{'' if name in required else '?'}: {_schema_type(value)}"
            for name, value in schema.get("properties", {}).items()
        ]
        return "{" + ", ".join(fields) + "}" if fields else "object"
    if schema.get("type") == "array":
        return f"{_schema_type(schema.get('items', {}))}[]"
    return {"integer": "number"}.get(schema.get("type"), schema.get("type", "any"))


def _schema_default(schema: Mapping[str, Any]) -> Any:
    if "default" in schema:
        return schema["default"]
    kind = schema.get("type")
    if kind == "object":
        return {
            name: _schema_default(value) for name, value in schema.get("properties", {}).items()
        }
    return {"array": [], "string": "", "integer": 0, "number": 0, "boolean": False}.get(kind)


def _tool_signatures(tools: Sequence[str | Mapping[str, Any]]) -> str:
    lines = ["## Available Tools", "", "Use these exact tool names in Query and Mutation."]
    defaults = []
    for tool in tools:
        if isinstance(tool, str):
            lines.append(f"- {tool}")
            continue
        name = tool["name"]
        schema = tool.get("inputSchema", {})
        required = schema.get("required", ())
        args = ", ".join(
            f"{key}{'' if key in required else '?'}: {_schema_type(value)}"
            for key, value in schema.get("properties", {}).items()
        )
        result = tool.get("outputSchema")
        line = f"- {name}({args})"
        if result is not None:
            line += f" → {_schema_type(result)}"
            defaults.append(
                f"- {name}: `{json.dumps(_schema_default(result), ensure_ascii=False)}`"
            )
        if description := tool.get("description"):
            line += f"\n  {description}"
        lines.append(line)
    if defaults:
        lines.extend(("", "### Default values for Query results", "", *defaults))
    return "\n".join(lines)


def prompt(
    *,
    tools: Sequence[str | Mapping[str, Any]] = (),
    tool_calls: bool | None = None,
    bindings: bool = True,
    builtin_functions: bool = True,
    edit_mode: bool = False,
    inline_mode: bool = False,
    preamble: str | None = None,
    examples: Sequence[str] | None = None,
    additional_rules: Sequence[str] = (),
) -> str:
    """Build an OpenUI system prompt from the bundled signatures and upstream examples.

    Tools may be names or descriptors containing name, description, inputSchema
    and outputSchema. Query and Mutation instructions are enabled when tools
    are supplied, unless tool_calls is set explicitly.
    """
    spec = _data()
    root = spec["root"]
    options = spec["promptOptions"]
    tool_calls = bool(tools) if tool_calls is None else tool_calls
    if preamble is None:
        preamble = (
            "Respond with prose and use fenced openui code blocks for interactive UI."
            if inline_mode
            else "Respond using OpenUI Lang. Return only the OpenUI program."
        )
    sections = [
        preamble,
        f"""## Syntax Rules

1. Write one statement per line using `identifier = expression`.
2. Define `root = {root}(...)` on the first line.
3. Expressions include strings, numbers, booleans, null, arrays, objects and component calls.
4. Use references to other statements. Every UI statement must be reachable from root.
5. Pass arguments positionally. Omit trailing optional arguments and use null to skip an intermediate optional argument.
6. Use double-quoted strings with backslash escapes.
7. Use dot and index access, arithmetic, comparisons, &&, ||, ! and `condition ? yes : no`.
   Dot access on an array extracts the named field from each row.""",
    ]
    if bindings:
        sections[-1] += (
            "\n8. Declare mutable state with `$name = defaultValue`. Bind it through "
            "`$binding` props. Undeclared state begins as null."
        )
    sections.append(_component_signatures(spec))
    if builtin_functions:
        functions = "\n".join(_signature(item, "@") for item in spec["builtinFunctions"].values())
        sections.append(
            "## Built-in Functions\n\n"
            + functions
            + '\n\nInline the @Each template. Example: `@Each(rows, "item", TextContent(item.title))`.'
        )

    if tool_calls:
        sections.append("""## Query and Mutation

- Fetch live data with `data = Query("read_tool", {filter: $filter}, {rows: []}, refreshSeconds?)`.
- Query defaults render before results arrive. Queries refresh when argument dependencies change.
- Connect every visible filter to the relevant Query arguments.
- Declare writes with `result = Mutation("write_tool", {name: $name})`.
- Run a query or mutation from an action with `@Run(result)`. A failed mutation halts the plan.
- Use regular identifiers for queries and mutations. Use their results to drive the UI.
- Use the declared tools for reads and writes.""")
    actions = [
        _signature(item, "- @")
        for name, item in spec["builtinActions"].items()
        if (name != "Run" or tool_calls) and (name not in {"Set", "Reset"} or bindings)
    ]
    sections.append(
        '## Action — Button Behavior\n\nPass `@ToAssistant("Show details")` or a plan such as '
        '`Action([@Set($open, true), @ToAssistant("Show details")])`. Steps execute in order. '
        "A Button with no action sends its label to the assistant.\n\n" + "\n".join(actions)
    )
    if tools and tool_calls:
        sections.append(_tool_signatures(tools))

    sections.append("""## Streaming Rules

- Start with root and its main layout. Define its child references progressively in visual order.
- Keep large arrays, form controls and chart series in their own statements so they can appear incrementally.
- Form takes a Buttons reference as its second argument and FormControl references as its third.
- Check that every reference resolves, and keep names stable when updating an existing UI.""")
    if examples is None:
        examples = options["examples"]
        if tool_calls:
            examples = [*examples, *options.get("toolExamples", ())]
    if examples:
        sections.append("## Examples\n\n" + "\n\n".join(examples))
    if edit_mode:
        sections.append(
            "## Edit Mode\n\nReturn only updated or new statements. Use `name = null` "
            "to delete a statement. Keep identifiers for unchanged parts of the program."
        )
    if inline_mode:
        sections.append(
            "## Inline Mode\n\nPut each OpenUI program in its own `openui` fenced block. "
            "Place prose outside the block."
        )
    rules = "\n".join(f"- {rule}" for rule in (*options["additionalRules"], *additional_rules))
    sections.append("## Library Guidelines\n\n" + rules)
    return "\n\n".join(sections)
