"""Expose Python functions and opt-in notebook DataFrames as OpenUI tools."""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from typing import TYPE_CHECKING, Any, get_args, get_origin

from .lang.tools import CallableTools, ToolCallError, ToolProvider

if TYPE_CHECKING:
    from mcp import ClientSession

PythonTool = Callable[..., Any]
Tools = Mapping[str, PythonTool] | Sequence[PythonTool] | PythonTool | ToolProvider


class MCPTools:
    """Expose tools from an initialized MCP ClientSession through the provider protocol."""

    def __init__(self, session: ClientSession, descriptions: dict[str, dict[str, Any]]):
        self._session = session
        self._descriptions = descriptions

    @classmethod
    async def from_session(cls, session: ClientSession) -> MCPTools:
        """Discover all pages of tools. The caller owns the session lifetime."""
        descriptions = {}
        seen_cursors = set()
        page = await session.list_tools()
        while True:
            for tool in page.tools:
                description = {
                    "name": tool.name,
                    "description": tool.description or "",
                    "inputSchema": tool.inputSchema,
                }
                if (output_schema := getattr(tool, "outputSchema", None)) is not None:
                    description["outputSchema"] = output_schema
                descriptions[tool.name] = description
            cursor = page.nextCursor
            if cursor is None:
                return cls(session, descriptions)
            if cursor in seen_cursors:
                raise ToolCallError("MCP tool discovery returned a repeated cursor")
            seen_cursors.add(cursor)
            page = await session.list_tools(cursor=cursor)

    def names(self) -> tuple[str, ...]:
        return tuple(self._descriptions)

    def describe(self) -> list[dict[str, Any]]:
        return deepcopy(list(self._descriptions.values()))

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        result = await self._session.call_tool(name, arguments=args)
        text = [part.text for part in result.content if part.type == "text"]
        if result.isError:
            message = "\n".join(text) or "Unknown error"
            raise ToolCallError(f"MCP tool error: {message}", code="mcp-tool-error")
        if (structured := getattr(result, "structuredContent", None)) is not None:
            return structured
        if not text:
            return None
        combined = "".join(text)
        try:
            return json.loads(combined)
        except json.JSONDecodeError:
            return combined


def _schema(annotation: Any) -> dict[str, Any]:
    kind = get_origin(annotation) or annotation
    if kind in (str, "str"):
        return {"type": "string"}
    if kind in (int, float, "int", "float"):
        return {"type": "number"}
    if kind in (bool, "bool"):
        return {"type": "boolean"}
    if kind in (list, tuple, Sequence, "list", "tuple"):
        item_types = get_args(annotation)
        return {"type": "array", "items": _schema(item_types[0]) if item_types else {}}
    if kind in (dict, Mapping, "dict"):
        return {"type": "object"}
    types = tuple(item for item in get_args(annotation) if item is not type(None))
    return _schema(types[0]) if len(types) == 1 else {}


def _register(
    name: str, function: PythonTool, *, allow_dict: bool
) -> tuple[PythonTool, dict[str, Any]]:
    signature = inspect.signature(function)
    parameters = signature.parameters
    positional = (
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )
    dictionary = (
        allow_dict and len(parameters) == 1 and next(iter(parameters.values())).kind in positional
    )
    legacy = dictionary and next(iter(parameters)) in {"args", "arguments", "params", "payload"}

    def call(args: dict[str, Any]) -> Any:
        if legacy:
            return function(args)
        try:
            bound = signature.bind(**args)
        except TypeError:
            if dictionary:
                return function(args)
            raise
        return function(*bound.args, **bound.kwargs)

    named = tuple(
        param
        for param in parameters.values()
        if param.kind not in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)
    )
    descriptor = {
        "name": name,
        "description": inspect.getdoc(function) or "",
        "inputSchema": {
            "type": "object",
            "properties": {param.name: _schema(param.annotation) for param in named if not legacy},
            "required": [
                param.name
                for param in named
                if not legacy and param.default is inspect.Parameter.empty
            ],
        },
    }
    schema = _schema(signature.return_annotation)
    if schema:
        descriptor["outputSchema"] = schema
    return call, descriptor


