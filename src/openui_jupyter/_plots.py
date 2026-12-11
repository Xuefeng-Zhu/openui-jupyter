"""OpenUI charts backed by bqplot or a Matplotlib display widget."""

from __future__ import annotations

import math
from base64 import b64encode
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from typing import TYPE_CHECKING, Any

import ipywidgets as widgets

from ._theme import DARK_CHART, LIGHT_CHART, ChartColors
from ._widget_text import widget_text
from .lang import Element

if TYPE_CHECKING:
    from .render import Renderer, _Path


CHARTS = {
    "BarChart",
    "HorizontalBarChart",
    "LineChart",
    "AreaChart",
    "PieChart",
    "ScatterChart",
    "RadarChart",
    "RadialChart",
    "SingleStackedBarChart",
}


@dataclass(frozen=True)
class _Series:
    name: str
    x: tuple[Any, ...]
    y: tuple[float, ...]
    sizes: tuple[float, ...] = ()


@dataclass(frozen=True)
class _Chart:
    kind: str
    series: tuple[_Series, ...]
    x_label: str
    y_label: str
    variant: str
    appearance: str
    height: int


def _float(value: Any) -> float:
    return float(value) if isinstance(value, (float, int)) and math.isfinite(value) else math.nan


def _chart(node: Element) -> _Chart:
    props = node.props
    kind = node.type
    labels = tuple(map(widget_text, props.get("labels", ())))
    series = []
    if kind == "ScatterChart":
        for item in props.get("datasets", ()):
            if not isinstance(item, Element):
                continue
            points = [
                point.props for point in item.props.get("points", ()) if isinstance(point, Element)
            ]
            coordinates = [
                (_float(point.get("x")), _float(point.get("y")), _float(point.get("z")))
                for point in points
            ]
            coordinates = [
                (x, y, z) for x, y, z in coordinates if math.isfinite(x) and math.isfinite(y)
            ]
            if coordinates:
                x, y, z = map(tuple, zip(*coordinates, strict=True))
                sizes = tuple(size if math.isfinite(size) and size > 0 else 4.0 for size in z)
                series.append(_Series(widget_text(item.props.get("name")), x, y, sizes))
    elif kind in {"PieChart", "RadialChart", "SingleStackedBarChart"}:
        pairs = tuple(zip(labels, map(_float, props.get("values", ()))))
        pairs = tuple((label, val) for label, val in pairs if math.isfinite(val))
        if pairs:
            if kind == "SingleStackedBarChart":
                series = [_Series(label, ("",), (value,)) for label, value in pairs]
            else:
                series = [
                    _Series(
                        "",
                        tuple(label for label, _ in pairs),
                        tuple(max(0, val) for _, val in pairs),
                    )
                ]
    else:
        for item in props.get("series", ()):
            if isinstance(item, Element):
                values = tuple(map(_float, item.props.get("values", ())))[: len(labels)]
                if values:
                    values += (math.nan,) * (len(labels) - len(values))
                    series.append(_Series(widget_text(item.props.get("category")), labels, values))
    return _Chart(
        kind,
        tuple(series),
        widget_text(props.get("xLabel")),
        widget_text(props.get("yLabel")),
        widget_text(props.get("variant")),
        widget_text(props.get("appearance")),
        int(props.get("height", 300)),
    )


@lru_cache(maxsize=1)
def _bqplot():
    try:
        import bqplot
    except ImportError:
        return None
    return bqplot


def render_chart(view: Renderer, path: _Path, node: Element) -> widgets.Widget:
    chart = _chart(node)
    colors = DARK_CHART if view._dark_chart_theme else LIGHT_CHART
    # Keep the same chart widget alive through data and title updates.
    bqplot = _bqplot()
    if bqplot is not None and chart.kind not in {"RadarChart", "RadialChart"}:
        return _render_bqplot(view, path, chart, bqplot, colors)
    return _render_matplotlib(view, path, chart, colors)


