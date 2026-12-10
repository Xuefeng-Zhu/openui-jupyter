import asyncio
import json

import httpx
import ipywidgets as widgets
import pytest
from IPython.core.interactiveshell import InteractiveShell

from openui_jupyter import magic
from openui_jupyter.chat import Chat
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


def test_interrupted_stream_keeps_partial_content_inactive():
    errors = []
    partial = (
        'root = Stack([Button("Wait"), TextContent(report)])\nreport = Query("load", {}, "Preview")'
    )
    calls = []

    def load():
        calls.append("loaded")
        return "Finished"

    def handler(_request):
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, content=event(partial)
        )

    async def run():
        view = Renderer(on_error=errors.append, tools=load)
        try:
            llm = LLM(model="test", transport=httpx.MockTransport(handler))
            with pytest.raises(CompletionError, match="ended before the provider finished"):
                await llm.render(view, "Show a report")
            assert view.stream_status == "failed"
            assert not view.runtime.program.final
            button, content = view.children[-1].children
            assert button.disabled
            assert "Preview" in content.value
            [(failure,)] = errors
            assert failure.source == "stream"
            assert "Response interrupted" in view.children[0].children[0].value
            view.end()
            await view.wait_idle()
            assert not calls

            view.push('root = TextContent("Recovered")')
            view.end()
            assert view.stream_status == "complete"
            assert "Recovered" in view.children[-1].value
            assert errors[-1] == ()
        finally:
            await view.aclose()

    asyncio.run(run())


def test_chat_and_magic_mark_failed_view_for_interrupted_custom_llm(monkeypatch):
    class Interrupted(LLM):
        async def render(self, view, messages, *, system_prompt=None):
            view.push('root = TextContent("Partial answer")')
            raise CompletionError("Connection lost")

    async def chat_turn():
        chat = Chat(llm=Interrupted())
        try:
            with pytest.raises(CompletionError, match="Connection lost"):
                await chat.ask("Show an answer")
            [view] = chat.answers
            assert view.stream_status == "failed"
            assert not chat.messages
            assert not chat.send.disabled
        finally:
            chat.close()

    asyncio.run(chat_turn())

    shown = []
    monkeypatch.setattr(magic, "LLM", Interrupted)
    monkeypatch.setattr(magic, "display", shown.append)
    shell = InteractiveShell.instance()
    magic.OpenUIMagics(shell).openui("", "Show an answer")
    [view] = shown
    try:
        assert view.stream_status == "failed"
        assert "Partial answer" in view.children[-1].value
        [alert] = view.children[0].children
        assert isinstance(alert, widgets.HTML)
        assert "Connection lost" in alert.value
    finally:
        view.close()
