"""Optional offline replay against live ipywidgets in JupyterLab."""

import json
import os
import socket
import subprocess
import sys
import time
from contextlib import suppress
from textwrap import dedent
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

import pytest

REPLAY = dedent(r'''
    import ipywidgets as widgets
    from IPython.display import display
    from openui_jupyter._browser import BrowserBehavior
    from openui_jupyter.render import Renderer

    control = widgets.Button(description="Next frame")
    models = widgets.HTML()
    theme = widgets.HTML()
    calls = []

    def fetch():
        calls.append("fetch")
        return "Query loaded"

    view = Renderer(tools={"fetch": fetch})
    view.push("""
    root = Stack([late, text, link, form, TextContent(data), Table([Col("Status", ["OK"])]),
        Button("Open details", @Set($show, true)), modal, roster])
    modal = Modal("Details", $show, [Form("dialog", Buttons([]), [Input("Comment")])])
    roster = EditableTable("roster", [{type: "text", key: "name", header: "Name"}],
        [{id: "r1", values: ["Ada"]}])
    $show = false
    link = TextContent("[Keep focus](https://example.test)")
    form = Form("profile", Buttons([Button("Save")]), [name, team])
    name = FormControl("Display name", Input("user", "", "text", {required: true}), "Use full name")
    team = FormControl("Support team", Select("team", [SelectItem("Ops", "ops")]), "Choose a team")
    data = Query("fetch", {}, "Waiting for query")
    text = TextContent("Growing""")

    stages = iter([
        lambda: view.push(' text")\n'),
        lambda: view.push('late = TextContent("Late sibling")\n'),
        view.end,
    ])

    def snapshot():
        contents = view.children[-1].children
        heading = next(w for w in contents if w._openui_component_id == "text")
        form = next(w for w in contents if w._openui_component_id == "form")
        save, = form.children[-1].children
        models.value = (
            f'<div data-testid="models" data-heading="{heading.model_id}" '
            f'data-save="{save.model_id}">Tool calls so far: {len(calls)}</div>'
        )

    def advance(_):
        next(stages)()
        snapshot()

    control.on_click(advance)
    snapshot()
    browser, = [widget for widget in view.children if isinstance(widget, BrowserBehavior)]

    def theme_changed(_change):
        theme.value = f'<div data-testid="chart-theme">{"dark" if browser.dark else "light"}</div>'

    browser.observe(theme_changed, names="dark")
    theme_changed(None)
    display(view, control, models, theme)
''').lstrip()


@pytest.fixture
def lab_url(tmp_path):
    nbformat = pytest.importorskip("nbformat")
    pytest.importorskip("jupyterlab")
    pytest.importorskip("jupyterlab_widgets")
    pytest.importorskip("ipykernel")
    notebook = nbformat.v4.new_notebook(
        cells=[nbformat.v4.new_code_cell(REPLAY)],
        metadata={
            "kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
        },
    )
    nbformat.write(notebook, tmp_path / "replay.ipynb")
    token = uuid4().hex
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    settings = tmp_path / "settings"
    notifications = settings / "@jupyterlab" / "apputils-extension"
    notifications.mkdir(parents=True)
    (notifications / "notification.jupyterlab-settings").write_text(
        json.dumps({"fetchNews": "false", "checkForUpdates": False}), encoding="utf-8"
    )
    log_path = tmp_path / "jupyterlab.log"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    opener = build_opener(ProxyHandler({}))
    status = Request(f"{base}/api/status", headers={"Authorization": f"token {token}"})
    env = {name: value for name, value in os.environ.items() if not name.lower().endswith("_proxy")}
    env["JUPYTER_RUNTIME_DIR"] = str(runtime)
    env["JUPYTERLAB_SETTINGS_DIR"] = str(settings)
    env["JUPYTERLAB_WORKSPACES_DIR"] = str(tmp_path / "workspaces")
    with log_path.open("w") as log:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "jupyterlab",
                "--no-browser",
                "--ServerApp.ip=127.0.0.1",
                f"--ServerApp.port={port}",
                "--ServerApp.port_retries=0",
                f"--ServerApp.root_dir={tmp_path}",
                f"--IdentityProvider.token={token}",
                "--LabApp.extension_manager=readonly",
                "--LabApp.expose_app_in_browser=True",
            ],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 60
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    with opener.open(status, timeout=1) as response:
                        json.load(response)
                    break
                except (URLError, TimeoutError):
                    time.sleep(0.15)
            else:
                pytest.fail(f"JupyterLab did not start.\n{log_path.read_text()}")
            yield f"{base}/lab/tree/replay.ipynb?token={token}", log_path, token
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@pytest.fixture
def chromium_page():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as api:
        try:
            browser = api.chromium.launch(args=["--no-proxy-server"])
        except playwright.Error as error:
            message = str(error)
            if any(hint in message for hint in ("Executable doesn't exist", "shared libraries")):
                pytest.skip("Playwright Chromium or its system libraries are unavailable")
            raise
        with browser:
            yield browser.new_page(), playwright.expect


