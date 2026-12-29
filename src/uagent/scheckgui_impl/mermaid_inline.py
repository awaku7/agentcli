"""Render Mermaid code fences as local inline PNGs for the desktop GUI."""

from __future__ import annotations

import base64
from collections.abc import Callable
import re
from typing import Any
import xml.etree.ElementTree as ET

_MAX_SOURCE_CHARS = 20_000
_MAX_IMAGE_SIDE = 2048
_MAX_IMAGE_PIXELS = 4_000_000


def load_renderer() -> Callable[[str, str, tuple[str, str] | None], str | None] | None:
    """Load Mermaid support off the UI thread, following optional-install policy."""
    try:
        from ..tools.mermaid_render_tool import _font_file, _load_mermaidx

        engine = _load_mermaidx()
    except Exception:
        return None
    try:
        japanese_font = _font_file("あ")
    except Exception:
        japanese_font = None

    def render(
        source: str, theme: str, contrast_colors: tuple[str, str] | None
    ) -> str | None:
        if not source.strip() or len(source) > _MAX_SOURCE_CHARS:
            return None
        try:
            return _render_png_data_url(
                engine, source, theme, contrast_colors, japanese_font
            )
        except Exception:
            return None

    return render


def _render_png_data_url(
    engine: Any,
    source: str,
    theme: str,
    contrast_colors: tuple[str, str] | None,
    japanese_font: Any = None,
) -> str | None:
    """Render Mermaid SVG, preserving HTML labels and optional system contrast."""
    render_theme = "neutral" if contrast_colors else theme
    diagram = engine.render(source, theme=render_theme)
    from ..tools.mermaid_render_tool import _font_file, _japanese_svg

    if _HAS_JAPANESE.search(source):
        font_path = japanese_font
    else:
        try:
            font_path = _font_file(source)
        except Exception:
            font_path = None
    svg = _japanese_svg(diagram.svg(), font_path)
    if contrast_colors:
        background, foreground = contrast_colors
        svg = _high_contrast_svg(svg, background, foreground)

    size = _svg_viewbox_size(svg)
    if size is None:
        return None
    width, height = size
    scale = min(
        1.0,
        _MAX_IMAGE_SIDE / width,
        _MAX_IMAGE_SIDE / height,
        (_MAX_IMAGE_PIXELS / (width * height)) ** 0.5,
    )
    png = engine.svg_to_png(
        svg,
        width=max(1, round(width * scale)),
        height=max(1, round(height * scale)),
    )
    encoded = base64.b64encode(bytes(png)).decode("ascii")
    return f"data:image/png;base64,{encoded}"


_SVG_NS = "http://www.w3.org/2000/svg"
_XHTML_NS = "http://www.w3.org/1999/xhtml"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_VIEWBOX = re.compile(
    r'\bviewBox\s*=\s*["\']\s*(-?[\d.]+)[ ,]+(-?[\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)'
)
_HC_SHAPES = {"circle", "ellipse", "line", "path", "polygon", "polyline", "rect"}
_HAS_JAPANESE = re.compile(r"[ぁ-ゖァ-ヺ々〆〄]")


def _svg_viewbox_size(svg: str) -> tuple[float, float] | None:
    match = _VIEWBOX.search(svg)
    if match is None:
        return None
    width, height = float(match.group(3)), float(match.group(4))
    if width <= 0 or height <= 0:
        return None
    return width, height


def _css_overrides(
    style: str,
    *,
    fill: str | None = None,
    stroke: str | None = None,
    color: str | None = None,
    background: str | None = None,
) -> str:
    overrides = {
        "fill": fill,
        "stroke": stroke,
        "color": color,
        "background-color": background,
    }
    declarations: dict[str, str] = {}
    for item in style.split(";"):
        name, separator, value = item.partition(":")
        if separator:
            declarations[name.strip().lower()] = value.strip()
    for name, value in overrides.items():
        if value is not None:
            declarations[name] = f"{value} !important"
    return ";".join(f"{name}:{value}" for name, value in declarations.items())


def _high_contrast_svg(svg: str, background: str, foreground: str) -> str:
    """Replace diagram colors with the system's Base/Text palette pair.

    Mermaid class definitions can carry hard-coded colors, including inline
    ``!important`` values. Recolor the generated tree so user-provided styles
    cannot leave text or node borders with insufficient contrast.
    """
    ET.register_namespace("", _SVG_NS)
    ET.register_namespace("xlink", _XLINK_NS)
    ET.register_namespace("html", _XHTML_NS)
    root = ET.fromstring(svg)

    def recolor(
        element: ET.Element,
        in_node: bool = False,
        in_html: bool = False,
        in_edge: bool = False,
        in_marker: bool = False,
    ):
        tag = element.tag.rsplit("}", 1)[-1]
        classes = set(element.attrib.get("class", "").split())
        in_node = in_node or (tag == "g" and "node" in classes)
        in_edge = in_edge or bool(classes & {"edgePath", "edgePaths", "flowchart-link"})
        in_marker = in_marker or tag == "marker" or "arrowheadPath" in classes
        in_html = (
            in_html
            or tag == "foreignObject"
            or element.tag.startswith(f"{{{_XHTML_NS}}}")
        )

        fill = None
        stroke = None
        color = None
        css_background = None
        if tag in _HC_SHAPES:
            if in_node or tag == "rect":
                fill = background
            elif in_marker or tag in {"circle", "ellipse", "polygon"}:
                fill = foreground
            elif tag in {"line", "polyline"} or (tag == "path" and in_edge):
                fill = "none"
            else:
                fill = foreground
            stroke = foreground
        if tag in {"text", "tspan"} or in_html:
            fill = foreground
            color = foreground
            css_background = background if in_html else None

        for attribute, value in (("fill", fill), ("stroke", stroke), ("color", color)):
            if value is not None:
                element.set(attribute, value)
        if (
            fill is not None
            or stroke is not None
            or color is not None
            or css_background
        ):
            element.set(
                "style",
                _css_overrides(
                    element.get("style", ""),
                    fill=fill,
                    stroke=stroke,
                    color=color,
                    background=css_background,
                ),
            )
        for child in element:
            recolor(child, in_node, in_html, in_edge, in_marker)

    recolor(root)
    return ET.tostring(root, encoding="unicode")
