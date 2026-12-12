"""Asynchronous query and mutation lifecycle for OpenUI hosts."""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from graphlib import TopologicalSorter
from typing import Any, Protocol

from .evaluation import Context, Evaluator
from .model import ErrorSource, OpenUIError, Program
from .syntax import Call, Kind
from .values import MISSING, number, string

Tool = Callable[[dict[str, Any]], Any]


class ToolProvider(Protocol):
    """An adapter may implement this protocol for callable, remote or MCP tools."""

    def names(self) -> tuple[str, ...]: ...

    async def call(self, name: str, args: dict[str, Any]) -> Any: ...


class ToolCallError(Exception):
    """A provider can classify an error, including an MCP error."""

    def __init__(self, message: str, *, code: str = "tool-error"):
        super().__init__(message)
        self.code = code


class CallableTools:
    """Expose a case-sensitive mapping of synchronous or asynchronous Python functions."""

    def __init__(self, tools: Mapping[str, Tool] | None = None):
        self.tools = dict(tools or {})

    def names(self) -> tuple[str, ...]:
        return tuple(self.tools)

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        tool = self.tools[name]
        if inspect.iscoroutinefunction(tool):
            return await tool(args)
        result = await asyncio.to_thread(tool, args)
        return await result if inspect.isawaitable(result) else result


def _cache_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return (dict, frozenset((key, _cache_value(item)) for key, item in value.items()))
    if isinstance(value, (list, tuple)):
        return (type(value), tuple(map(_cache_value, value)))
    if is_dataclass(value) and not isinstance(value, type):
        # Evaluated elements and actions can hold objects and arrays in their fields.
        return (type(value), tuple(_cache_value(getattr(value, attr.name)) for attr in fields(value)))
    if isinstance(value, float) and math.isnan(value):
        return (float, "NaN")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (float, value)
    return (type(value), value)


@dataclass(eq=False)
class _Fetch:
    tool: str
    args: dict[str, Any]
    result: Any = MISSING
    task: asyncio.Task[None] | None = None
    error: OpenUIError | None = None
    needs_refetch: bool = False


