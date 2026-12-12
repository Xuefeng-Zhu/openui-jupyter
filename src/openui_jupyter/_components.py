"""Content, navigation and data-display widgets for the OpenUI library."""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from html import escape
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import ipywidgets as widgets
from markdown_it import MarkdownIt

from ._icons import icon_svg
from ._inputs import FieldLabel
from ._widget_text import widget_text
from .lang import Action, ActionStep, Binding, Element
from .lang.values import string

if TYPE_CHECKING:
    from .render import Renderer, _Path

_PANELS = {"Tabs", "Accordion", "Carousel"}
_CARD_BLOCKS = {
    "SnippetCardBlock",
    "OverviewCardBlock",
    "ContextCardBlock",
    "CompositeCardBlock",
    "VisualCardBlock",
}
_CARD_ITEMS = {kind.removesuffix("Block") + "Item" for kind in _CARD_BLOCKS}
_TONES = {
    "green": "success",
    "red": "danger",
    "gray": "neutral",
    "error": "danger",
    "success": "success",
    "info": "info",
    "warning": "warning",
    "danger": "danger",
}
_ICON_SIZES = {"xs": 12, "s": 14, "sm": 14, "m": 18, "md": 18, "l": 24, "lg": 24, "xl": 32}


def _text(value: Any) -> str:
    return escape(string(value))


@lru_cache(maxsize=1)
def _markdown_parser() -> MarkdownIt:
    return MarkdownIt("commonmark", {"html": False}).enable("table")


def _markdown(value: Any) -> str:
    return _markdown_parser().render(widget_text(value))


def _image(src: Any, alt: Any, *, compact: bool = False) -> str:
    url = string(src)
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if not (
        (parts.scheme in {"http", "https"} and parts.hostname)
        or re.match(r"data:image/(?:png|jpeg|gif|webp|avif);base64,", url, flags=re.I)
    ):
        return ""
    size = " openui-thumbnail" if compact else ""
    return (
        f'<img class="openui-image{size}" src="{escape(url, quote=True)}" '
        f'alt="{_text(alt)}" loading="lazy" referrerpolicy="no-referrer">'
    )


def _tag(value: Any, tone: Any = None, icon: Any = None) -> str:
    color = _TONES.get(tone, "neutral")
    return f'<span class="openui-tag openui-{color}">{icon_svg(icon)}{_text(value)}</span>'


def _heading(title: Any, subtitle: Any, *, compact: bool = False) -> str:
    tag = "h4" if compact else "h3"
    primary = f'<{tag} class="openui-heading">{_text(title)}</{tag}>' if title else ""
    secondary = f'<div class="openui-muted">{_text(subtitle)}</div>' if subtitle else ""
    return primary + secondary


def _stack(view: Renderer, path: _Path, children: tuple[widgets.Widget, ...]) -> widgets.VBox:
    box = view._widget(path, widgets.VBox)
    box.add_class("openui-box")
    view._set_children(box, children)
    return box


def _panels(
    view: Renderer,
    path: _Path,
    kind: str,
    props: Mapping[str, Any],
    form: str | None,
) -> widgets.Widget:
    panel = view._widget(path, widgets.Accordion if kind == "Accordion" else widgets.Tab)
    previous = (
        panel.children[panel.selected_index]
        if panel.selected_index is not None and panel.selected_index < len(panel.children)
        else None
    )
    pages = []
    titles = []
    items = props.get("children" if kind == "Carousel" else "items", ())
    for index, (item, item_path) in enumerate(view._child_paths((*path, "page"), items)):
        if isinstance(item, Element):
            children = view._children((*item_path, "content"), item.props.get("content"), form)
            title = widget_text(item.props.get("trigger")) or f"Page {index + 1}"
        else:
            children = view._children((*item_path, "content"), item, form)
            title = f"Page {index + 1}"
        pages.append(_stack(view, item_path, children))
        titles.append(title)
    with panel.hold_sync():
        view._set_children(panel, tuple(pages))
        for index, title in enumerate(titles):
            panel.set_title(index, title)
        if previous in pages:
            panel.selected_index = pages.index(previous)
        elif pages and kind != "Accordion" and panel.selected_index is None:
            panel.selected_index = 0
    return panel


