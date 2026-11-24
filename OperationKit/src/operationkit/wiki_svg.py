"""Generic, deterministic, class-styled SVG canvas primitives for Operation wikis.

Styling is class-only (``d-lane``, ``d-box*``, ``d-edge*``, ``d-label*``); colors live
in ``wiki_assets/wiki.css``. Adopting Operations or Sites supply their own diagrams via
``WikiConfig(diagrams=...)``.
"""

from __future__ import annotations

import unicodedata
from xml.sax.saxutils import escape, quoteattr

__all__ = [
    "LINE",
    "SIZE",
    "SvgCanvas",
    "clip_edge",
    "fit_text",
    "format_number",
    "text_width",
]

LINE = 18
SIZE = {"d-label": 14, "d-label-strong": 14, "d-label-small": 13}


def format_number(value: float) -> str:
    """Format a coordinate or dimension deterministically with at most one decimal."""
    rounded = round(value, 1)
    return str(int(rounded)) if rounded == int(rounded) else f"{rounded:.1f}"


def text_width(text: str, cls: str = "d-label") -> float:
    """Estimated rendered width in viewBox units."""
    size = SIZE[cls]
    total = 0.0
    for ch in text:
        wide = unicodedata.east_asian_width(ch) in ("W", "F")
        total += size * (1.0 if wide else 0.62)
    return total * (1.06 if cls == "d-label-strong" else 1.0)


def fit_text(text: str, width: float, cls: str = "d-label") -> str:
    """Truncate text with an ellipsis so it fits ``width``."""
    if text_width(text, cls) <= width:
        return text
    while text and text_width(text + "…", cls) > width:
        text = text[:-1]
    return text + "…"


def clip_edge(
    cx: float,
    cy: float,
    w: float,
    h: float,
    tx: float,
    ty: float,
    gap: float = 3.0,
) -> tuple[float, float]:
    """Return the point on a box boundary facing ``(tx, ty)``, inset outward by ``gap``."""
    dx, dy = tx - cx, ty - cy
    if dx == 0 and dy == 0:
        return cx, cy
    t = min((w / 2) / abs(dx) if dx else float("inf"), (h / 2) / abs(dy) if dy else float("inf"))
    length = (dx * dx + dy * dy) ** 0.5
    k = t + gap / length
    return cx + dx * k, cy + dy * k


class SvgCanvas:
    """Deterministic inline ``<svg>`` builder using ``wiki.css`` diagram classes."""

    def __init__(self, name: str, width: int, height: int, title: str) -> None:
        self.name = name
        self.w = width
        self.h = height
        self.title = title
        self.parts: list[str] = []
        self.marker = f"d-arrow-{name}"

    def lane(self, x: float, y: float, w: float, h: float, label: str | None = None) -> None:
        self.parts.append(
            f'<rect class="d-lane" x="{format_number(x)}" y="{format_number(y)}" '
            f'width="{format_number(w)}" height="{format_number(h)}" rx="10"/>'
        )
        if label:
            self.parts.append(
                f'<text class="d-label-small" x="{format_number(x + 12)}" y="{format_number(y + 18)}" '
                f'text-anchor="start" font-size="13">{escape(label)}</text>'
            )

    def rect(self, x: float, y: float, w: float, h: float, *, cls: str = "d-box", rx: int = 4) -> None:
        self.parts.append(
            f'<rect class="{cls}" x="{format_number(x)}" y="{format_number(y)}" '
            f'width="{format_number(w)}" height="{format_number(h)}" rx="{rx}"/>'
        )

    def text(
        self,
        x: float,
        y: float,
        lines: list[tuple[str, str]],
        anchor: str = "middle",
        lh: float = LINE,
    ) -> str:
        """Return a vertically centered block of ``(class, text)`` ``<tspan>`` elements."""
        first = y - (len(lines) - 1) * lh / 2 + 5
        spans = []
        for i, (cls, s) in enumerate(lines):
            dy = "0" if i == 0 else format_number(lh)
            spans.append(
                f'<tspan class="{cls}" x="{format_number(x)}" dy="{dy}" '
                f'font-size="{SIZE[cls]}">{escape(s)}</tspan>'
            )
        return (
            f'<text class="d-label" x="{format_number(x)}" y="{format_number(first)}" '
            f'text-anchor="{anchor}" font-size="14">{"".join(spans)}</text>'
        )

    def box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        lines: list[str],
        cls: str = "d-box",
        href: str | None = None,
        tip: str | None = None,
        strong: bool = True,
        fit: bool = False,
    ) -> None:
        rows: list[tuple[str, str]] = []
        for i, s in enumerate(lines):
            c = "d-label-strong" if (i == 0 and strong) else ("d-label" if i == 0 else "d-label-small")
            if fit:
                s = fit_text(s, w - 12, c)
            elif text_width(s, c) > w - 10:
                raise ValueError(f"{self.name}: text overflows box ({w}): {s!r} ~{text_width(s, c):.0f}")
            rows.append((c, s))
        if len(rows) * LINE > h:
            raise ValueError(f"{self.name}: box too short for {lines!r}")
        body = (
            f'<rect class="{cls}" x="{format_number(x)}" y="{format_number(y)}" '
            f'width="{format_number(w)}" height="{format_number(h)}" rx="8"/>'
            + self.text(x + w / 2, y + h / 2, rows)
        )
        if tip:
            body = f"<title>{escape(tip)}</title>" + body
        if href:
            body = f"<a href={quoteattr(href)}>{body}</a>"
        self.parts.append(body)

    def edge(self, pts: list[tuple[float, float]], dashed: bool = False, arrow: bool = True) -> None:
        d = "M" + " L".join(f"{format_number(px)},{format_number(py)}" for px, py in pts)
        cls = "d-edge d-edge-dashed" if dashed else "d-edge"
        marker = f' marker-end="url(#{self.marker})"' if arrow else ""
        self.parts.append(f'<path class="{cls}" d="{d}" fill="none"{marker}/>')

    def label(self, x: float, y: float, s: str, anchor: str = "middle", cls: str = "d-label-small") -> None:
        if cls not in SIZE:
            raise ValueError(cls)
        self.parts.append(
            f'<text class="{cls}" x="{format_number(x)}" y="{format_number(y)}" '
            f'text-anchor="{anchor}" font-size="{SIZE[cls]}">{escape(s)}</text>'
        )

    def render(self) -> str:
        head = (
            f'<svg xmlns="http://www.w3.org/2000/svg" role="img" viewBox="0 0 {self.w} {self.h}" '
            f'width="100%" preserveAspectRatio="xMidYMid meet">'
            f"<title>{escape(self.title)}</title>"
            f'<defs><marker id="{self.marker}" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto">'
            f'<path class="d-edge" d="M1,1 L9,5 L1,9" fill="none"/></marker></defs>'
        )
        return head + "".join(self.parts) + "</svg>"
