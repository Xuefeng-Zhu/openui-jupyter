"""A notebook chat interface whose assistant turns are interactive OpenUI views."""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Callable, Mapping
from functools import partial
from html import escape
from typing import Any
from urllib.parse import urlsplit

import httpx
import ipywidgets as widgets

from .lang import LibrarySpec
from .lang.syntax import message_content
from .library import Library
from .llm import LLM, CompletionError, Message
from .render import Renderer
from .tools import NotebookTools, Tools

_REQUEST_ERRORS = (CompletionError, httpx.HTTPError, ValueError)


class Chat(widgets.VBox):
    """Chat in a notebook, with optional host handling for links and custom actions."""

    def __init__(
        self,
        *,
        llm: LLM | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
        preset: str | None = None,
        tools: Tools | None = None,
        dataframes: bool = False,
        namespace: Mapping[str, Any] | None = None,
        library: Library | LibrarySpec | None = None,
        on_action: Callable[[dict[str, Any]], Any] | None = None,
    ):
        self._llm = (
            llm
            if llm is not None
            else LLM(
                model=model,
                base_url=base_url,
                api_key=api_key,
                preset=preset,
            )
        )
        self._tools = NotebookTools(tools, dataframes=dataframes, namespace=namespace)
        self._library = library
        self._on_action = on_action
        self._messages: list[Message] = []
        self._answers: list[Renderer] = []
        self._errors: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()
        self._active: asyncio.Task[Any] | None = None
        self._tasks: set[asyncio.Task[Renderer | None]] = set()
        self._history = widgets.VBox()
        self.input = widgets.Text(placeholder="Ask a question", description="Message")
        self.input.layout.flex = "1 1 auto"
        self.send = widgets.Button(description="Send", button_style="primary")
        self.send.layout.width = "auto"
        self.send.on_click(self._submitted)
        self._composer = widgets.HBox((self.input, self.send))
        super().__init__((self._history, self._composer))

    @property
    def messages(self) -> list[Message]:
        """Return the conversation sent to the model, without protocol markers."""
        return [message.copy() for message in self._messages]

    @property
    def answers(self) -> tuple[Renderer, ...]:
        """Return rendered turns in display order."""
        return tuple(self._answers)

    async def ask(self, question: str) -> Renderer:
        """Send a user turn and return its rendered answer when streaming finishes."""
        question = question.strip()
        if not question:
            raise ValueError("Enter a question to start an OpenUI turn.")
        return await self._turn(question, question)

    async def _turn(self, label: str, content: str) -> Renderer:
        async with self._lock:
            if self.comm is None:
                raise ValueError("This chat is closed.")
            self.input.disabled = self.send.disabled = True
            link = widgets.HTML(layout=widgets.Layout(display="none"))
            view = Renderer(
                library=self._library,
                tools=self._tools,
                on_action=partial(self._handle_action, link=link),
            )
            heading = widgets.HTML(f"<p><strong>You</strong> {escape(label)}</p>")
            self._answers.append(view)
            self._history.children = (*self._history.children, heading, view, link)
            if self._errors:
                content += "\nOpenUI errors from the previous answer = " + json.dumps(self._errors)
            user: Message = {"role": "user", "content": content}
            self._active = asyncio.current_task()
            try:
                raw = await self._llm.render(view, [*self._messages, user])
                answer: Message = {"role": "assistant", "content": message_content(raw).strip()}
                self._messages.extend((user, answer))
                self._errors = [error.as_dict() for error in view.runtime.frame.errors]
                return view
            except (Exception, asyncio.CancelledError) as exc:
                view.fail_stream(exc)
                raise
            finally:
                self._active = None
                self.input.disabled = self.send.disabled = False

    async def _handle_action(self, event: dict[str, Any], *, link: widgets.HTML) -> None:
        if event["type"] == "continue_conversation":
            await self._follow_up(event)
        elif self._on_action is not None:
            result = self._on_action(event)
            if inspect.isawaitable(result):
                await result
        elif event["type"] == "open_url":
            self._show_link(link, event["params"].get("url"))

    @staticmethod
    def _show_link(link: widgets.HTML, url: object) -> None:
        if not isinstance(url, str):
            return
        url = url.strip()
        try:
            parts = urlsplit(url)
            allowed = parts.scheme in {"http", "https"} and parts.hostname is not None
        except ValueError:
            return
        if not allowed:
            return
        escaped = escape(url)
        link.value = f'<a href="{escaped}" target="_blank" rel="noopener noreferrer">{escaped}</a>'
        link.layout.display = ""

    async def _follow_up(self, event: dict[str, Any]) -> None:
        label = event["humanFriendlyMessage"]
        context = [f"User clicked: {label}", event["formState"]]
        if "context" in event["params"]:
            context.append(event["params"]["context"])
        content = label + "\ncontext and form values = " + json.dumps(context, ensure_ascii=False)
        await self._widget_turn(label, content)

    async def _widget_turn(self, label: str, content: str) -> Renderer | None:
        try:
            return await self._turn(label, content)
        except _REQUEST_ERRORS:
            # The failed turn already displays the request error.
            return None

    def _submitted(self, _button: widgets.Button) -> None:
        question = self.input.value.strip()
        if not question or self.send.disabled:
            return
        self.input.value = ""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(self._widget_turn(question, question))
        else:
            task = loop.create_task(self._widget_turn(question, question))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def close(self) -> None:
        if getattr(self, "comm", None) is None:
            return
        if self._active is not None:
            self._active.cancel()
        for task in self._tasks:
            task.cancel()
        for widget in self._history.children:
            widget.close()
        for widget in (self._history, self._composer, self.input, self.send):
            widget.close()
        super().close()