def _list(
    view: Renderer,
    path: _Path,
    node: Element,
    form: str | None,
) -> widgets.Widget:
    items = []
    for index, (item, item_path) in enumerate(
        view._child_paths((*path, "item"), node.props.get("items", ()))
    ):
        if not isinstance(item, Element):
            continue
        props = item.props
        if node.type == "FollowUpBlock":
            suggestion = view._button(
                item_path, {"label": props.get("text"), "variant": "secondary"}, form
            )
            suggestion._openui_component_id = item.component_id
            items.append(suggestion)
            continue
        if node.type == "Steps":
            markup = _heading(props.get("title"), props.get("details"), compact=True)
            content = (view._html((*item_path, "heading"), markup),)
        else:
            image = props.get("image", {})
            image = _image(image.get("src"), image.get("alt"), compact=True)
            markup = _heading(props.get("title"), props.get("subtitle"), compact=True)
            content = (view._html((*item_path, "heading"), markup),)
            if node.props.get("variant") == "image" and image:
                content = (view._html((*item_path, "image"), image), *content)
            if action := props.get("action"):
                label = props.get("actionLabel") or props.get("title")
                button = view._button(
                    (*item_path, "action"),
                    {
                        "label": label,
                        "action": action,
                        "variant": "secondary",
                    },
                    form,
                )
                button._openui_component_id = item.component_id
                content = (*content, button)
        if node.type == "Steps" or node.props.get("variant", "number") == "number":
            number = view._html(
                (*item_path, "number"), f'<span class="openui-step">{index + 1}</span>'
            )
            content = (number, *content)
        row = view._widget(item_path, widgets.HBox)
        row.add_class("openui-list-row")
        view._set_children(row, content)
        items.append(row)
    return _stack(view, path, tuple(items))


def _block_action(action: Any, item: Element, index: int) -> Any:
    if not isinstance(action, Action):
        return action
    props = item.props
    title = props.get("title")
    if isinstance(title, Element):
        title = title.props.get("text")
    contents = props.get("top", props.get("header", props.get("body")))
    if not title and isinstance(contents, Element):
        title = contents.props.get("title", contents.props.get("value"))
    fields = {"itemIndex": index, "itemId": props.get("id"), "itemTitle": title}
    fields = {key: value for key, value in fields.items() if value is not None}
    steps = []
    for step in action.steps:
        if step.name == "ToAssistant":
            context = step.args[1] if len(step.args) > 1 else {}
            details = dict(context) if isinstance(context, Mapping) else {"context": context}
            step = ActionStep(step.name, (step.args[0], {**details, **fields}), step.params)
        steps.append(step)
    return Action(tuple(steps))


def _cards(
    view: Renderer,
    path: _Path,
    node: Element,
    form: str | None,
) -> widgets.Widget:
    props = node.props
    if node.type in _CARD_ITEMS:
        children = ()
        for key in ("lhs", "rhs", "top", "bottom", "header", "title", "body", "tag"):
            children += view._children((*path, key), props.get(key), form)
        for key, item in props.get("footer", {}).items():
            children += view._children((*path, "footer", key), item, form)
        if image := _image(props.get("bgImageSrc"), props.get("bgImageAlt")):
            children = (view._html((*path, "image"), image), *children)
        widget = _stack(view, path, children)
        widget.add_class("openui-card")
        return widget

    cards = []
    for index, (item, part) in enumerate(
        view._child_paths((*path, "card"), props.get("items", ()))
    ):
        content = view._children((*part, "content"), item, form)
        if isinstance(item, Element) and (action := props.get("action")):
            button = view._button(
                (*part, "open"),
                {
                    "label": "View details",
                    "action": _block_action(action, item, index),
                    "variant": "secondary",
                },
                form,
            )
            content = (*content, button)
        cards.append(_stack(view, part, content))
    block = view._widget(path, widgets.Box)
    block.layout.flex_flow = "row nowrap" if props.get("layout") == "carousel" else "row wrap"
    block.layout.overflow = "auto" if props.get("layout") == "carousel" else ""
    block.add_class("openui-card-block")
    view._set_children(block, tuple(cards))
    return block


