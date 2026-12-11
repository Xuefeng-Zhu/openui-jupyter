"""Asynchronous query and mutation lifecycle for OpenUI hosts."""

from __future__ import annotations

import asyncio
import inspect
import math
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Protocol

from .evaluation import Context, Evaluator
from .model import ErrorSource, OpenUIError, Program
from .schema import json_equal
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


@dataclass
class _Query:
    expr: Call
    inputs: dict[str, Any] | None = None
    result: Any = MISSING
    task: asyncio.Task[None] | None = None
    interval: float = 0
    timer: asyncio.TimerHandle | None = None
    error: OpenUIError | None = None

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
                if not former or former.expr != statement.value:
                    former = _Query(statement.value)
                queries[name] = former
            elif statement.kind == Kind.MUTATION:
                previous = self._mutations.get(name)
                if not previous or previous.expr != statement.value or not program.final:
                    previous = _Mutation(statement.value)
                mutations[name] = previous
        for name, query in self._queries.items():
            if not program.final or queries.get(name) is not query:
                self._cancel_query(query)
                query.inputs = None
                query.error = None
        self._queries, self._mutations = queries, mutations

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
            self._cancel_query(query)
            query.inputs = None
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
        return {
            "__openui_loading": query.task is not None and query.result is MISSING,
            "__openui_refetching": query.task is not None and query.result is not MISSING,
            "__openui_errors": [query.error.as_dict()] if query.error else [],
        }

    def errors(self) -> tuple[OpenUIError, ...]:
        return tuple(
            item.error
            for item in (*self._queries.values(), *self._mutations.values())
            if item.error
        )

    def retry_query(self, name: str) -> None:
        query = self._queries.get(name)
        if query is not None and query.error is not None and query.task is None:
            self.refresh(force=name)
            self.publish()

    def refresh(self, force: str | None = None) -> None:
        if (
            self._loop is None
            or self._loop.is_closed()
            or not self.program.final
            or not self._queries
        ):
            return
        evaluator = self.evaluator()
        for name, query in self._queries.items():
            deps = self.program.query_dependencies.get(name, ())
            if name in self.program.cyclic_queries or any(
                self._queries[dep].result is MISSING for dep in deps
            ):
                self._cancel_query(query)
                query.inputs = None
                continue
            tool, args = self._invocation(query.expr, name, evaluator)
            state_reads = self.program.query_state_reads.get(name, ())
            inputs = {
                "tool": tool,
                "args": args,
                "state": {key: evaluator.state.get(key) for key in state_reads},
                "queries": {dep: self._queries[dep].result for dep in deps},
            }
            interval = 0
            if len(query.expr.args) > 3:
                interval = number(evaluator.value(query.expr.args[3], Context(name, stack=(name,))))
                if interval <= 0 or not math.isfinite(interval):
                    interval = 0
            if interval != query.interval:
                query.cancel_timer()
                query.interval = interval
            if force != name and json_equal(inputs, query.inputs):
                if query.task is None and query.timer is None and interval > 0:
                    query.timer = self._loop.call_later(interval, self._refresh_one, name)
                continue
            self._cancel_query(query)
            query.inputs = deepcopy(inputs)
            query.task = self._loop.create_task(self._fetch(name, query, tool, args))
            self._track(query.task)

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

    @staticmethod
    def _cancel_query(query: _Query) -> None:
        if query.task:
            query.task.cancel()
            query.task = None
        query.cancel_timer()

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

    async def _fetch(self, name: str, query: _Query, tool: str, args: dict[str, Any]) -> None:
        data, error = await self._call("query", name, tool, args)
        if query.task is not asyncio.current_task() or self._queries.get(name) is not query:
            return
        query.task = None
        query.error = error
        if error is None:
            query.result = data
        self.refresh()
        self.publish()

    def _refresh_one(self, name: str) -> None:
        self.refresh(force=name)
        self.publish()
