"""Public values shared by parsing, evaluation and rendering."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .syntax import Expr, ParseDiagnostic, Statement

ErrorSource = Literal["parser", "runtime", "query", "mutation", "stream"]


@dataclass(frozen=True)
class OpenUIError:
    source: ErrorSource
    code: str
    message: str
    statement_id: str | None = None
    component: str | None = None
    path: str | None = None
    hint: str | None = None
    tool_name: str | None = None
    severity: str | None = None
    component_id: str | None = None
    expected: str | None = None
    actual: str | None = None
    source_range: tuple[int, int, int, int] | None = None

    def as_dict(self) -> dict[str, Any]:
        fields: dict[str, Any] = {
            "source": self.source,
            "code": self.code,
            "message": self.message,
            "statementId": self.statement_id,
            "component": self.component,
            "path": self.path,
            "hint": self.hint,
            "toolName": self.tool_name,
            "severity": self.severity,
            "componentId": self.component_id,
            "expected": self.expected,
            "actual": self.actual,
        }
        if self.source_range:
            line, column, end_line, end_column = self.source_range
            fields["range"] = {
                "start": {"line": line, "column": column},
                "end": {"line": end_line, "column": end_column},
            }
        return {name: value for name, value in fields.items() if value is not None}


@dataclass(frozen=True)
class Element:
    """An evaluated component. The same statement may appear at several tree paths."""

    type: str
    props: Mapping[str, Any]
    statement_id: str
    component_id: str


@dataclass(frozen=True)
class Pending:
    """A forward reference whose position a streaming host can reserve."""

    name: str


@dataclass(frozen=True)
class Binding:
    """A bindable component prop. A renderer reads and writes its state key."""

    name: str
    transform: Deferred | None = None

    def write_value(self, value: Any) -> Any:
        """Supply the field value to an explicit binding's write expression."""
        if self.transform is None:
            return value
        return replace(self.transform, locals={**self.transform.locals, "$value": value})


@dataclass(frozen=True)
class ActionStep:
    name: str
    args: tuple[Any, ...]
    params: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Action:
    steps: tuple[ActionStep, ...]


@dataclass(frozen=True)
class Deferred:
    expr: Expr
    statement_id: str
    locals: Mapping[str, Any]
    stack: tuple[str, ...]


@dataclass(frozen=True)
class Component(Expr):
    """A parsed component call with positional arguments mapped to named props."""

    name: str
    props: tuple[tuple[str, Expr], ...]
    component_id: str


@dataclass(frozen=True)
class Discard(Expr):
    """An invalid value that will disappear rather than produce an explicit null."""

    original: Expr | None = None


@dataclass(frozen=True)
class Program:
    """Prepared statements and static diagnostics for one intermediate or final frame."""

    statements: Mapping[str, Statement]
    entry: str | None
    errors: tuple[OpenUIError, ...] = ()
    unresolved: tuple[str, ...] = ()
    orphans: tuple[str, ...] = ()
    incomplete: bool = False
    final: bool = True
    state_names: tuple[str, ...] = ()
    query_dependencies: Mapping[str, frozenset[str]] = field(default_factory=dict)
    query_state_reads: Mapping[str, frozenset[str]] = field(default_factory=dict)
    cyclic_queries: frozenset[str] = frozenset()
    diagnostics: tuple[ParseDiagnostic, ...] = ()
