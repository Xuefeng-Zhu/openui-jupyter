"""Render the bundled Lucide SVGs with OpenUI's icon name conventions."""

import json
import re
from functools import lru_cache
from html import escape
from importlib.resources import files

from .lang import Element

# Category fallbacks from OpenUI at 1e48099628c80956c88a495553ab64945b6db6cb.
_CATEGORIES = {
    "accessibility": "accessibility",
    "account": "user",
    "animals": "cat",
    "arrows": "arrow-right",
    "brands": "box",
    "buildings": "building",
    "charts": "chart-line",
    "communication": "message-square",
    "connectivity": "wifi",
    "cursors": "mouse-pointer",
    "design": "palette",
    "development": "code",
    "devices": "smartphone",
    "emoji": "smile",
    "files": "file",
    "finance": "dollar-sign",
    "food-beverage": "cooking-pot",
    "gaming": "gamepad",
    "home": "house",
    "layout": "layout",
    "mail": "mail",
    "math": "calculator",
    "medical": "heart-pulse",
    "multimedia": "music",
    "nature": "tree-pine",
    "navigation": "map-pin",
    "notifications": "bell",
    "people": "users",
    "photography": "camera",
    "science": "microscope",
    "seasons": "sun",
    "security": "shield",
    "shapes": "circle",
    "shopping": "shopping-cart",
    "social": "share-2",
    "sports": "trophy",
    "sustainability": "leaf",
    "text": "type",
    "time": "clock",
    "tools": "wrench",
    "transportation": "car",
    "travel": "plane",
    "weather": "cloud",
}


def _word_key(name: str) -> tuple[str, ...]:
    return tuple(sorted(name.split("-")))


@lru_cache(maxsize=1)
def _catalog() -> tuple[dict[str, str], dict[str, str], dict[tuple[str, ...], str]]:
    data = json.loads(files("openui_jupyter").joinpath("data", "lucide-icons.json").read_bytes())
    names = data["names"]
    # Group reordered words the way OpenUI's permutation aliases do. Iterate in
    # Lucide's import-map order so collisions resolve to the same icon.
    permutations = {_word_key(name): icon for name, icon in names.items()}
    return data["icons"], names, permutations


@lru_cache(maxsize=512)
def _resolve(name: str, category: str) -> str:
    _, names, permutations = _catalog()
    base = re.sub(r"[\s_]+", "-", name.strip())
    base = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", base)
    base = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", base)
    base = re.sub(r"([A-Za-z])([0-9])", r"\1-\2", base).lower()
    candidates = (
        name,
        base,
        re.sub(r"([0-9])(?=[0-9])", r"\1-", base),
        re.sub(r"([0-9])x-([0-9])", r"\1x\2", base),
        re.sub(r"([0-9])x-([0-9])", r"\1-x-\2", base),
    )
    for candidate in candidates:
        if icon := names.get(candidate) or permutations.get(_word_key(candidate)):
            return icon
    while "-" in base:
        base = base.rsplit("-", 1)[0]
        if icon := names.get(base) or permutations.get(_word_key(base)):
            return icon
    return names[_CATEGORIES.get(category.strip().lower(), "circle-dot")]


def icon_svg(icon: object, *, decorative: bool = True) -> str:
    if not isinstance(icon, Element) or icon.type != "Icon":
        return ""
    name = icon.props.get("name")
    if not isinstance(name, str):
        return ""
    category = icon.props.get("category")
    resolved = _resolve(name, category if isinstance(category, str) else "")
    icons, _, _ = _catalog()
    accessibility = (
        'aria-hidden="true"'
        if decorative
        else f'role="img" aria-label="{escape(name.strip() or resolved)}"'
    )
    return (
        f'<svg class="openui-icon" data-lucide="{resolved}" {accessibility} focusable="false" '
        'xmlns="http://www.w3.org/2000/svg" width="1em" height="1em" viewBox="0 0 24 24" '
        'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        f'stroke-linejoin="round">{icons[resolved]}</svg>'
    )