def _render_bqplot(
    view: Renderer, path: _Path, chart: _Chart, bq: Any, colors: ChartColors,
) -> widgets.Widget:
    figure = view._widget(path, bq.Figure)
    figure.layout.height = f"{max(120, chart.height)}px"
    figure.layout.width = "100%"
    horizontal = chart.kind in {"HorizontalBarChart", "SingleStackedBarChart"}
    scatter = chart.kind == "ScatterChart"
    marks = []
    axes = []
    with figure.hold_sync():
        figure.fig_margin = {"top": 20, "left": 65, "right": 30, "bottom": 55}
        figure.background_style = {"fill": colors.background}
        figure.legend_style = {"fill": colors.background}
        figure.legend_text = {"fill": colors.foreground}
        if chart.kind == "PieChart":
            pie = view._widget((*path, "pie"), bq.Pie)
            series = chart.series[0] if chart.series else _Series("", (), ())
            with pie.hold_sync():
                pie.sizes = series.y if any(series.y) else []
                pie.labels = list(series.x) if any(series.y) else []
                pie.colors = list(colors.marks)
                pie.label_color = colors.foreground
                pie.display_labels = "outside"
                pie.inner_radius = 38 if chart.variant == "donut" else 0
                pie.radius = 85
                pie.start_angle = -90 if chart.appearance == "semiCircular" else 0
                pie.end_angle = 90 if chart.appearance == "semiCircular" else 360
            marks.append(pie)
        else:
            x = view._widget((*path, "x-scale"), bq.LinearScale if scatter else bq.OrdinalScale)
            y = view._widget((*path, "y-scale"), bq.LinearScale)
            scales = {"x": x, "y": y}
            if chart.kind != "SingleStackedBarChart":
                for key, scale, orientation, label in (
                    (
                        "x",
                        x,
                        "vertical" if horizontal else "horizontal",
                        chart.y_label if horizontal else chart.x_label,
                    ),
                    (
                        "y",
                        y,
                        "horizontal" if horizontal else "vertical",
                        chart.x_label if horizontal else chart.y_label,
                    ),
                ):
                    axis = view._widget((*path, key, "axis"), bq.Axis, scale=scale)
                    axis.label = label
                    axis.orientation = orientation
                    axis.color = axis.label_color = colors.foreground
                    axis.grid_color = colors.border
                    axes.append(axis)
            if chart.kind in {"BarChart", "HorizontalBarChart", "SingleStackedBarChart"}:
                # bqplot computes domains when it opens the mark's widget model.
                bars = view._widget((*path, "bars"), bq.Bars, scales=scales)
                stacked = chart.variant == "stacked" or chart.kind == "SingleStackedBarChart"
                values = [
                    [value if math.isfinite(value) else 0.0 for value in series.y]
                    for series in chart.series
                ]
                lower = upper = None
                if values and not stacked:
                    # The grouped bar mark does not include its values in the y domain.
                    lower = min(0.0, min(map(min, values)))
                    upper = max(0.0, max(map(max, values)))
                    if lower == upper:
                        upper = 1.0
                with y.hold_sync():
                    y.min, y.max = lower, upper
                with bars.hold_sync():
                    bars.x = chart.series[0].x if chart.series else []
                    bars.y = values
                    bars.labels = [series.name for series in chart.series]
                    bars.display_legend = len(chart.series) > 1
                    bars.type = "stacked" if stacked else "grouped"
                    bars.orientation = "horizontal" if horizontal else "vertical"
                    bars.colors = list(colors.marks)
                    bars.tooltip = view._widget(
                        (*path, "bar-tooltip"), bq.Tooltip, fields=["x", "y"]
                    )
                marks.append(bars)
            else:
                for index, series in enumerate(chart.series):
                    mark_scales = scales
                    if scatter:
                        size = view._widget((*path, "size", index), bq.LinearScale)
                        mark_scales = {**scales, "size": size}
                    mark = view._widget(
                        (*path, "mark", index), bq.Scatter if scatter else bq.Lines, scales=mark_scales
                    )
                    with mark.hold_sync():
                        mark.x, mark.y = series.x, series.y
                        mark.labels = [series.name]
                        mark.colors = [colors.marks[index % len(colors.marks)]]
                        mark.display_legend = len(chart.series) > 1
                        if scatter:
                            mark.size = series.sizes
                            mark.tooltip = view._widget(
                                (*path, "point-tooltip", index), bq.Tooltip, fields=["x", "y"]
                            )
                        else:
                            mark.interpolation = {"step": "step-after", "natural": "basis"}.get(
                                chart.variant, "linear"
                            )
                            if chart.kind == "AreaChart":
                                mark.fill = "bottom"
                                mark.fill_opacities = [0.2]
                    marks.append(mark)
        figure.axes = axes
        figure.marks = marks
    return figure