@pytest.mark.browser
def test_stream_frames_widget_identity_focus_query_and_keyboard(chromium_page, lab_url):
    page, expect = chromium_page
    url, server_log, token = lab_url
    browser_log = []
    page.on("pageerror", lambda error: browser_log.append(str(error)))
    page.on("console", lambda msg: browser_log.append(msg.text) if msg.type == "error" else None)
    try:
        _replay_notebook(page, expect, url)
        assert not browser_log, "Browser reported errors during replay"
    except Exception as error:
        kernel = None
        with suppress(Exception):
            kernel = page.evaluate("""() => {
                const context = window.jupyterapp?.shell.currentWidget?.sessionContext;
                return { path: context?.path, ready: context?.isReady,
                    status: context?.session?.kernel?.status,
                    connection: context?.session?.kernel?.connectionStatus };
            }""")
        log = "\n".join(browser_log[-30:])
        server = "\n".join(server_log.read_text(encoding="utf-8").splitlines()[-30:])
        detail = f"Kernel {kernel}\nBrowser errors\n{log}\nServer log\n{server}"
        raise AssertionError(detail.replace(token, "[token]")) from error


def _replay_notebook(page, expect, url):
    page.goto(url)
    page.wait_for_function(
        """() => {
            const context = window.jupyterapp?.shell.currentWidget?.sessionContext;
            const kernel = context?.session?.kernel;
            return context?.path === "replay.ipynb" && context.isReady &&
                kernel?.connectionStatus === "connected" && kernel.status === "idle";
        }""",
        timeout=60_000,
    )
    editor = page.locator(".jp-CodeCell .jp-InputArea-editor").first
    editor.click()
    page.keyboard.press("Control+Enter")

    ui = page.locator(".openui-renderer")
    heading = ui.get_by_text("Growing", exact=True)
    expect(heading).to_be_visible(timeout=20_000)
    save = ui.get_by_role("button", name="Save", exact=True)
    expect(save).to_be_disabled()
    expect(ui.get_by_text("Waiting for query")).to_be_visible()
    expect(ui.get_by_text("Late sibling")).to_have_count(0)
    models = page.get_by_test_id("models")
    expect(models).to_have_text("Tool calls so far: 0")
    model_ids = {name: models.get_attribute(name) for name in ("data-heading", "data-save")}
    assert all(model_ids.values())
    next_frame = page.get_by_role("button", name="Next frame")

    link = ui.get_by_role("link", name="Keep focus")
    link.focus()
    expect(link).to_be_focused()
    next_frame.dispatch_event("click")
    expect(ui.get_by_text("Growing text", exact=True)).to_be_visible()
    expect(ui.get_by_text("Late sibling")).to_have_count(0)
    expect(link).to_be_focused()

    next_frame.dispatch_event("click")
    late = ui.get_by_text("Late sibling")
    expect(late).to_be_visible()
    expect(link).to_be_focused()
    assert late.evaluate("(item) => item.getBoundingClientRect().top") < (
        ui.get_by_text("Growing text", exact=True).evaluate(
            "(item) => item.getBoundingClientRect().top"
        )
    )
    expect(models).to_have_text("Tool calls so far: 0")
    expect(ui.get_by_text("Waiting for query")).to_be_visible()
    expect(save).to_be_disabled()

    next_frame.click()
    expect(ui.get_by_text("Query loaded")).to_be_visible()
    expect(next_frame).to_be_focused()
    expect(ui.get_by_text("Waiting for query")).to_have_count(0)
    expect(save).to_be_enabled()
    for name, model_id in model_ids.items():
        expect(models).to_have_attribute(name, model_id)

    name = ui.get_by_role("textbox", name="Display name Use full name")
    team = ui.get_by_role("combobox", name="Support team Choose a team")
    expect(ui.get_by_role("columnheader", name="Status")).to_have_attribute("scope", "col")
    name.focus()
    page.keyboard.press("Tab")
    expect(team).to_be_focused()
    page.keyboard.press("Tab")
    expect(save).to_be_focused()
    page.keyboard.press("Space")
    alert = ui.get_by_role("alert")
    expect(alert).to_be_visible()
    expect(
        ui.get_by_role("textbox", name=f"Display name Use full name {alert.inner_text()}")
    ).to_be_visible()

    open_details = ui.get_by_role("button", name="Open details")
    open_details.click()
    dialog = ui.get_by_role("dialog", name="Details")
    expect(dialog).to_be_focused()
    expect(dialog).to_have_attribute("aria-modal", "true")
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("textbox", name="Comment")).to_be_focused()
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("button", name="Close")).to_be_focused()
    page.keyboard.press("Tab")
    expect(dialog.get_by_role("textbox", name="Comment")).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(open_details).to_be_focused()

    editor = ui.get_by_role("textbox", name="Name, row r1")
    save_changes = ui.get_by_role("button", name="Save Changes")
    expect(save_changes).to_be_disabled()
    editor.fill("Ava")
    expect(save_changes).to_be_enabled()
    save_changes.click()
    expect(save_changes).to_be_disabled()

    page.evaluate("() => { document.body.dataset.jpThemeLight = 'false'; }")
    expect(page.get_by_test_id("chart-theme")).to_have_text("dark")
    page.evaluate("() => { document.body.dataset.jpThemeLight = 'true'; }")
    expect(page.get_by_test_id("chart-theme")).to_have_text("light")


""
