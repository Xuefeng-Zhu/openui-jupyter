"""Source preparation, tokenization and statement parsing shared by batch and streaming."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_HEADER = re.compile(rf"[ \t]*\$?{_NAME}[ \t]*=(?!=)")
_MARKER = re.compile(r"(?:^\]\]>openui:[a-z]+|\]\]>openui:content)(?:\?[^\r\n]*)?(?=\r?$)", re.M)
_TOKEN = re.compile(rf"\r?\n|[$@]?{_NAME}|==|!=|>=|<=|&&|\|\||[=><+*/%!?:.,()[\]{{}}&|\-]")
_NEXT_CHAR = re.compile(r"\s*(\S)")
_NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]*)?")
_CLOSE = {"(": ")", "[": "]", "{": "}"}
_VALUES = {"name", "state", "literal", "number", ")", "]"}
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", "'": "'"}
_JSON_ESCAPES = {**_ESCAPES, '"': '"', "/": "/", "r": "\r", "b": "\b", "f": "\f"}


def _content_spans(source: str, *, final: bool) -> list[tuple[int, int]]:
    marker_prefix = "]]>openui:"
    if not final and not source.endswith("\n"):
        last_line = source.rsplit("\n", 1)[-1]
        if last_line and (
            marker_prefix.startswith(last_line) or last_line.startswith(marker_prefix)
        ):
            source = source[: -len(last_line)]
        else:
            marker = source.rfind(marker_prefix)
            if (
                marker >= 0
                and (
                    "]]>openui:content".startswith(source[marker:])
                    or re.match(r"\]\]>openui:content(?:\?|$)", source[marker:])
                )
                and "\n" not in source[marker:]
            ):
                source = source[:marker]
    start = 0
    spans: list[tuple[int, int]] = []
    include = True
    for marker in _MARKER.finditer(source):
        if include:
            spans.append((start, marker.start()))
        kind = marker[0].split(":", 1)[1].split("?", 1)[0]
        if kind == "content":
            spans.clear()
            include = True
        elif kind != "end":
            include = False
        start = marker.end()
        if source[start : start + 2] == "\r\n":
            start += 2
        elif source[start : start + 1] == "\n":
            start += 1
    if include:
        spans.append((start, len(source)))
    return spans


def message_content(source: str, *, final: bool = True) -> str:
    """Read the last content section, retaining fences and surrounding prose."""
    return "".join(source[start:end] for start, end in _content_spans(source, final=final))


def _fence_state(line: str, quote: str, depth: int) -> tuple[str, int]:
    """Track strings and delimiters within a statement or fenced block."""
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in ('"', "'"):
            quote = char
        elif char == "#" or line.startswith("//", index):
            break
        elif char in _CLOSE:
            depth += 1
        elif char in _CLOSE.values():
            depth = max(0, depth - 1)
        index += 1
    return (quote if quote == '"' else ""), depth


def prepare(source: str, *, final: bool = True) -> str:
    """Mask framing and comments while retaining offsets into the response."""
    if "```" not in source:
        parts: list[str] = []
        last = 0
        for start, end in _content_spans(source, final=final):
            parts.extend((_blank(source[last:start]), source[start:end]))
            last = end
        return _strip_comments("".join(parts))
    blocks: list[list[tuple[int, str]]] = []
    outside: list[tuple[int, str]] = []
    block: list[tuple[int, str]] | None = None
    quote = ""
    depth = 0
    skip = False
    for offset, line in _content_lines(source, final=final):
        stripped = line.lstrip(" \t")
        if not quote and stripped.startswith("```") and "```" not in stripped[3:]:
            depth = 0
            if block is not None:
                block = None
                continue
            rest = stripped[3:].lstrip(" \t")
            tag = re.match(r"[\w+-]+(?=[ \t\r\n]|$)", rest)
            if tag and not _HEADER.match(rest):
                rest = rest[tag.end() :].lstrip(" \t")
            skip = bool(tag and tag[0] == "openui-js")
            block = []
            if not skip:
                blocks.append(block)
                if rest.strip():
                    block.append((offset + len(line) - len(rest), rest))
                    quote, depth = _fence_state(rest, "", 0)
            continue
        if block is None:
            outside.append((offset, line))
            if quote or depth or _HEADER.match(line):
                quote, depth = _fence_state(line, quote, depth)
        elif not skip:
            block.append((offset, line))
            quote, depth = _fence_state(line, quote, depth)

    def starts_program(lines: list[tuple[int, str]]) -> bool:
        for _, line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith(("//", "#")):
                return bool(_HEADER.match(line))
        return False

    fenced = [item for lines in blocks for item in lines]
    if any(starts_program(lines) for lines in blocks):
        chosen = fenced
    elif any(_HEADER.match(line) for _, line in outside) or not blocks:
        chosen = outside
    else:
        chosen = fenced or outside
    parts = []
    start = 0
    for offset, line in chosen:
        parts.extend((_blank(source[start:offset]), line))
        start = offset + len(line)
    # Omit trailing framing so it cannot become text in the provisional string.
    return _strip_comments("".join(parts))


def _content_lines(source: str, *, final: bool) -> Iterator[tuple[int, str]]:
    for start, end in _content_spans(source, final=final):
        for line in source[start:end].splitlines(keepends=True):
            yield start, line
            start += len(line)


def _blank(text: str) -> str:
    return re.sub(r"[^\r\n]", " ", text)


def _strip_comments(source: str) -> str:
    parts: list[str] = []
    start = index = 0
    quote = ""
    while index < len(source):
        char = source[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in ('"', "'"):
            quote = char
        elif char == "#" or source.startswith("//", index):
            parts.append(source[start:index])
            newline = source.find("\n", index)
            end = len(source) if newline < 0 else newline
            parts.append(_blank(source[index:end]))
            index = start = end
        index += 1
    parts.append(source[start:])
    return "".join(parts)


@dataclass(frozen=True)
class Token:
    kind: str
    value: str | int | float | bool | None
    start: int
    end: int


def _string(source: str, start: int) -> tuple[Token, bool]:
    quote = source[start]
    escapes = _JSON_ESCAPES if quote == '"' else _ESCAPES
    index = start + 1
    value: list[str] = []
    closed = False
    while index < len(source):
        char = source[index]
        index += 1
        if char == quote:
            closed = True
            break
        if char == "\\" and index < len(source):
            char = source[index]
            index += 1
            if (
                quote == '"'
                and char == "u"
                and re.fullmatch("[0-9a-fA-F]{4}", source[index : index + 4])
            ):
                char = chr(int(source[index : index + 4], 16))
                index += 4
            else:
                char = escapes.get(char, char) if quote == '"' or char != '"' else char
        value.append(char)
    # Merge UTF-16 surrogate pairs written as consecutive unicode escapes.
    decoded = (
        "".join(value).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")
    )
    return Token("literal", decoded, start, index), not closed


def lex(source: str) -> tuple[list[Token], bool]:
    """Return tokens and whether the final string needed implicit closing."""
    tokens: list[Token] = []
    index = 0
    open_string = False
    while index < len(source):
        char = source[index]
        if char in "\"'":
            token, open_string = _string(source, index)
        else:
            previous = tokens[-1].kind if tokens else None
            number = _NUMBER.match(source, index)
            match = _TOKEN.match(source, index)
            if number and (char != "-" or previous not in _VALUES):
                raw = number[0]
                value: int | float | None
                try:
                    value = float(raw)
                    if value.is_integer() and abs(value) <= 2**53:
                        value = int(value)
                except ValueError:
                    value = None
                token = Token("number", value, index, number.end())
            elif match:
                raw = match[0]
                kind = {"\r\n": "\n", "&": "&&", "|": "||"}.get(raw, raw)
                value = raw
                if raw in ("null", "true", "false"):
                    kind, value = "literal", {"null": None, "true": True, "false": False}[raw]
                elif raw[0] == "$":
                    kind = "state"
                elif raw[0] == "@":
                    kind, value = "function", raw[1:]
                elif re.fullmatch(_NAME, raw):
                    kind = "name"
                token = Token(kind, value, index, match.end())
            else:
                index += 1
                continue
        tokens.append(token)
        index = token.end
    return tokens, open_string


class Kind(str, Enum):
    VALUE = "value"
    STATE = "state"
    QUERY = "query"
    MUTATION = "mutation"


class Expr:
    """Base type of OpenUI expressions."""


@dataclass(frozen=True)
class Literal(Expr):
    value: str | int | float | bool | None


@dataclass(frozen=True)
class Ref(Expr):
    name: str
    provisional: bool = False


@dataclass(frozen=True)
class Array(Expr):
    items: tuple[Expr, ...]


@dataclass(frozen=True)
class Object(Expr):
    items: tuple[tuple[str, Expr], ...]


@dataclass(frozen=True)
class Call(Expr):
    name: str
    args: tuple[Expr, ...]
    function: bool = False


@dataclass(frozen=True)
class Unary(Expr):
    op: str
    value: Expr


@dataclass(frozen=True)
class Binary(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass(frozen=True)
class Conditional(Expr):
    condition: Expr
    yes: Expr
    no: Expr


@dataclass(frozen=True)
class Access(Expr):
    value: Expr
    key: Expr
    member: bool


@dataclass(frozen=True)
class Assign(Expr):
    name: str
    value: Expr


@dataclass(frozen=True)
class Statement:
    name: str
    kind: Kind
    value: Expr
    source: str


@dataclass(frozen=True)
class ParseDiagnostic:
    """A rejected statement at a one-based position in the original response."""

    line: int
    column: int
    statement: str
    reason: str


_PRECEDENCE = {
    **dict.fromkeys(["||"], 1),
    **dict.fromkeys(["&&"], 2),
    **dict.fromkeys(["==", "!="], 3),
    **dict.fromkeys([">", "<", ">=", "<="], 4),
    **dict.fromkeys(["+", "-"], 5),
    **dict.fromkeys(["*", "/", "%"], 6),
}


class _SyntaxError(Exception):
    pass


def _key(token: Token, source: str) -> str:
    if token.kind == "state":
        return str(token.value)[1:]
    if token.kind == "number":
        return source[token.start : token.end]
    if token.kind in ("name", "literal") and isinstance(token.value, str):
        return token.value
    if token.kind == "literal":
        return source[token.start : token.end]
    return "?"


class _Expressions:
    def __init__(
        self, tokens: list[Token], source: str, unprefixed: frozenset[str], provisional: bool
    ):
        self.tokens = [token for token in tokens if token.kind != "\n"]
        self.source = source
        self.index = 0
        self.unprefixed = unprefixed
        self.provisional = provisional

    def peek(self) -> str:
        return self.tokens[self.index].kind if self.index < len(self.tokens) else ""

    def take(self, kind: str | None = None) -> Token:
        if not self.peek() or (kind is not None and self.peek() != kind):
            expectation = repr(kind) if kind is not None else "an expression"
            raise _SyntaxError(f"Expected {expectation}")
        token = self.tokens[self.index]
        self.index += 1
        return token

    def accept(self, kind: str) -> bool:
        if self.peek() == kind:
            self.take()
            return True
        return False

    def expression(self, minimum: int = 0) -> Expr:
        if self.peek() in ("!", "-"):
            left: Expr = Unary(self.take().kind, self.expression(7))
        else:
            left = self.primary()
            while self.peek() in (".", "["):
                if self.accept("."):
                    left = Access(left, Literal(_key(self.take(), self.source)), True)
                else:
                    self.take("[")
                    left = Access(left, self.expression(), False)
                    self.take("]")
        while (precedence := _PRECEDENCE.get(self.peek(), -1)) >= minimum:
            op = self.take().kind
            left = Binary(op, left, self.expression(precedence + 1))
        if minimum == 0 and self.accept("?"):
            yes = self.expression()
            self.take(":")
            left = Conditional(left, yes, self.expression())
        return left

    def sequence(self, closing: str) -> tuple[Expr, ...]:
        items = []
        while not self.accept(closing):
            if not self.accept(","):
                items.append(self.expression())
        return tuple(items)

    def primary(self) -> Expr:
        token = self.take()
        kind, value = token.kind, token.value
        if kind in ("literal", "number"):
            return Literal(value)
        if kind == "(":
            expr = self.expression()
            self.take(")")
            return expr
        if kind == "[":
            return Array(self.sequence("]"))
        if kind == "{":
            items = []
            while not self.accept("}"):
                if not self.accept(","):
                    key = _key(self.take(), self.source)
                    self.take(":")
                    items.append((key, self.expression()))
            return Object(tuple(items))
        if kind in ("name", "state", "function"):
            name = str(value)
            if kind == "state" and self.accept("="):
                return Assign(name, self.expression())
            if self.accept("("):
                args = self.sequence(")")
                if kind == "function" and name == "Each" and len(args) >= 2:
                    variable = args[1]
                    # Both spellings declare the same local name in the template.
                    if isinstance(variable, Ref) and not variable.name.startswith("$"):
                        args = (args[0], Literal(variable.name), *args[2:])
                if kind == "function" or (name[0].isupper() and name not in self.unprefixed):
                    return Call(name, args, kind == "function")
            if kind != "function":
                growing = self.provisional and kind == "state" and token.end == len(self.source)
                return Ref(name, provisional=growing)
        if kind == "function":
            raise _SyntaxError("Expected function arguments in parentheses")
        raise _SyntaxError(f"Expected an expression, found {kind!r}")


def _statement(
    tokens: list[Token], source: str, end: int, unprefixed: frozenset[str], *, provisional: bool
) -> Statement:
    if len(tokens) < 2 or tokens[0].kind not in ("name", "state") or tokens[1].kind != "=":
        raise _SyntaxError("Expected a statement of the form name = expression")
    name = str(tokens[0].value)
    expressions = _Expressions(tokens[2:], source, unprefixed, provisional)
    value = expressions.expression()
    if extra := expressions.peek():
        raise _SyntaxError(f"Unexpected token {extra!r} after expression")
    kind = Kind.STATE if name.startswith("$") else Kind.VALUE
    if isinstance(value, Call) and not value.function and value.name in ("Query", "Mutation"):
        kind = Kind(value.name.lower())
    return Statement(name, kind, value, source[tokens[0].start : end].strip())


@dataclass(frozen=True)
class Rejection:
    start: int
    end: int
    reason: str


@dataclass
class Scan:
    completed: list[Statement]
    tail: Statement | None
    consumed: int
    incomplete: bool
    rejected: list[Rejection]


def scan(source: str, unprefixed: frozenset[str] = frozenset(), *, final: bool = True) -> Scan:
    """Parse stable lines and an implicitly closed tail of prepared source."""
    tokens, open_string = lex(source)
    statements: list[Statement] = []
    rejected: list[Rejection] = []
    line: list[Token] = []
    brackets: list[str] = []
    branches: list[bool] = []
    consumed = 0

    def finish(end: int, *, reason: str | None = None) -> Statement | None:
        start = _NEXT_CHAR.match(source, consumed, end)
        if start is None:
            return None
        if reason is None:
            try:
                return _statement(
                    line, source, end, unprefixed, provisional=not final and end == len(source)
                )
            except _SyntaxError as error:
                reason = str(error)
        rejected.append(Rejection(start.start(1), end, reason))
        return None

    for token in tokens:
        kind = token.kind
        if kind == "\n":
            following = _NEXT_CHAR.match(source, token.end)
            if following is None:
                break
            if brackets or branches:
                header = _HEADER.match(source, following.start(1))
                if header is None or (not final and header.end() == len(source)):
                    continue
                # State assignments are also expressions, independent of indentation.
                if header[0].startswith("$"):
                    continue
                reason = (
                    f"Unclosed delimiter, expected {brackets[-1]!r}"
                    if brackets
                    else ("Unfinished conditional expression")
                )
                finish(token.start, reason=reason)
                brackets.clear()
                branches.clear()
            elif following[1] == "?":
                continue
            elif statement := finish(token.start):
                statements.append(statement)
            line = []
            consumed = token.end
            continue
        if kind in _CLOSE.values():
            if not brackets or brackets[-1] != kind:
                continue
            brackets.pop()
        elif kind in _CLOSE:
            brackets.append(_CLOSE[kind])
        if not brackets:
            if kind == "?":
                branches.append(False)
            elif kind == ":" and branches:
                branches[-1] = True
            elif kind in _VALUES:
                while branches and branches[-1]:
                    branches.pop()
        line.append(token)

    incomplete = bool(brackets or open_string)
    line.extend(Token(kind, kind, len(source), len(source)) for kind in reversed(brackets))
    tail = finish(len(source))
    if not final and rejected and rejected[-1].end == len(source):
        rejected.pop()
    return Scan(statements, tail, consumed, incomplete, rejected)
