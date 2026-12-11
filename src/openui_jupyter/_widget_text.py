"""Text passed to Jupyter's UTF-8 widget transport."""

import re
from typing import Any

from .lang.values import string

_SURROGATE = re.compile(r"[\ud800-\udfff]")


def widget_text(value: Any) -> str:
    text = string(value)
    if _SURROGATE.search(text):
        # Keep valid pairs and render a replacement glyph for isolated code units.
        return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
    return text
