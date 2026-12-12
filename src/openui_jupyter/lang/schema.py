"""Ordered library signatures and the JSON Schema vocabulary used by OpenUI."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Schema = Mapping[str, Any]
BUILTINS = frozenset(
    "Count First Last Sum Avg Min Max Filter Sort Round Abs Floor Ceil Each".split()
)
ACTIONS = frozenset("Set Reset Run ToAssistant OpenUrl".split())
RESERVED = BUILTINS | ACTIONS | {"Action", "Query", "Mutation", "true", "false", "null"}
_IDENTIFIER = re.compile(r"[A-Z][A-Za-z0-9_]*\Z")
_BINDING = re.compile(r"\b([A-Za-z_][\w]*)\??\s*:\s*\$binding<")


def validate_name(name: str) -> None:
    if name in RESERVED or not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"Invalid or reserved library name: {name}")


_JSON_TYPES = {"array", "boolean", "integer", "null", "number", "object", "string"}


def _validate_schema(schema: Schema, path: str) -> None:
    """Check the schema shapes consumed by the parser before registering a signature."""
    if not isinstance(schema, Mapping):
        raise ValueError(f"{path} must be a schema object")
    if "type" in schema:
        kind = schema["type"]
        types = kind if isinstance(kind, list) else [kind]
        if not types or any(not isinstance(t, str) or t not in _JSON_TYPES for t in types):
            raise ValueError(f"{path} has invalid type {kind!r}")
    properties = schema.get("properties", {})
    if not isinstance(properties, Mapping):
        raise ValueError(f"{path}.properties must be an object")
    for name, prop in properties.items():
        if not isinstance(name, str):
            raise ValueError(f"{path} property names must be strings")
        _validate_schema(prop, f"{path}.{name}")
    required = schema.get("required", [])
    if not isinstance(required, list) or any(not isinstance(k, str) for k in required):
        raise ValueError(f"{path}.required must be a list of property names")
    if len(set(required)) != len(required):
        raise ValueError(f"{path}.required must name distinct properties")
    if "items" in schema:
        _validate_schema(schema["items"], f"{path}.items")
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        _validate_schema(schema["additionalProperties"], f"{path}.additionalProperties")
    for key in ("anyOf", "oneOf", "enum"):
        if key in schema:
            options = schema[key]
            if not isinstance(options, list) or not options:
                raise ValueError(f"{path}.{key} must be a nonempty list")
            if key != "enum":
                for index, option in enumerate(options):
                    _validate_schema(option, f"{path}.{key}[{index}]")
    if "$ref" in schema and not isinstance(schema["$ref"], str):
        raise ValueError(f"{path} requires a string reference")
    if "default" in schema and not matches_type(schema["default"], schema.get("type")):
        raise ValueError(f"{path} default does not match its type")


@dataclass(frozen=True)
class Parameter:
    name: str
    schema: Schema
    required: bool

    @property
    def has_default(self) -> bool:
        return "default" in self.schema


@dataclass(frozen=True)
class Signature:
    params: tuple[Parameter, ...]
    returns: Schema | None = None
    bindable: frozenset[str] = frozenset()
    text: str = ""
    description: str = ""
    group: str = ""

    @classmethod
    def from_schema(
        cls,
        schema: Schema,
        *,
        returns: Schema | None = None,
        signature: str = "",
        description: str = "",
        group: str = "",
    ) -> Signature:
        _validate_schema(schema, "params")
        if schema.get("type", "object") != "object":
            raise ValueError("Parameter schema must describe an object")
        if returns is not None:
            _validate_schema(returns, "returns")
        required = set(schema.get("required", ()))
        if unknown := required.difference(schema.get("properties", {})):
            raise ValueError(f"Unknown required parameters: {sorted(unknown)}")
        params = tuple(
            Parameter(name, prop, name in required and "default" not in prop)
            for name, prop in schema.get("properties", {}).items()
        )
        return cls(
            params, returns, frozenset(_BINDING.findall(signature)), signature, description, group
        )

    def hint(self, name: str) -> str:
        args = ", ".join(p.name + ("*" if p.required else "") for p in self.params)
        return f"Signature: {name}({args}). * marks required"


@dataclass(frozen=True)
class LibrarySpec:
    """A LibrarySpec decoded from JSON with positional parameter order intact."""

    components: Mapping[str, Signature]
    functions: Mapping[str, Signature]
    actions: Mapping[str, Signature]
    definitions: Mapping[str, Schema]
    root: str | None = None
    id: str | None = None
    version: str | None = None
    component_groups: tuple[Schema, ...] = ()
    prompt_options: Schema = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> LibrarySpec:
        """Read a LibrarySpec JSON file."""
        return cls.from_json(Path(path).read_text(encoding="utf-8"))

    @classmethod
    def from_json(cls, source: str) -> LibrarySpec:
        """Decode a LibrarySpec JSON document."""
        return cls.from_dict(json.loads(source))

    @classmethod
    def from_dict(cls, spec: Schema) -> LibrarySpec:
        """Load an already decoded LibrarySpec mapping."""
        schema = spec["schema"]
        definitions = schema.get("$defs", {})
        metadata = spec.get("components", {})
        groups = tuple(spec.get("componentGroups", ()))
        group_names = {name: group["name"] for group in groups for name in group["components"]}
        components = {}
        for name, prop in schema.get("properties", {}).items():
            definition = definitions.get(ref_name(prop), definitions.get(name, prop))
            item = metadata.get(name, {})
            components[name] = Signature.from_schema(
                definition,
                signature=item.get("signature", ""),
                description=item.get("description", ""),
                group=group_names.get(name, ""),
            )
        functions = {
            name: Signature.from_schema(
                item["params"],
                returns=item.get("returns"),
                signature=spec.get("functions", {}).get(name, {}).get("signature", ""),
                description=spec.get("functions", {})
                .get(name, {})
                .get("description", item.get("description", "")),
            )
            for name, item in schema.get("functions", {}).items()
        }
        actions = {
            name: Signature.from_schema(
                item["params"],
                signature=spec.get("actions", {}).get(name, {}).get("signature", ""),
                description=spec.get("actions", {})
                .get(name, {})
                .get("description", item.get("description", "")),
            )
            for name, item in schema.get("actions", {}).items()
        }
        all_names = [*components, *functions, *actions]
        if len(set(all_names)) != len(all_names):
            raise ValueError("Component, function and action names must be distinct")
        for name in all_names:
            validate_name(name)
        root = spec.get("root")
        if root is not None and root not in components:
            raise ValueError(f"The library root {root!r} is not a component")
        return cls(
            components,
            functions,
            actions,
            definitions,
            root,
            spec.get("id"),
            spec.get("version"),
            groups,
            spec.get("promptOptions", {}),
        )

    def slot(self, schema: Schema) -> str | None:
        """Identify component and action slots by their named references."""
        if options := alternatives(schema):
            kinds = {self.slot(option) for option in options}
            return kinds.pop() if len(kinds) == 1 else None
        name = ref_name(schema)
        if name in self.components:
            return "component"
        if name in self.actions or name in ("ActionExpression", "OpenUrl", "ToAssistant"):
            return "action"
        return None

    def data_schema(self, schema: Schema) -> Schema:
        """Resolve a data definition while leaving component and action refs intact."""
        seen = set()
        while (name := ref_name(schema)) and not self.slot(schema) and name not in seen:
            seen.add(name)
            schema = self.definitions.get(name, {})
        return schema


def ref_name(schema: Schema) -> str | None:
    ref = schema.get("$ref", "")
    if ref.startswith("#/$defs/"):
        return ref.removeprefix("#/$defs/").replace("~1", "/").replace("~0", "~")
    return None


def alternatives(schema: Schema) -> list[Schema]:
    return schema.get("anyOf", schema.get("oneOf", []))


def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    return ""


def matches_type(value: Any, expected: str | list[str] | None) -> bool:
    if expected is None:
        return True
    choices = [expected] if isinstance(expected, str) else expected
    actual = json_type(value)
    return actual in choices or ("integer" in choices and actual == "number" and value % 1 == 0)


def json_equal(left: Any, right: Any) -> bool:
    """JSON equality keeps booleans distinct from numbers."""
    if json_type(left) != json_type(right):
        return False
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(json_equal, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(v, right[k]) for k, v in left.items())
    return left == right


def scalar_matches(value: Any, schema: Schema, *, final: bool) -> bool:
    if not matches_type(value, schema.get("type")):
        return False
    if final and "enum" in schema and not any(json_equal(value, x) for x in schema["enum"]):
        return False
    if final and "const" in schema and not json_equal(value, schema["const"]):
        return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return False
        for key, compare in (
            ("minimum", float.__ge__),
            ("maximum", float.__le__),
            ("exclusiveMinimum", float.__gt__),
            ("exclusiveMaximum", float.__lt__),
        ):
            if key in schema and not compare(float(value), schema[key]):
                return False
        if (multiple := schema.get("multipleOf")) and not math.isclose(
            value / multiple, round(value / multiple), abs_tol=1e-10, rel_tol=0
        ):
            return False
    if isinstance(value, (str, list, dict)):
        prefix = {str: "Length", list: "Items", dict: "Properties"}.get(type(value), "")
        if len(value) < schema.get("min" + prefix, 0):
            return False
        if len(value) > schema.get("max" + prefix, math.inf):
            return False
    if isinstance(value, str) and (pattern := schema.get("pattern")):
        return re.search(pattern, value) is not None
    return True
