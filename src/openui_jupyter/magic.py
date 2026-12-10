"""IPython extension for streaming or rendering an OpenUI notebook cell."""

from __future__ import annotations

import asyncio
from html import escape

import httpx
import ipywidgets as widgets
from IPython.core.error import UsageError
from IPython.core.magic import Magics, cell_magic, magics_class
from IPython.core.magic_arguments import argument, magic_arguments, parse_argstring
from IPython.display import display

from .llm import LLM, PRESETS, CompletionError
from .render import Renderer


@magics_class
class OpenUIMagics(Magics):
    def __init__(self, shell):
        super().__init__(shell)
        self._tasks: set[asyncio.Task[None]] = set()

    @cell_magic
    @magic_arguments()
    @argument("--raw", action="store_true", help="Render literal OpenUI Lang.")
    @argument("--model", help="Override OPENUI_MODEL.")
    @argument(
        "--base-url", "--endpoint", help="OpenAI-compatible base URL, typically ending in /v1."
    )
    @argument("--preset", choices=tuple(PRESETS), help="Use a preset endpoint.")
    @argument("--tools", help="Read Python tools from a notebook variable.")
    @argument("--dataframes", action="store_true", help="Expose DataFrames as query tools.")
    def openui(self, line: str, cell: str) -> None:
        """Render an OpenUI program or stream a generated answer below the cell."""
        args = parse_argstring(self.openui, line)
        namespace = self.shell.user_ns
        if args.tools is not None and args.tools not in namespace:
            raise UsageError(f"No notebook variable named {args.tools!r}.")
        view = Renderer(
            tools=namespace.get(args.tools), dataframes=args.dataframes, namespace=namespace
        )
        if args.raw:
            view.set_response(cell)
            display(view)
            return

        status = widgets.HTML()
        status.layout.display = "none"
        display(widgets.VBox((view, status)))
        llm = LLM(model=args.model, base_url=args.base_url, preset=args.preset)

        async def render() -> None:
            try:
                await llm.render(view, cell)
                await view.wait_idle()
            except (CompletionError, httpx.HTTPError, ValueError) as exc:
                status.value = f'<p role="alert">{escape(str(exc))}</p>'
                status.layout.display = ""

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(render())
        else:
            task = loop.create_task(render())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