def _frame_query(namespace: Mapping[str, Any], name: str) -> PythonTool:
    def query(
        where: dict[str, Any] | None = None,
        columns: list[str] | None = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        frame = namespace[name]
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
            raise ValueError("limit must be a non-negative integer")
        column_names = {str(column): column for column in frame.columns}
        if len(column_names) != len(frame.columns):
            raise ValueError("DataFrame column names must be unique when converted to strings")
        for column, value in (where or {}).items():
            series = frame[column_names[column]]
            frame = frame[series.isna() if value is None else series.eq(value).fillna(False)]
        selected = list(column_names) if columns is None else columns
        rows = frame.loc[:, [column_names[column] for column in selected]].head(limit)
        # pandas supplies JSON nulls for missing values and ISO text for dates.
        rows = rows.set_axis(selected, axis="columns")
        return {
            "rows": json.loads(rows.to_json(orient="records", date_format="iso")),
            "total": len(frame),
        }

    columns = ", ".join(map(str, namespace[name].columns))
    query.__doc__ = (
        f"Read DataFrame {name!r}. Columns: {columns}. Filter by exact equality with "
        "where={column: value}. Select columns and limit rows (default 100). "
        "Returns {rows: [...], total: <matching row count>}."
    )
    return query


class NotebookTools:
    """Tool provider with prompt descriptions for Python functions and DataFrames."""

    def __init__(
        self,
        tools: Tools | None = None,
        *,
        dataframes: bool = False,
        namespace: Mapping[str, Any] | None = None,
    ):
        self._provider: ToolProvider | None = None
        functions: dict[str, PythonTool] = {}
        self._descriptions: list[dict[str, Any]] = []
        if tools is None:
            entries = ()
        elif isinstance(tools, Mapping):
            entries = tools.items()
        elif hasattr(tools, "names") and hasattr(tools, "call"):
            self._provider = tools
            entries = ()
        else:
            entries = (
                (function.__name__, function)
                for function in ([tools] if callable(tools) else tools)
            )
        for name, function in entries:
            if name in functions:
                raise ValueError(f"Duplicate OpenUI tool name {name!r}")
            functions[name], descriptor = _register(
                name, function, allow_dict=isinstance(tools, Mapping)
            )
            self._descriptions.append(descriptor)

        if dataframes:
            try:
                from pandas import DataFrame
            except ImportError as exc:
                raise ImportError("Install pandas to expose notebook DataFrames.") from exc
            if namespace is None:
                from IPython import get_ipython

                shell = get_ipython()
                namespace = shell.user_ns if shell is not None else {}
            provider_names = self._provider.names() if self._provider is not None else ()
            for variable, value in namespace.items():
                name = f"query_{variable}"
                if (
                    isinstance(value, DataFrame)
                    and variable.isidentifier()
                    and not variable.startswith("_")
                    and name not in functions
                    and name not in provider_names
                ):
                    functions[name], descriptor = _register(
                        name, _frame_query(namespace, variable), allow_dict=False
                    )
                    descriptor["outputSchema"] = {
                        "type": "object",
                        "properties": {"rows": {"type": "array"}, "total": {"type": "number"}},
                        "required": ["rows", "total"],
                    }
                    descriptor["inputSchema"]["properties"] = {
                        "where": {"type": "object"},
                        "columns": {"type": "array", "items": {"type": "string"}},
                        "limit": {"type": "number"},
                    }
                    self._descriptions.append(descriptor)
        self._callables = CallableTools(functions)

    def names(self) -> tuple[str, ...]:
        upstream = self._provider.names() if self._provider is not None else ()
        return (*self._callables.names(), *upstream)

    def describe(self) -> list[str | dict[str, Any]]:
        if isinstance(self._provider, (NotebookTools, MCPTools)):
            return [*self._descriptions, *self._provider.describe()]
        upstream = self._provider.names() if self._provider is not None else ()
        return [*self._descriptions, *upstream]

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        if name in self._callables.tools:
            return await self._callables.call(name, args)
        if self._provider is None:
            raise KeyError(name)
        return await self._provider.call(name, args)
