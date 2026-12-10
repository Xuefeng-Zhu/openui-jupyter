import asyncio
import json

import httpx
import pytest

from openui_jupyter.llm import LLM, CompletionError
from openui_jupyter.render import Renderer


def event(content):
    body = {"choices": [{"index": 0, "delta": {"content": content}}]}
    return f"data: {json.dumps(body)}\r\n\r\n".encode()


def test_framed_sse_renders_live_and_ignores_context(monkeypatch):
    monkeypatch.setenv("OPENUI_API_KEY", "test-key")
    monkeypatch.setenv("OPENUI_MODEL", "test-model")
    monkeypatch.setenv("OPENUI_BASE_URL", "https://example.test/v1/")
    view = Renderer()

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b": heartbeat\r\n\r\n" + event("]]>ope")
            answer = event('nui:content\nroot = Stack([heading])\nheading = TextContent("Ready")\n')
            yield answer[:19]
            yield answer[19:]
            assert view.runtime.frame.root.type == "Stack"
            assert not view.runtime.program.final
            yield event("\n]]>openui:context\nroot = Stack([])\n]]>openui:end\n")
            yield b"data: [DONE]\r\n\r\n"

    def handler(request):
        assert request.url == "https://example.test/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer test-key"
        payload = json.loads(request.content)
        assert payload["model"] == "test-model"
        assert payload["stream"] is True
        assert "Component Signatures" in payload["messages"][0]["content"]
        assert payload["messages"][1] == {"role": "user", "content": "Show a dashboard"}
        return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=Stream())

    async def run():
        try:
            llm = LLM(transport=httpx.MockTransport(handler))
            await llm.render(view, "Show a dashboard")
            assert view.runtime.program.final
            assert len(view.runtime.frame.root.props["children"]) == 1
            assert not view.runtime.frame.errors
        finally:
            await view.aclose()

    asyncio.run(run())


def test_stream_error_from_preset_without_auth(monkeypatch):
    monkeypatch.setenv("OPENUI_BASE_URL", "https://example.test/v1")
    monkeypatch.setenv("OPENUI_API_KEY", "test-key")

    def handler(request):
        assert request.url == "http://localhost:11434/v1/chat/completions"
        assert "Authorization" not in request.headers
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content=b'data: {"error":{"message":"model unavailable"}}\n\n',
        )

    async def run():
        llm = LLM(
            model="local-model", preset="ollama", api_key="", transport=httpx.MockTransport(handler)
        )
        with pytest.raises(CompletionError, match="model unavailable"):
            _ = [delta async for delta in llm.stream("Hello")]

    asyncio.run(run())
