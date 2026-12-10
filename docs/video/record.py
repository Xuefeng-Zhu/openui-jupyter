"""Record the demo notebook in headless JupyterLab with Playwright."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from playwright.async_api import Locator, Page, async_playwright, expect

HERE = Path(__file__).resolve().parent
FRAME = {"width": 1920, "height": 1080}
TOKEN = "local-video-capture"
LIVE_LABEL = "Live · Nebius Qwen3-30B"
LIVE_MODEL = "Qwen/Qwen3-30B-A3B-Instruct-2507"
LIVE_DASHBOARD = """Build a fulfillment dashboard with KPI cards, a shipment chart, and a hub table.
Emit a Stack with a heading, an OverviewCardBlock, then a row Stack with two Cards.
Define the KPIs first: 1,284 orders shipped, 97.4% on time, and 42 open backlog.
Keep KPI cards to their labels and values, without trends or subtitles.
Use a grouped BarChart titled Daily shipments, 205px tall, with Mon–Fri and
198, 221, 248, 287, 330 orders. Then use a Table titled Shipments by hub with
Oakland 512, Reno 428, and Portland 344. Keep all three sections compact."""
LIVE_CHAT = (
    "Brief tomorrow's 08:00 Reno pickup in two lines and add one @ToAssistant button "
    "to show the shift checklist. Only after the click, show 07:30 capacity, "
    "07:45 manifest, and 08:00 carrier."
)


@contextmanager
def jupyter(work: Path, live: bool = False) -> Iterator[str]:
    notebook_dir = work / "notebook"
    notebook_dir.mkdir(exist_ok=True)
    for name in ("demo-video.ipynb", "replay.py"):
        shutil.copy2(HERE / name, notebook_dir / name)
    if live:
        path = notebook_dir / "demo-video.ipynb"
        notebook = json.loads(path.read_text())
        cells = {cell["id"]: cell for cell in notebook["cells"]}
        setup = cells["setup"]["source"]
        del setup[setup.index('if replay_server := globals().get("replay_server"):\n'):-1]
        setup[setup.index("import os\n")] = "from openui_jupyter.llm import LLM\n"
        cells["stream"]["source"] = ["%%openui\n", *LIVE_DASHBOARD.splitlines(keepends=True)]
        cells["chat"]["source"] = [
            "chat = Chat(llm=LLM(max_tokens=600))\n",
            "display(chat)\n",
            f"await chat.ask({LIVE_CHAT!r});",
        ]
        path.write_text(json.dumps(notebook))
    settings = work / "settings" / "@jupyterlab" / "apputils-extension"
    settings.mkdir(parents=True, exist_ok=True)
    (settings / "notification.jupyterlab-settings").write_text(
        json.dumps({"fetchNews": "false", "checkForUpdates": False, "doNotDisturbMode": True})
    )

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = {
        **{key: value for key, value in os.environ.items()
           if live or not key.lower().endswith("_proxy")},
        "JUPYTER_CONFIG_DIR": str(work / "config"),
        "JUPYTER_DATA_DIR": str(work / "data"),
        "JUPYTER_RUNTIME_DIR": str(work / "runtime"),
        "JUPYTERLAB_SETTINGS_DIR": str(work / "settings"),
        "JUPYTERLAB_WORKSPACES_DIR": str(work / "workspaces"),
    }
    env.pop("OPENUI_API_KEY", None)
    if live:
        bypass = ",".join(filter(None, [
            env.get("no_proxy") or env.get("NO_PROXY"), "localhost", "127.0.0.1",
        ]))
        env.update(
            NO_PROXY=bypass,
            no_proxy=bypass,
            OPENUI_BASE_URL="https://api.tokenfactory.nebius.com/v1/",
            OPENUI_MODEL=LIVE_MODEL,
            OPENUI_API_KEY=os.environ.get("OPENUI_API_KEY") or "proxy",
        )
    log_path = work / "jupyter.log"
    with log_path.open("w") as log:
        server = subprocess.Popen(
            [
                sys.executable, "-m", "jupyterlab", "--no-browser", "--expose-app-in-browser",
                "--LabApp.extension_manager=readonly",
                f"--ServerApp.root_dir={notebook_dir}", "--ServerApp.ip=127.0.0.1",
                f"--ServerApp.port={port}", "--ServerApp.port_retries=0",
                f"--IdentityProvider.token={TOKEN}",
            ],
            stdout=log, stderr=subprocess.STDOUT, env=env,
        )
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            deadline = time.monotonic() + 120
            while server.poll() is None and time.monotonic() < deadline:
                try:
                    with opener.open(f"{base}/api/status?token={TOKEN}", timeout=1):
                        break
                except urllib.error.URLError:
                    time.sleep(0.25)
            else:
                raise RuntimeError(f"JupyterLab did not start. See {log_path}")
            route = "lab/workspaces/video" if live else "lab/tree/demo-video.ipynb"
            query = f"token={TOKEN}&reset" if live else f"token={TOKEN}"
            yield f"{base}/{route}?{query}"
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()


async def run_cell(page: Page, cell_id: str) -> None:
    await page.evaluate(
        """async (id) => {
          const app = window.jupyterapp;
          const notebook = app.shell.currentWidget.content;
          notebook.mode = 'command';
          notebook.deselectAll();
          notebook.activeCellIndex = notebook.widgets.findIndex(cell => cell.model.id === id);
          await app.commands.execute('notebook:run-cell');
          const model = notebook.widgets.find(cell => cell.model.id === id).model;
          const error = model.outputs.toJSON().find(output => output.output_type === 'error');
          if (error) throw new Error(error.ename + ': ' + error.evalue);
        }""",
        cell_id,
    )


class Capture:
    def __init__(self, page: Page):
        self.page = page
        self.start = 0.0

    async def at(self, seconds: float) -> None:
        delay = self.start + seconds - time.monotonic()
        if delay < -0.35:
            raise RuntimeError(f"Capture missed the {seconds:.2f}s cue by {-delay:.2f}s")
        await asyncio.sleep(max(0, delay))

    async def scene(self, name: str, heading: str = "", detail: str = "", caption: str = "") -> None:
        await self.page.evaluate(
            """([name, heading, detail, caption]) => {
              const stage = document.querySelector('#video-stage');
              stage.querySelector('.video-section h1').textContent = heading;
              stage.querySelector('.video-section p').textContent = detail;
              stage.querySelector('.video-caption').textContent = caption;
              stage.querySelector('.video-cursor').hidden = true;
              document.body.dataset.demo = name;
              if (name === 'preroll') {
                const dock = document.querySelector('#jp-main-dock-panel');
                const rect = dock.getBoundingClientRect();
                dock.style.setProperty('--video-panel-left', (1108 - rect.left) + 'px');
                dock.style.setProperty('--video-panel-top', (246 - rect.top) + 'px');
              }
              const panel = window.jupyterapp.shell.currentWidget;
              panel.fit();
              panel.content.node.scrollTop = 0;
              panel.content.node.querySelector('.jp-WindowedPanel-outer')?.scrollTo(0, 0);
            }""",
            [name, heading, detail, caption],
        )
        print(f"Recording {name}", flush=True)

    async def caption(self, text: str) -> None:
        await self.page.locator(".video-caption").evaluate("(el, text) => el.textContent = text", text)

    async def point(self, target: Locator) -> None:
        await target.hover()
        await target.evaluate(
            """el => {
              const rect = el.getBoundingClientRect();
              const cursor = document.querySelector('.video-cursor');
              cursor.style.transform = `translate(${rect.x + rect.width / 2}px, ${rect.y + rect.height / 2}px)`;
              cursor.hidden = false;
            }"""
        )

    async def dashboard(self) -> None:
        page = self.page
        await self.scene(
            "stream", "Stream a\ndashboard", "The cell renders the answer one chunk at a time.",
            "%%openui  ·  Offline response replay",
        )
        await self.at(4.05)
        await run_cell(page, "stream")
        stream = page.locator(".jp-Cell.video-stream .openui-renderer")
        await expect(stream.get_by_text("42", exact=True)).to_be_visible(timeout=7000)
        await expect(stream.get_by_text("Daily shipments", exact=True)).to_have_count(0)
        await expect(stream.get_by_text("Shipments by hub", exact=True)).to_have_count(0)
        await self.caption("01 / KPI cards")
        await expect(stream.get_by_text("Fri", exact=True)).to_be_visible(timeout=7000)
        await expect(stream.get_by_text("Shipments by hub", exact=True)).to_have_count(0)
        await self.caption("02 / Native chart")
        await expect(stream.get_by_text("Portland", exact=True)).to_be_visible(timeout=8000)
        await expect(stream.locator("svg rect.bar")).to_have_count(5)
        await self.caption("03 / Chart and table in the same output")

    async def form(self) -> None:
        page = self.page
        await self.scene(
            "form", "Submit to\nPython", "The form runs a notebook function and exposes its values in state.",
            "OpenUI Form  →  save_note()",
        )
        field = page.get_by_placeholder("Enter a handoff note")
        await self.at(21.6)
        await self.caption("Typing shown at 2×")
        await self.point(field)
        await field.click()
        await field.press_sequentially("Confirm Reno pickup", delay=165)
        await self.at(25.6)
        await self.caption("OpenUI Form  →  save_note()")
        button = page.get_by_role("button", name="Save note")
        await self.point(button)
        await self.at(26.0)
        await button.click()
        await self.at(26.65)
        await run_cell(page, "form-state")
        await expect(page.get_by_text("Python tool received: Confirm Reno pickup", exact=False)).to_be_visible()
        await expect(page.get_by_text("view.state: Confirm Reno pickup", exact=False)).to_be_visible()
        await self.caption("Python receives and prints the form value")

    async def query(self) -> None:
        page = self.page
        await self.scene(
            "query", "Query a\nDataFrame", "A region filter reruns the query against pandas.",
            "Pacific  ·  Oakland and Portland",
        )
        query = page.locator(".jp-Cell.video-query")
        table = query.locator(".openui-table")
        await expect(table.get_by_text("Oakland", exact=True)).to_be_visible()
        await expect(query.locator("svg").get_by_text("Oakland", exact=True)).to_be_visible()
        await self.at(36.0)
        select = query.get_by_role("combobox")
        await self.point(select)
        await select.select_option(label="Mountain")
        await expect(select.locator("option:checked")).to_have_text("Mountain")
        await expect(table.get_by_text("Reno", exact=True)).to_be_visible()
        await expect(query.locator("svg").get_by_text("Salt Lake City", exact=True)).to_be_visible()
        await expect(table.get_by_text("Oakland", exact=True)).to_have_count(0)
        await expect(query.locator("svg rect.bar")).to_have_count(2)
        await self.caption("Mountain  ·  Chart and table refreshed")

    async def chat(self) -> None:
        page = self.page
        await self.scene(
            "chat", "Follow up\nin chat", "The button sends a new turn with the original conversation.",
            "Offline replay  ·  OpenUI chat widget",
        )
        await self.at(44.15)
        await run_cell(page, "chat")
        button = page.get_by_role("button", name="Show the shift checklist")
        await expect(button).to_be_enabled()
        await self.at(47.2)
        await self.point(button)
        await self.at(47.85)
        await button.click()
        await self.caption("@ToAssistant  →  Follow-up turn")
        await expect(page.get_by_text("07:45 · Print the manifest.", exact=False)).to_be_visible()
        await self.caption("@ToAssistant  →  Checklist streamed into chat")


async def record_live(capture: Capture, work: Path, selection: str) -> None:
    page = capture.page
    markers = {}

    def mark(name: str) -> None:
        markers[name] = round(time.monotonic() - capture.start, 3)
        (work / "live-timing.json").write_text(json.dumps(markers, indent=2) + "\n")
        print(f"{markers[name]:.3f}s · {name}", flush=True)

    if selection in ("dashboard", "both"):
        await capture.scene("stream", "Stream a\ndashboard", caption=LIVE_LABEL)
        mark("dashboard-start")
        await asyncio.sleep(1.0)
        mark("dashboard-run")
        await run_cell(page, "stream")
        stream = page.locator(".jp-Cell.video-stream")
        await stream.get_by_text("42", exact=True).first.wait_for(timeout=35_000)
        mark("dashboard-metrics")
        await stream.locator("svg rect.bar").first.wait_for(state="attached", timeout=20_000)
        mark("dashboard-chart")
        await expect(stream.locator("svg rect.bar")).to_have_count(5)
        await stream.locator(".openui-table").get_by_text("Portland", exact=True).wait_for()
        mark("dashboard-table")
        await page.screenshot(path=work / "live-dashboard.png")
        await asyncio.sleep(3)
        mark("dashboard-end")

    if selection in ("chat", "both"):
        await capture.scene("chat", "Follow up\nin chat", caption=LIVE_LABEL)
        mark("chat-start")
        await asyncio.sleep(0.5)
        mark("chat-run")
        await run_cell(page, "chat")
        chat = page.locator(".jp-Cell.video-chat")
        button = chat.get_by_role("button", name=re.compile(r"shift checklist", re.IGNORECASE)).first
        await expect(button).to_be_enabled(timeout=20_000)
        mark("chat-button")
        await capture.point(button)
        await asyncio.sleep(1.5)
        mark("chat-click")
        await button.click()
        checklist = chat.locator(".openui-renderer").nth(1).get_by_text("07:45", exact=False).last
        await checklist.wait_for(timeout=30_000)
        await expect(chat.get_by_role("button", name="Send", exact=True)).to_be_enabled(timeout=15_000)
        mark("chat-checklist")
        await expect(chat.get_by_role("alert")).to_have_count(0)
        await chat.locator(".openui-renderer").nth(1).scroll_into_view_if_needed()
        await page.screenshot(path=work / "live-chat.png")
        await asyncio.sleep(3)
        mark("chat-end")


async def record(url: str, work: Path, preview: bool, live: str | None = None) -> None:
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(args=["--no-proxy-server"])
        record_options = {} if preview else {"record_video_dir": work, "record_video_size": FRAME}
        context = await browser.new_context(viewport=FRAME, **record_options)
        video_start = time.monotonic()
        page = await context.new_page()
        try:
            page.on("pageerror", lambda error: print(f"Browser error: {error}", flush=True))
            print("Loading JupyterLab", flush=True)
            await page.goto(url, wait_until="domcontentloaded", timeout=120_000)
            if live:
                page.on("response", lambda response: print(
                    f"JupyterLab HTTP {response.status}: {response.url.split('?')[0]}", flush=True
                ) if response.status >= 400 else None)
                await page.wait_for_function(
                    "window.jupyterapp?.commands.hasCommand('docmanager:open')",
                    timeout=90_000,
                )
                print("Opening the demo notebook", flush=True)
                await page.evaluate("""() => {
                    const app = window.jupyterapp;
                    void app.commands.execute('docmanager:open', {path: 'demo-video.ipynb'});
                }""")
                await page.wait_for_function("""() => {
                    const app = window.jupyterapp;
                    const panel = Array.from(app.shell.widgets('main')).find(
                        widget => widget.context?.path === 'demo-video.ipynb'
                    );
                    if (panel?.content?.widgets?.length !== 6) return false;
                    if (app.shell.currentWidget === panel) return true;
                    app.shell.activateById(panel.id);
                    return false;
                }""", polling=250, timeout=60_000)
            else:
                await page.wait_for_function(
                    "window.jupyterapp?.shell.currentWidget?.content?.widgets?.length === 6",
                    timeout=90_000,
                )
            print("Waiting for the notebook kernel", flush=True)
            await page.evaluate(
                """async (markup) => {
                  const app = window.jupyterapp;
                  const panel = app.shell.currentWidget;
                  await panel.context.ready;
                  await panel.sessionContext.ready;
                  app.shell.mode = 'single-document';
                  const notebook = panel.content;
                  notebook.notebookConfig = { ...notebook.notebookConfig, windowingMode: 'none' };
                  for (const [index, name] of ['setup', 'stream', 'form', 'form', 'query', 'chat'].entries()) {
                    notebook.widgets[index].node.classList.add('video-' + name);
                  }
                  const template = document.createElement('template');
                  template.innerHTML = markup;
                  document.body.append(template.content);
                }""",
                (HERE / "stage.html").read_text(),
            )
            print("Preparing the notebook kernel", flush=True)
            await run_cell(page, "setup")
            capture = Capture(page)
            if live:
                await page.add_style_tag(content="""
                    body[data-demo="stream"] .video-stream .cm-editor {
                        max-height: 72px;
                    }
                    body[data-demo="stream"] .video-stream .cm-scroller {
                        overflow: hidden;
                    }
                    body[data-demo="chat"] .video-chat .jp-OutputArea-output p {
                        margin-block: 0.35em;
                    }
                """)
                await capture.scene("preroll")
                capture.start = video_start
                await record_live(capture, work, live)
                return
            await run_cell(page, "form")
            await run_cell(page, "query")
            await expect(page.locator(".openui-table").get_by_text("Oakland", exact=True)).to_be_visible()
            await capture.scene("preroll")
            await asyncio.sleep(1.25)
            await capture.scene("title")
            capture.start = time.monotonic()
            await capture.at(2.8)
            await capture.dashboard()
            if preview:
                for scene in ("stream", "form", "query", "chat"):
                    await capture.scene(scene)
                    if scene == "chat":
                        await run_cell(page, "chat")
                    await page.screenshot(path=work / f"preview-{scene}.png")
                return
            await capture.at(19.6)
            await capture.form()
            await capture.at(32.6)
            await capture.query()
            await capture.at(43.4)
            await capture.chat()
            await capture.at(54.6)
            await capture.scene("coverage")
            await capture.at(63.8)
            await capture.scene("end")
            await capture.at(67.35)
        except Exception:
            with suppress(Exception):
                await page.screenshot(path=work / "capture-error.png", timeout=5000)
            raise
        finally:
            await context.close()
            if page.video is not None:
                await page.video.save_as(work / "capture.webm")
                await page.video.delete()
            await browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="Scratch directory for the capture and server log")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="Take notebook layout screenshots")
    mode.add_argument("--live", choices=("dashboard", "chat", "both"),
                      help="Capture live Nebius shots for the Remotion cut")
    args = parser.parse_args()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    with jupyter(work, live=bool(args.live)) as url:
        asyncio.run(record(url, work, args.preview, args.live))


if __name__ == "__main__":
    main()