def _visual(node: Element) -> str:
    props = node.props
    kind = node.type
    if kind in {"CardHeader", "InlineHeader"}:
        return _heading(
            props.get("title", props.get("heading")),
            props.get("subtitle", props.get("description")),
            compact=kind == "InlineHeader",
        )
    if kind in {"MarkDownRenderer", "TextContent"}:
        size = props.get("size", "")
        large = " openui-large" if size in {"large", "large-heavy"} else ""
        strong = " openui-strong" if size in {"small-heavy", "large-heavy"} else ""
        small = " openui-small" if size in {"small", "small-heavy"} else ""
        markup = _markdown(props.get("textMarkdown", props.get("text")))
        return (
            f'<div class="openui-markdown{large}{strong}{small}">{markup}</div>' if markup else ""
        )
    if kind in {"Image", "ImageBlock"}:
        return _image(props.get("src"), props.get("alt"))
    if kind == "ImageGallery":
        return (
            '<div class="openui-gallery">'
            + "".join(
                _image(item.get("src"), item.get("alt"))
                for item in props.get("images", ())
                if item is not None
            )
            + "</div>"
        )
    if kind == "Tag":
        return _tag(props.get("text"), props.get("variant", props.get("color")), props.get("icon"))
    if kind == "TagBlock":
        return " ".join(_tag(label) for label in props.get("tags", ()) if label is not None)
    if kind == "CodeBlock":
        code = _text(props.get("codeString"))
        language = _text(props.get("language"))
        return f'<pre class="openui-code"><code data-language="{language}">{code}</code></pre>'
    if kind == "Separator":
        css = " openui-vertical" if props.get("orientation") == "vertical" else ""
        return f'<hr class="openui-separator{css}">'
    if kind == "Icon":
        return icon_svg(node, decorative=False)
    if kind in {"ChipItem", "OptionCard"}:
        return icon_svg(props.get("icon", props.get("topContent"))) + _text(
            props.get("label", props.get("title"))
        )
    if kind in {"Text", "BoldText", "Label", "IconText", "ImageText", "ImageTextLarge"}:
        label = props.get("text", props.get("value", props.get("title", props.get("name"))))
        text = _text(label)
        if kind == "BoldText" or props.get("bold") or props.get("variant") == "heading":
            text = f"<strong>{text}</strong>"
        if secondary := props.get("subtext", props.get("subtitle")):
            text += f'<div class="openui-muted">{_text(secondary)}</div>'
        if kind == "IconText":
            tone = _TONES.get(props.get("iconVariant"), "neutral")
            size = _ICON_SIZES.get(props.get("iconSize"), 18)
            layout = " openui-icon-text-vertical" if props.get("layout") == "vertical" else ""
            return (
                f'<div class="openui-icon-text{layout}">'
                f'<span class="openui-icon-badge openui-{tone}" style="font-size:{size}px">'
                f"{icon_svg(props.get('icon'))}</span><div>{text}</div></div>"
            )
        return _image(props.get("src"), props.get("alt"), compact=kind == "ImageText") + text
    if kind in {"Metric", "MetricIndicatorInline", "MetricIndicatorWithStrikethrough"}:
        label = (
            f'<div class="openui-muted">{_text(props.get("label"))}</div>'
            if props.get("label")
            else ""
        )
        value = f'<strong class="openui-metric">{_text(props.get("value"))}</strong>'
        previous = (
            f' <s class="openui-muted">{_text(props["previousValue"])}</s>'
            if props.get("previousValue")
            else ""
        )
        subtext = (
            f'<div class="openui-muted">{_text(props["subtext"])}</div>'
            if props.get("subtext")
            else ""
        )
        trend = props.get("trend", {})
        if trend.get("direction") == "up":
            subtext += _tag(f"↑ {string(trend.get('value'))}", "success")
        elif trend.get("direction") == "down":
            subtext += _tag(f"↓ {string(trend.get('value'))}", "danger")
        return label + value + previous + subtext
    return _text(props.get("text", props.get("label", props.get("title", props.get("value")))))


