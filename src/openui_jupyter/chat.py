"""A notebook chat interface whose assistant turns are interactive OpenUI views."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from html import escape
from typing import Any

import httpx
import ipywidgets as widgets

from .lang.syntax import message_content
from .llm import LLM, CompletionError, Message
from .render import Renderer
from .tools import NotebookTools, Tools

_REQUEST_ERRORS = (CompletionError, httpx.HTTPError, ValueError)


class Chat(widgets.VBox):
    """Display a chat widget or call await chat.ask(question) from a cell."""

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
            view = Renderer(tools=self._tools, on_action=self._follow_up)
            heading = widgets.HTML(f"<p><strong>You</strong> {escape(label)}</p>")
            status = widgets.HTML(layout=widgets.Layout(display="none"))
            self._answers.append(view)
            self._history.children = (*self._history.children, heading, view, status)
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
            except _REQUEST_ERRORS as exc:
                status.value = f'<p role="alert">{escape(str(exc))}</p>'
                status.layout.display = ""
                raise
            finally:
                self._active = None
                self.input.disabled = self.send.disabled = False

    async def _follow_up(self, event: dict[str, Any]) -> None:
        if event["type"] != "continue_conversation":
            return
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