def _render_matplotlib(
    view: Renderer, path: _Path, chart: _Chart, colors: ChartColors,
) -> widgets.Output:
    output = view._widget(path, widgets.Output)
    key = (chart, colors)
    if getattr(output, "_openui_chart", None) == key:
        return output
    if not chart.series:
        output.outputs = ()
        output._openui_chart = key
        return output

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    polar = chart.kind in {"RadarChart", "RadialChart"}
    figure = Figure(
        figsize=(7, max(chart.height, 120) / 100), layout="constrained", facecolor=colors.background,
    )
    ax = figure.add_subplot(projection="polar" if polar else None)
    ax.set_facecolor(colors.background)
    ax.tick_params(colors=colors.foreground, grid_color=colors.border)
    for spine in ax.spines.values():
        spine.set_color(colors.border)
    kind = chart.kind
    horizontal = kind in {"HorizontalBarChart", "SingleStackedBarChart"}
    if kind == "PieChart":
        series = chart.series[0]
        if sum(series.y) > 0:
            values, labels = series.y, series.x
            if chart.appearance == "semiCircular":
                values, labels = (*values, sum(values)), (*labels, "")
            palette = [colors.marks[index % len(colors.marks)] for index in range(len(values))]
            if chart.appearance == "semiCircular":
                palette[-1] = "none"
            ax.pie(
                values,
                labels=labels,
                colors=palette,
                textprops={"color": colors.foreground},
                startangle=0,
                wedgeprops={
                    "width": 0.55 if chart.variant == "donut" else 1,
                },
            )
            if chart.appearance == "semiCircular":
                ax.set_ylim(-0.1, 1.2)
    elif kind == "ScatterChart":
        for index, series in enumerate(chart.series):
            max_size = max(series.sizes)
            ax.scatter(
                series.x,
                series.y,
                s=[15 + 70 * val / max_size for val in series.sizes],
                label=series.name,
                color=colors.marks[index % len(colors.marks)],
            )
    else:
        labels = chart.series[0].x
        positions = list(range(len(labels)))
        if polar:
            positions = [i * math.tau / len(labels) for i in positions]
        stacked = chart.variant == "stacked" or kind == "SingleStackedBarChart"
        positive, negative = [0.0] * len(positions), [0.0] * len(positions)
        for index, series in enumerate(chart.series):
            color = colors.marks[index % len(colors.marks)]
            values = series.y
            if kind in {"BarChart", "HorizontalBarChart", "SingleStackedBarChart", "RadialChart"}:
                width = 0.8 if stacked else 0.8 / len(chart.series)
                locations = positions
                offsets = [0.0] * len(positions)
                if stacked:
                    for i, val in enumerate(values):
                        if math.isfinite(val):
                            bases = positive if val >= 0 else negative
                            offsets[i] = bases[i]
                            bases[i] += val
                else:
                    shift = (index - (len(chart.series) - 1) / 2) * width
                    locations = [pos + shift for pos in positions]
                if horizontal:
                    ax.barh(
                        locations,
                        values,
                        height=width,
                        left=offsets,
                        label=series.name,
                        color=color,
                    )
                else:
                    ax.bar(
                        locations,
                        values,
                        width=width,
                        bottom=offsets,
                        label=series.name,
                        color=color,
                    )
            else:
                x, y = positions, values
                if kind == "RadarChart":
                    x, y = [*positions, positions[0]], (*values, values[0])
                    ax.fill(x, y, color=color, alpha=0.15)
                style = "steps-post" if chart.variant == "step" else "default"
                ax.plot(x, y, color=color, label=series.name, drawstyle=style)
                if kind == "AreaChart":
                    ax.fill_between(
                        x,
                        y,
                        alpha=0.22,
                        color=color,
                        step="post" if chart.variant == "step" else None,
                    )
        if horizontal:
            ax.set_yticks(positions, labels)
            ax.invert_yaxis()
        else:
            ax.set_xticks(positions, labels, rotation=25 if len(labels) > 5 and not polar else 0)
    ax.set_xlabel(chart.x_label, color=colors.foreground)
    ax.set_ylabel(chart.y_label, color=colors.foreground)
    if len(chart.series) > 1 and any(series.name for series in chart.series):
        ax.legend(loc="best", facecolor=colors.background, labelcolor=colors.foreground)
    if not polar and kind != "PieChart":
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(axis="x" if horizontal else "y", alpha=0.2)
        ax.set_axisbelow(True)
    data = BytesIO()
    FigureCanvasAgg(figure).print_png(data)
    output.outputs = (
        {
            "output_type": "display_data",
            "data": {"image/png": b64encode(data.getvalue()).decode("ascii")},
            "metadata": {"image/png": {"alt": kind}},
        },
    )
    output._openui_chart = key
    return output
