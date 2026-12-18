"""Overlap check on a diagram exported by PowerDesigner as SVG.

PowerDesigner decides where a link's labels finally go (it recomputes them
when a model loads), so the only reliable check is on what it draws.  An SVG
export groups every symbol in an ``<a xlink:href="#ObjectID">``: a class is a
group with a ``<rect>``, a link a group with ``<polyline>`` elements and the
``<text>`` of its labels.  This module reads that file and reports:

* ``label_overlap``   two link labels on top of each other
* ``label_on_class``  a link label over a class box
* ``label_on_line``   a link label crossed by another link's line
* ``line_overlap``    two links running on the same line (collinear overlap)
* ``line_on_class``   a link crossing a class box
* ``class_overlap``   two class boxes on top of each other

Coordinates are SVG pixels.  Pure: no PowerDesigner needed.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

SVG_NS = "{http://www.w3.org/2000/svg}"
XLINK_HREF = "{http://www.w3.org/1999/xlink}href"
CHAR_EM = 0.56        # average Arial character width, in font sizes
ARROW_MAX = 25.0      # polylines shorter than this are arrow heads
TOL = 0.6             # boxes must overlap by more than this (px) to count

Rect = Tuple[float, float, float, float]      # x1, y1, x2, y2


@dataclass
class Label:
    text: str
    box: Rect
    owner: str


@dataclass
class Symbol:
    ident: str
    rect: Optional[Rect] = None
    lines: List[List[Tuple[float, float]]] = field(default_factory=list)
    labels: List[Label] = field(default_factory=list)


def parse_svg(path: str) -> Tuple[List[Symbol], List[Symbol]]:
    """(classes, links) of an exported diagram."""
    root = ET.parse(path).getroot()
    classes, links = [], []
    for n, group in enumerate(root.iter(SVG_NS + "a")):
        ident = (group.get(XLINK_HREF) or f"#g{n}").lstrip("#")
        sym = Symbol(ident)
        for el in group:
            tag = el.tag.replace(SVG_NS, "")
            if tag == "rect" and sym.rect is None:
                x, y = float(el.get("x", 0)), float(el.get("y", 0))
                sym.rect = (x, y, x + float(el.get("width", 0)), y + float(el.get("height", 0)))
            elif tag == "polyline":
                pts = _points(el.get("points", ""))
                # an arrow head is a short 3-point "V"; a short straight link stays
                if len(pts) >= 2 and not (len(pts) == 3 and _length(pts) < ARROW_MAX):
                    sym.lines.append(pts)
            elif tag == "text" and (el.text or "").strip():
                sym.labels.append(Label(el.text.strip(), _text_box(el), ident))
        if sym.rect is not None:
            classes.append(sym)
        elif sym.lines:
            links.append(sym)
    return classes, links


def check_svg(path: str, max_examples: int = 12) -> Dict[str, object]:
    classes, links = parse_svg(path)
    issues: Dict[str, List[str]] = {k: [] for k in (
        "label_overlap", "label_on_class", "label_on_line", "line_overlap",
        "line_on_class", "class_overlap")}
    labels = [lb for lk in links for lb in lk.labels]
    for i, a in enumerate(labels):
        for b in labels[i + 1:]:
            if _overlap(a.box, b.box):
                issues["label_overlap"].append(f"'{a.text}' / '{b.text}'")
    for lb in labels:
        for c in classes:
            if _overlap(lb.box, c.rect):
                issues["label_on_class"].append(f"'{lb.text}' on a class")
                break
        for lk in links:
            if lk.ident != lb.owner and any(_seg_hits_box(p, q, lb.box)
                                            for line in lk.lines
                                            for p, q in zip(line, line[1:])):
                issues["label_on_line"].append(f"'{lb.text}'")
                break
    segs = [(lk.ident, p, q) for lk in links for line in lk.lines for p, q in zip(line, line[1:])]
    for i, (ia, p1, p2) in enumerate(segs):
        for ib, q1, q2 in segs[i + 1:]:
            if ia != ib and _collinear_overlap(p1, p2, q1, q2):
                issues["line_overlap"].append(f"{ia[:8]} / {ib[:8]}")
    for ident, p, q in segs:
        for c in classes:
            if _seg_hits_box(p, q, _shrink(c.rect, 2.0)):
                issues["line_on_class"].append(ident[:8])
                break
    for i, a in enumerate(classes):
        for b in classes[i + 1:]:
            if _overlap(a.rect, b.rect):
                issues["class_overlap"].append(f"{a.ident[:8]} / {b.ident[:8]}")
    counts = {k: len(v) for k, v in issues.items()}
    return {"clean": not any(counts.values()), "counts": counts,
            "examples": {k: v[:max_examples] for k, v in issues.items() if v},
            "classes": len(classes), "links": len(links), "labels": len(labels)}


# ----------------------------------------------------------------------
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _number(text, default: float) -> float:
    """First number in an SVG length such as `10`, `10px` or `1e1`."""
    found = _NUM.search(text or "")
    return float(found.group(0)) if found else default


def _points(text: str) -> List[Tuple[float, float]]:
    nums = [float(v) for v in _NUM.findall(text)]
    return list(zip(nums[0::2], nums[1::2]))


def _length(pts) -> float:
    return sum(abs(q[0] - p[0]) + abs(q[1] - p[1]) for p, q in zip(pts, pts[1:]))


def _text_box(el) -> Rect:
    size = _number(el.get("font-size"), 10.0)
    width = len(el.text.strip()) * CHAR_EM * size
    x, y = float(el.get("x", 0)), float(el.get("y", 0))
    anchor = el.get("text-anchor", "start")
    x1 = x - width / 2 if anchor == "middle" else (x - width if anchor == "end" else x)
    return (x1, y - 0.8 * size, x1 + width, y + 0.2 * size)


def _overlap(a: Rect, b: Rect) -> bool:
    return (min(a[2], b[2]) - max(a[0], b[0]) > TOL and
            min(a[3], b[3]) - max(a[1], b[1]) > TOL)


def _shrink(r: Rect, d: float) -> Rect:
    return (r[0] + d, r[1] + d, r[2] - d, r[3] - d)


def _seg_hits_box(p, q, box: Rect) -> bool:
    """Axis-aligned segments (PD routes are orthogonal) against a box;
    oblique ones are sampled."""
    x1, y1, x2, y2 = box
    if p[0] == q[0]:
        lo, hi = sorted((p[1], q[1]))
        return x1 + TOL < p[0] < x2 - TOL and min(hi, y2) - max(lo, y1) > TOL
    if p[1] == q[1]:
        lo, hi = sorted((p[0], q[0]))
        return y1 + TOL < p[1] < y2 - TOL and min(hi, x2) - max(lo, x1) > TOL
    steps = 20
    for k in range(steps + 1):
        t = k / steps
        x, y = p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])
        if x1 < x < x2 and y1 < y < y2:
            return True
    return False


def _collinear_overlap(p1, p2, q1, q2, tol: float = 1.0) -> bool:
    if p1[0] == p2[0] and q1[0] == q2[0] and abs(p1[0] - q1[0]) <= tol:
        a, b = sorted((p1[1], p2[1]))
        c, d = sorted((q1[1], q2[1]))
        return min(b, d) - max(a, c) > tol
    if p1[1] == p2[1] and q1[1] == q2[1] and abs(p1[1] - q1[1]) <= tol:
        a, b = sorted((p1[0], p2[0]))
        c, d = sorted((q1[0], q2[0]))
        return min(b, d) - max(a, c) > tol
    return False


__all__ = ["check_svg", "parse_svg"]
