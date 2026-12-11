"""Browser behavior shared by the native widget views."""

from pathlib import Path

from anywidget import AnyWidget


class BrowserBehavior(AnyWidget):
    _esm = Path(__file__).with_name("_browser.js")