@dataclass
class _Query:
    expr: Call
    fetch: _Fetch | None = None
    previous: Any = MISSING
    interval: float = 0
    timer: asyncio.TimerHandle | None = None

    @property
    def result(self) -> Any:
        return self.fetch.result if self.fetch and self.fetch.result is not MISSING else self.previous

    def error(self, name: str) -> OpenUIError | None:
        if self.fetch and self.fetch.error:
            return replace(self.fetch.error, statement_id=name)
        return None

    def cancel_timer(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None


@dataclass
class _Mutation:
    expr: Call
    status: str = "idle"
    data: Any = None
    error: OpenUIError | None = None

    def result(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "data": self.data,
            "error": self.error.message if self.error else None,
        }


class ToolManager:
    """Own in-flight work and discard completions from an obsolete input or program."""

    def __init__(
        self,
        provider: ToolProvider,
        evaluator: Callable[[], Evaluator],
        publish: Callable[[], Any],
    ):
        self.provider = provider
        self.evaluator = evaluator
        self.publish = publish
        self.program = Program({}, None)
        self._queries: dict[str, _Query] = {}
        self._fetches: dict[Any, _Fetch] = {}
        self._query_order: tuple[str, ...] = ()
        self._mutations: dict[str, _Mutation] = {}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task[Any]] = set()

    def load(self, program: Program) -> None:
        self.program = program
        queries, mutations = {}, {}
        for name, statement in program.statements.items():
            if not isinstance(statement.value, Call):
                continue
            if statement.kind == Kind.QUERY:
                former = self._queries.get(name)
                if former is None:
                    former = _Query(statement.value)
                former.expr = statement.value
                queries[name] = former
            elif statement.kind == Kind.MUTATION:
                previous = self._mutations.get(name)
                if not previous or previous.expr != statement.value or not program.final:
                    previous = _Mutation(statement.value)
                mutations[name] = previous
        for name, query in self._queries.items():
            if not program.final or name not in queries:
                query.cancel_timer()
                query.fetch = None
                query.previous = MISSING
        self._queries, self._mutations = queries, mutations
        self._prune_fetches()
        cyclic = program.cyclic_queries
        order = {
            name: deps - cyclic for name, deps in program.query_dependencies.items()
            if name not in cyclic
        }
        self._query_order = tuple(TopologicalSorter(order).static_order())

    def start(self) -> None:
        loop = asyncio.get_running_loop()
        if loop is not self._loop:
            for query in self._queries.values():
                query.cancel_timer()
        self._loop = loop
        self.refresh()

    async def wait_idle(self) -> None:
        """Wait for current fetches, including work started by their completions."""
        while self._tasks:
            batch = tuple(self._tasks)
            await asyncio.gather(*batch, return_exceptions=True)
            self._tasks.difference_update(batch)

    async def close(self) -> None:
        self._loop = None
        for query in self._queries.values():
            query.cancel_timer()
            query.fetch = None
        self._fetches.clear()
        for task in tuple(self._tasks):
            task.cancel()
        await self.wait_idle()

    def snapshot(self) -> tuple[dict[str, Any], dict[str, Any]]:
        return (
            deepcopy(
                {name: q.result for name, q in self._queries.items() if q.result is not MISSING}
            ),
            deepcopy({name: m.result() for name, m in self._mutations.items()}),
        )

    def query_status(self, name: str) -> dict[str, Any]:
        query = self._queries[name]
        fetching = query.fetch is not None and query.fetch.task is not None
        error = query.error(name)
        return {
            "__openui_loading": fetching and query.result is MISSING,
            "__openui_refetching": fetching and query.result is not MISSING,
            "__openui_errors": [error.as_dict()] if error else [],
        }

    def query_result(self, name: str) -> Any:
        return self._queries[name].result

    def errors(self) -> tuple[OpenUIError, ...]:
        return tuple(
            error for name, query in self._queries.items() if (error := query.error(name))
        ) + tuple(item.error for item in self._mutations.values() if item.error)

    def retry_query(self, name: str) -> None:
        query = self._queries.get(name)
        if query and query.fetch and query.fetch.error and query.fetch.task is None:
            self.refresh(force=name)
            self.publish()

    def refresh(self, force: str | None = None, *, poll: bool = False) -> None:
        if (
            self._loop is None
            or self._loop.is_closed()
            or not self.program.final
            or not self._queries
        ):
            return
        evaluator = self.evaluator()
        for name in self.program.cyclic_queries:
            query = self._queries[name]
            query.previous = MISSING
            query.fetch = None
            query.cancel_timer()
        for name in self._query_order:
            query = self._queries[name]
            deps = self.program.query_dependencies.get(name, ())
            if any(self._queries[dep].result is MISSING for dep in deps):
                query.previous, query.fetch = query.result, None
                query.cancel_timer()
                continue
            tool, args = self._invocation(query.expr, name, evaluator)
            state_reads = self.program.query_state_reads.get(name, ())
            key = (
                tool, _cache_value(args),
                _cache_value({key: evaluator.state.get(key) for key in state_reads}),
                _cache_value({dep: self._queries[dep].result for dep in deps}),
            )
            fetch = self._fetches.get(key)
            fresh = fetch is None
            if fetch is None:
                fetch = self._fetches[key] = _Fetch(tool, deepcopy(args))
            if query.fetch is not fetch:
                query.previous, query.fetch = query.result, fetch
                query.cancel_timer()
            interval = 0
            if len(query.expr.args) > 3:
                interval = number(evaluator.value(query.expr.args[3], Context(name, stack=(name,))))
                if interval <= 0 or not math.isfinite(interval):
                    interval = 0
            if interval != query.interval:
                query.cancel_timer()
                query.interval = interval
            if fetch.task is not None:
                if force == name and not poll:
                    fetch.needs_refetch = True
            elif fresh or force == name:
                self._begin_fetch(key, fetch)
            if query.timer is None and interval > 0:
                query.timer = self._loop.call_later(interval, self._refresh_one, name)
        self._prune_fetches()

    async def run(self, name: str) -> bool:
        """Schedule a query or await a mutation and report whether the action may continue."""
        if not self.program.final:
            return False
        if name in self._queries:
            if self._loop is None or self._loop.is_closed():
                self.start()
            self.refresh(force=name)
            self.publish()
            return True
        mutation = self._mutations.get(name)
        if mutation is None or mutation.status == "loading":
            return False
        tool, args = self._invocation(mutation.expr, name, self.evaluator())
        mutation.status, mutation.data, mutation.error = "loading", None, None
        self.publish()
        try:
            data, error = await self._call("mutation", name, tool, args)
        except asyncio.CancelledError:
            mutation.status = "idle"
            if self._mutations.get(name) is mutation:
                self.publish()
            raise
        if self._mutations.get(name) is not mutation or not self.program.final:
            return False
        mutation.data, mutation.error = data, error
        mutation.status = "error" if error else "success"
        self.refresh()
        self.publish()
        return error is None

    def _track(self, task: asyncio.Task[Any]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _prune_fetches(self) -> None:
        active = {query.fetch for query in self._queries.values()}
        for key, fetch in tuple(self._fetches.items()):
            if fetch not in active:
                del self._fetches[key]
                if fetch.task:
                    fetch.task.cancel()

    @staticmethod
    def _invocation(expr: Call, name: str, evaluator: Evaluator) -> tuple[str, dict[str, Any]]:
        ctx = Context(name, stack=(name,))
        tool = evaluator.value(expr.args[0], ctx) if expr.args else None
        args = evaluator.value(expr.args[1], ctx) if len(expr.args) > 1 else None
        return string(tool), args if isinstance(args, dict) else {}

    async def _call(
        self, source: ErrorSource, name: str, tool: str, args: dict[str, Any]
    ) -> tuple[Any, OpenUIError | None]:
        try:
            names = self.provider.names()
            if tool not in names:
                return None, OpenUIError(
                    source,
                    "tool-not-found",
                    f"No tool named {tool!r}",
                    name,
                    hint=f"Available tools: {', '.join(names) or '(none)'}",
                    tool_name=tool,
                )
            return await self.provider.call(tool, deepcopy(args)), None
        except Exception as exception:
            code = exception.code if isinstance(exception, ToolCallError) else "tool-error"
            return None, OpenUIError(source, code, str(exception), name, tool_name=tool)

    def _begin_fetch(self, key: Any, fetch: _Fetch) -> None:
        assert self._loop is not None
        fetch.task = self._loop.create_task(self._fetch(key, fetch))
        self._track(fetch.task)

    async def _fetch(self, key: Any, fetch: _Fetch) -> None:
        data, error = await self._call("query", "", fetch.tool, fetch.args)
        if self._fetches.get(key) is not fetch:
            return
        fetch.task = None
        fetch.error = error
        if error is None:
            fetch.result = data
        if fetch.needs_refetch:
            fetch.needs_refetch = False
            self._begin_fetch(key, fetch)
        self.refresh()
        self.publish()

    def _refresh_one(self, name: str) -> None:
        self._queries[name].timer = None
        self.refresh(force=name, poll=True)
        self.publish()
