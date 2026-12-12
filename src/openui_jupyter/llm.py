"""Asynchronous Chat Completions streaming for OpenAI-compatible endpoints."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import aclosing
from types import MappingProxyType
from typing import TYPE_CHECKING, TypedDict

import httpx

from .library import prompt

if TYPE_CHECKING:
    from .render import Renderer

PRESETS = MappingProxyType(
    {
        "gateway": "https://api.thesys.dev/v1",
        "nebius": "https://api.tokenfactory.nebius.com/v1",
        "openai": "https://api.openai.com/v1",
        "ollama": "http://localhost:11434/v1",
        "local": "http://localhost:11434/v1",
    }
)


class Message(TypedDict):
    role: str
    content: str


class CompletionError(RuntimeError):
    """The provider returned an error or invalid completion stream."""


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    data: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    if data:
        yield "\n".join(data)


class LLM:
    """Stream with explicit settings or the OPENUI_BASE_URL/API_KEY/MODEL environment."""

    def __init__(
        self,
        *,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        preset: str | None = None,
        timeout: float = 60,
        max_tokens: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        if preset is not None and preset not in PRESETS:
            raise ValueError(f"Unknown OpenUI preset {preset!r}. Choose from {', '.join(PRESETS)}.")
        url = base_url or (PRESETS[preset] if preset else os.getenv("OPENUI_BASE_URL"))
        self.base_url = (url or PRESETS["openai"]).rstrip("/")
        self.model = model or os.getenv("OPENUI_MODEL")
        self._api_key = os.getenv("OPENUI_API_KEY") if api_key is None else api_key
        self._timeout = timeout
        self._max_tokens = max_tokens
        self._transport = transport

    async def stream(
        self, messages: str | Sequence[Message], *, system_prompt: str | None = None
    ) -> AsyncIterator[str]:
        """Yield choice zero's text deltas, including any OpenUI message framing."""
        if not self.model:
            raise ValueError("Set OPENUI_MODEL or pass model= to name the completion model.")
        history = [{"role": "user", "content": messages}] if isinstance(messages, str) else messages
        system = prompt() if system_prompt is None else system_prompt
        payload = {
            "model": self.model,
            "stream": True,
            "messages": [{"role": "system", "content": system}, *history],
        }
        if self._max_tokens is not None:
            payload["max_tokens"] = self._max_tokens
        headers = {"Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        async with (
            httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client,
            client.stream(
                "POST", f"{self.base_url}/chat/completions", json=payload, headers=headers
            ) as response,
        ):
            response.raise_for_status()
            if response.headers.get("content-type", "").split(";")[0] != "text/event-stream":
                raise CompletionError("Expected a text/event-stream Chat Completions response.")
            received_text = False
            finished = False
            async for event in _events(response):
                if event.strip() == "[DONE]":
                    finished = True
                    break
                try:
                    chunk = json.loads(event)
                    if "error" in chunk:
                        error = chunk["error"]
                        message = error.get("message", error) if isinstance(error, dict) else error
                        raise CompletionError(f"Completion stream error: {message}")
                    for choice in chunk.get("choices") or ():
                        if choice.get("index", 0) == 0:
                            if content := (choice.get("delta") or {}).get("content"):
                                if not isinstance(content, str):
                                    raise TypeError("Expected a string delta")
                                received_text = True
                                yield content
                            finish_reason = choice.get("finish_reason")
                            if finish_reason in ("length", "content_filter"):
                                raise CompletionError(
                                    f"The completion stream returned an incomplete response "
                                    f"(finish_reason={finish_reason!r})."
                                )
                            if finish_reason is not None:
                                finished = True
                except (ValueError, TypeError, AttributeError) as exc:
                    raise CompletionError("Invalid JSON event in Chat Completions stream.") from exc
            if not received_text:
                raise CompletionError("The completion stream returned no text.")
            if not finished:
                raise CompletionError("The completion stream ended before the provider finished.")

    async def render(
        self,
        view: Renderer,
        messages: str | Sequence[Message],
        *,
        system_prompt: str | None = None,
    ) -> str:
        """Push each delta into a visible Renderer and return the assembled response."""
        if system_prompt is None:
            system_prompt = prompt(library=view.library, tools=view.tool_descriptions)
        parts: list[str] = []
        try:
            async with aclosing(self.stream(messages, system_prompt=system_prompt)) as deltas:
                async for delta in deltas:
                    parts.append(delta)
                    view.push(delta)
        except (Exception, asyncio.CancelledError) as exc:
            view.fail_stream(exc)
            raise
        view.end()
        return "".join(parts)

    async def edit(self, view: Renderer, instruction: str) -> str:
        """Request a patch for the current program and apply it once the stream finishes."""
        program, source = view.runtime.program, view.source
        if not program.final or not source.strip() or view.comm is None:
            raise ValueError("Render a complete OpenUI program before editing it.")
        if view.stream_status == "streaming":
            raise ValueError("An OpenUI edit is already running.")
        messages = (
            f"Current OpenUI program:\n\n```openui\n{source}\n```\n\n"
            f"Requested edit:\n{instruction}"
        )
        system = prompt(library=view.library, tools=view.tool_descriptions, edit_mode=True)
        parts: list[str] = []
        generation = view._begin_edit()
        try:
            async with aclosing(self.stream(messages, system_prompt=system)) as deltas:
                async for delta in deltas:
                    parts.append(delta)
        except (Exception, asyncio.CancelledError) as exc:
            if view._owns_edit(generation, program):
                view.fail_stream(exc)
            raise
        if not view._owns_edit(generation, program):
            raise CompletionError("The OpenUI view changed while the edit was running.")
        patch = "".join(parts)
        view.apply_patch(patch)
        return patch