def render_component(
    view: Renderer,
    path: _Path,
    node: Element,
    form: str | None,
) -> widgets.Widget:
    props = node.props
    kind = node.type
    if kind in _PANELS:
        return _panels(view, path, kind, props, form)
    if kind in {"Steps", "ListBlock", "FollowUpBlock"}:
        return _list(view, path, node, form)
    if kind in _CARD_BLOCKS | _CARD_ITEMS:
        return _cards(view, path, node, form)
    if kind in {"IconButton", "FollowUpItem"}:
        label = props.get("name", props.get("text"))
        button_props = {**props, "label": label}
        if kind == "IconButton" and (svg := icon_svg(props.get("icon"))):
            button = view._button((*path, "button"), button_props, form)
            button._openui_component_id = node.component_id
            button.tooltip = widget_text(label)
            wrapper = view._with_icon(path, button, svg)
            wrapper.add_class("openui-icon-only")
            return wrapper
        return view._button(path, button_props, form)
    if kind == "FormControl":
        field_label = FieldLabel(string(props.get("label")), string(props.get("hint")))
        label = view._html((*path, "label"), _heading(field_label.text, None, compact=True))
        controls = view._children(
            (*path, "input"), props.get("input"), form, field_label=field_label
        )
        hint = ()
        if props.get("hint"):
            hint = (
                view._html(
                    (*path, "hint"), f'<small class="openui-muted">{_text(props["hint"])}</small>'
                ),
            )
        box = _stack(view, path, (label, *controls, *hint))
        box.add_class("openui-form-control")
        return box
    if kind in {"TabItem", "AccordionItem"}:
        return _stack(view, path, view._children((*path, "content"), props.get("content"), form))
    if kind == "Modal":
        children = ()
        visible = view.runtime.read(props.get("open")) is True
        if visible:
            title = view._html((*path, "title"), _heading(props.get("title"), None))
            title.add_class("openui-modal-title")
            content = view._children((*path, "content"), props.get("children"), form)
            dismiss = ()
            if isinstance(binding := props.get("open"), Binding):
                action = Action((ActionStep("Set", (binding.name, binding.write_value(False))),))
                close = view._button(
                    (*path, "close"), {"label": "Close", "action": action, "variant": "secondary"},
                    form, validate=False,
                )
                close.add_class("openui-modal-close")
                dismiss = (close,)
            children = (title, *content, *dismiss)
        widget = _stack(view, path, children)
        widget.add_class("openui-card")
        widget.add_class("openui-modal")
        view._toggle_class(widget, "openui-modal-open", visible)
        size = props.get("size", "md")
        for option in ("sm", "md", "lg"):
            view._toggle_class(widget, f"openui-modal-{option}", size == option)
        widget.layout.display = "" if visible else "none"
        return widget
    if kind in {"Callout", "TextCallout"}:
        visible = props.get("visible")
        variant = _TONES.get(props.get("variant"), "neutral")
        markup = _heading(props.get("title"), None, compact=True) + _markdown(
            props.get("description")
        )
        banner = view._html(
            path, f'<div class="openui-callout openui-{variant}" role="status">{markup}</div>'
        )
        show = visible is None or view.runtime.read(visible) in (True, "true")
        if show and isinstance(visible, Binding):
            view._dismiss_later(path, visible)
        else:
            view._cancel_dismissal(path)
        banner.layout.display = "" if show else "none"
        return banner
    if kind == "EntityList":
        rows = [props.get("header"), *props.get("rows", ()), props.get("footer")]
        markup = "".join(
            f'<div class="openui-entity"><dt>{_text(item.get("left"))}</dt><dd>{_text(item.get("right"))}</dd></div>'
            for item in rows
            if item is not None
        )
        return view._html(path, f"<dl>{markup}</dl>")
    return view._html(path, _visual(node))
