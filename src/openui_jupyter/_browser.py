"""Browser behavior shared by the native widget views."""

from pathlib import Path

from anywidget import AnyWidget
from traitlets import Bool


class BrowserBehavior(AnyWidget):
    _esm = Path(__file__).with_name("_browser.js")
    dark = Bool(False).tag(sync=True)
