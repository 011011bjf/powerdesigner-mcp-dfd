"""Compact grid layout for UML class diagrams (Object-Oriented Models).

PowerDesigner's AutoLayout either spreads classes far apart or bundles links
so that role names and multiplicities land on top of each other.  This layout:

* puts the classes on a tight grid, related classes next to each other
  (greedy placement + swap improvement on link length and crossings);
* attaches every link end to the *left or right side* of its class, on its own
  port: ports are a fixed step apart, enough for the two label lines PD draws
  at an end (multiplicity + role), so end labels never meet;
* routes every link orthogonally through the free corridors between columns
  and rows; each segment gets its own track in its corridor (interval
  colouring), so no two lines ever run on top of each other and no line
  crosses a class;
* sizes every corridor from what it holds: the end labels beside each class
  plus one track per parallel segment - so the diagram is as compact as the
  labels allow.

Units are PowerDesigner's (1/100 mm); y grows downwards here and is flipped
when written to PD.  ``compute_layout`` is pure and testable.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

CHAR_W = 420          # average character width of an end label (10 px Arial, 1 px ~ 75 units)
END_GAP = 1100        # PD starts an end label ~14 px away from the class border
LINE_H = 750          # one 10 px text line, as exported
PORT_STEP = 2 * LINE_H + 400    # two label lines per end plus air
PORT_PAD = 2 * LINE_H + 150     # first port below the class top
TRACK_STEP = 450      # distance between parallel lines in a corridor
TRACK_MARGIN = 450    # free space between a corridor's border and its first track
LABEL_MARGIN = 350    # free space between an end label and the nearest track
MIN_GAP = 1500        # smallest corridor
ASPECT = 1.5          # target columns / rows ratio (landscape page)
CROSS_WEIGHT = 2.0    # cost of one estimated crossing, in grid steps
DETOUR_WEIGHT = 1.0   # cost of a same-row/column link that must go around
MAX_PASSES = 12
WORK_BUDGET = 1_500_000    # crossing tests for the swap improvement (~2 s)


@dataclass
class Box:
    key: Any
    width: float
    height: float
    x: float = 0.0        # left
    y: float = 0.0        # top (y down)
    row: int = -1
    col: int = -1
    grown: bool = False   # height raised to fit its ports


@dataclass
class Edge:
    key: Any
    src: Any
    dst: Any
    src_labels: Tuple[str, ...] = ()   # texts PD draws at the source end
    dst_labels: Tuple[str, ...] = ()
    points: List[Tuple[float, float]] = field(default_factory=list)


@dataclass
class _End:
    edge: Edge
    box: Box
    other: Box
    side: str            # "L" | "R"
    label_w: float
    y: float = 0.0


def label_width(texts: Tuple[str, ...]) -> float:
    longest = max([len(t) for t in texts if t] or [0])
    return END_GAP + longest * CHAR_W if longest else 0.0


# ----------------------------------------------------------------------
# public entry point
# ----------------------------------------------------------------------
def compute_layout(boxes: List[Box], edges: List[Edge], spacing: float = 1.0,
                   columns: Optional[int] = None) -> Dict[str, Any]:
    """Place ``boxes`` and route ``edges`` in place.  ``spacing`` scales every
    gap (use > 1 to air a diagram out); ``columns`` forces the grid width."""
    if not boxes:
        return {"rows": 0, "columns": 0}
    by_key = {b.key: b for b in boxes}
    edges = [e for e in edges if e.src in by_key and e.dst in by_key and e.src != e.dst]
    s = _Scale(spacing)
    _place_grid(boxes, edges, by_key, columns)
    _compact(boxes)
    ends = _assign_sides(edges, by_key)
    _assign_ports(boxes, ends, s)
    routes = _plan_routes(edges, by_key, ends)
    h_tracks = _colour_h(routes)
    geo = _rows(boxes, h_tracks, s)               # final y of rows and row corridors
    v_tracks = _colour_v(routes, ends, geo, s)    # vertical tracks on real heights
    geo.update(_columns(boxes, ends, v_tracks, s))
    _write_points(routes, ends, geo, s)
    return {"rows": geo["rows"], "columns": geo["cols"],
            "width": geo["width"], "height": geo["height"],
            "grown": sum(1 for b in boxes if b.grown)}


class _Scale:
    def __init__(self, k: float):
        k = max(0.5, float(k))
        self.port_step = PORT_STEP * k
        self.port_pad = PORT_PAD
        self.track = TRACK_STEP * k
        self.track_margin = TRACK_MARGIN * k
        self.label_margin = LABEL_MARGIN * k
        self.min_gap = MIN_GAP * k


# ----------------------------------------------------------------------
# 1. grid placement
# ----------------------------------------------------------------------
def _place_grid(boxes, edges, by_key, columns) -> None:
    n = len(boxes)
    cols = columns or max(1, round(math.sqrt(n * ASPECT)))
    rows = max(1, math.ceil(n / cols))
    weight: Dict[Tuple[Any, Any], int] = {}
    for e in edges:
        k = tuple(sorted((e.src, e.dst), key=repr))
        weight[k] = weight.get(k, 0) + 1
    pairs = [(a, b, w) for (a, b), w in weight.items()]
    degree: Dict[Any, int] = {b.key: 0 for b in boxes}
    for a, b, w in pairs:
        degree[a] += w
        degree[b] += w
    cells = [(r, c) for r in range(rows) for c in range(cols)]
    centre = ((rows - 1) / 2, (cols - 1) / 2)
    pos: Dict[Any, Tuple[int, int]] = {}
    taken: Dict[Tuple[int, int], Any] = {}
    for key in _placement_order(boxes, pairs, degree):
        neigh = [(b if a == key else a, w) for a, b, w in pairs if key in (a, b)]
        best = min((c for c in cells if c not in taken),
                   key=lambda c: (sum(w * _dist(c, pos[o]) for o, w in neigh if o in pos),
                                  _dist(c, centre), c))
        pos[key] = best
        taken[best] = key
    _improve(pos, taken, cells, pairs)
    for b in boxes:
        b.row, b.col = pos[b.key]


def _placement_order(boxes, pairs, degree) -> List[Any]:
    """Most connected first, then always the box most tied to those placed."""
    left = {b.key for b in boxes}
    order: List[Any] = []
    names = {b.key: repr(b.key) for b in boxes}
    while left:
        def tie(k):
            return sum(w for a, b, w in pairs if (a == k and b in order) or (b == k and a in order))
        nxt = max(left, key=lambda k: (tie(k), degree[k], names[k]))
        order.append(nxt)
        left.remove(nxt)
    return order


def _dist(a, b) -> float:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _cost(pos, pairs) -> float:
    total = 0.0
    for a, b, w in pairs:
        (ra, ca), (rb, cb) = pos[a], pos[b]
        total += w * (abs(ra - rb) + abs(ca - cb))
        if (ra == rb and abs(ca - cb) > 1) or (ca == cb and abs(ra - rb) > 1):
            total += w * DETOUR_WEIGHT
    segs = [(pos[a], pos[b], a, b) for a, b, _ in pairs]
    for i in range(len(segs)):
        p1, p2, a1, b1 = segs[i]
        for j in range(i + 1, len(segs)):
            q1, q2, a2, b2 = segs[j]
            if {a1, b1} & {a2, b2}:
                continue
            if _cross(p1, p2, q1, q2):
                total += CROSS_WEIGHT
    return total


def _cross(p1, p2, q1, q2) -> bool:
    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 0) - (v < 0)
    o1, o2 = orient(p1, p2, q1), orient(p1, p2, q2)
    o3, o4 = orient(q1, q2, p1), orient(q1, q2, p2)
    return o1 * o2 < 0 and o3 * o4 < 0


def _improve(pos, taken, cells, pairs) -> None:
    """Swap boxes (or move into empty cells) while the cost drops.  A pass
    costs boxes x cells x links^2 crossing tests; large diagrams get fewer
    passes (or none) so the single COM thread is never blocked for long."""
    per_pass = max(1, len(pos) * len(cells) * len(pairs) ** 2)
    passes = min(MAX_PASSES, WORK_BUDGET // per_pass)
    current = _cost(pos, pairs)
    for _ in range(passes):
        better = False
        for key in sorted(pos, key=repr):
            for cell in cells:
                here = pos[key]
                if cell == here:
                    continue
                other = taken.get(cell)
                _swap(pos, taken, key, here, other, cell)
                cost = _cost(pos, pairs)
                if cost < current - 1e-9:
                    current, better = cost, True
                else:
                    _swap(pos, taken, key, cell, other, here)
        if not better:
            return


def _swap(pos, taken, key, here, other, cell) -> None:
    pos[key] = cell
    taken[cell] = key
    if other is None:
        taken.pop(here, None)
    else:
        pos[other] = here
        taken[here] = other


def _compact(boxes) -> None:
    """Drop empty rows and columns."""
    rows = sorted({b.row for b in boxes})
    cols = sorted({b.col for b in boxes})
    rmap = {r: i for i, r in enumerate(rows)}
    cmap = {c: i for i, c in enumerate(cols)}
    for b in boxes:
        b.row, b.col = rmap[b.row], cmap[b.col]


# ----------------------------------------------------------------------
# 2. sides and ports
# ----------------------------------------------------------------------
def _assign_sides(edges, by_key) -> Dict[Tuple[Any, str], _End]:
    ends: Dict[Tuple[Any, str], _End] = {}
    load: Dict[Tuple[Any, str], int] = {}
    same_col = []
    for e in edges:
        a, b = by_key[e.src], by_key[e.dst]
        if a.col == b.col:
            same_col.append(e)
            continue
        sa, sb = ("R", "L") if a.col < b.col else ("L", "R")
        _add_end(ends, load, e, a, b, sa, "src")
        _add_end(ends, load, e, b, a, sb, "dst")
    for e in same_col:                     # both ends on the lighter side
        a, b = by_key[e.src], by_key[e.dst]
        side = min(("R", "L"), key=lambda s: (load.get((a.key, s), 0) + load.get((b.key, s), 0),
                                              s != "R"))
        _add_end(ends, load, e, a, b, side, "src")
        _add_end(ends, load, e, b, a, side, "dst")
    return ends


def _add_end(ends, load, e, box, other, side, which) -> None:
    texts = e.src_labels if which == "src" else e.dst_labels
    ends[(e.key, which)] = _End(e, box, other, side, label_width(texts))
    load[(box.key, side)] = load.get((box.key, side), 0) + 1


def _assign_ports(boxes, ends, s: _Scale) -> None:
    """Fixed-step ports, ordered by where the other end lies (fewer
    crossings); odd columns are shifted half a step so that two facing
    classes never put a port at the same height."""
    groups: Dict[Tuple[Any, str], List[_End]] = {}
    for end in ends.values():
        groups.setdefault((end.box.key, end.side), []).append(end)
    by_key = {b.key: b for b in boxes}
    for (key, _side), items in groups.items():
        box = by_key[key]
        items.sort(key=lambda e: (e.other.row, e.other.col, repr(e.edge.key)))
        phase = s.port_step / 2 if box.col % 2 else 0.0
        need = s.port_pad + phase + (len(items) - 1) * s.port_step + s.port_pad
        if need > box.height:
            box.height = float(math.ceil(need))
            box.grown = True
        for i, end in enumerate(items):
            end.y = s.port_pad + phase + i * s.port_step      # relative to the box top


# ----------------------------------------------------------------------
# 3. routes and tracks
# ----------------------------------------------------------------------
@dataclass
class _Route:
    edge: Edge
    va: int                      # vertical corridor at the source side
    vb: int                      # vertical corridor at the destination side
    h: Optional[int] = None      # horizontal corridor, when one is needed
    tracks: Dict[str, int] = field(default_factory=dict)


def _corridor(box: Box, side: str) -> int:
    return box.col + 1 if side == "R" else box.col


def _plan_routes(edges, by_key, ends) -> List[_Route]:
    routes = []
    h_load: Dict[int, int] = {}
    for e in edges:
        ea, eb = ends[(e.key, "src")], ends[(e.key, "dst")]
        a, b = ea.box, eb.box
        r = _Route(e, _corridor(a, ea.side), _corridor(b, eb.side))
        if r.va != r.vb:
            r.h = _pick_h(a, b, h_load)
            h_load[r.h] = h_load.get(r.h, 0) + 1
        routes.append(r)
    return routes


def _span(a: float, b: float) -> Tuple[float, float]:
    return (a, b) if a <= b else (b, a)


def _pick_h(a: Box, b: Box, load) -> int:
    if a.row == b.row:
        cands = [a.row, a.row + 1]                 # above or below the row
    else:
        lo, hi = sorted((a.row, b.row))
        cands = list(range(lo + 1, hi + 1))        # between the two rows
    return min(cands, key=lambda j: (load.get(j, 0), abs(j - (b.row + (1 if b.row < a.row else 0)))))


def _colour_h(routes) -> Dict[int, int]:
    """Horizontal tracks: a segment spans corridor indexes (va..vb); closed
    intervals, so two segments meeting in one corridor still get two tracks."""
    items: Dict[int, List[Tuple[Tuple[float, float], _Route, str]]] = {}
    for r in routes:
        if r.h is not None:
            items.setdefault(r.h, []).append((_span(r.va, r.vb), r, "h"))
    return _colour(items)


def _colour_v(routes, ends, geo, s: "_Scale") -> Dict[int, int]:
    """Vertical tracks on the real y of ports and horizontal tracks, padded by
    one track step so that parallel lines never touch."""
    items: Dict[int, List[Tuple[Tuple[float, float], _Route, str]]] = {}
    pad = s.track / 2
    for r in routes:
        ya = _port_y(ends[(r.edge.key, "src")], geo)
        yb = _port_y(ends[(r.edge.key, "dst")], geo)
        if r.h is None:
            parts = [(r.va, "va", ya, yb)]
        else:
            yh = _h_y(geo, r.h, r.tracks["h"], s)
            parts = [(r.va, "va", ya, yh), (r.vb, "vb", yh, yb)]
        for corr, tag, y1, y2 in parts:
            lo, hi = _span(y1, y2)
            items.setdefault(corr, []).append(((lo - pad, hi + pad), r, tag))
    return _colour(items)


def _port_y(end: _End, geo) -> float:
    return geo["row_y"][end.box.row] + end.y


def _h_y(geo, corr: int, track: int, s: "_Scale") -> float:
    return geo["h_y"][corr] + s.track_margin + track * s.track


def _colour(items) -> Dict[int, int]:
    counts = {}
    for corr, segs in items.items():
        segs.sort(key=lambda t: (t[0][0], t[0][1], repr(t[1].edge.key)))
        track_end: List[float] = []
        for span, route, tag in segs:
            for t, end in enumerate(track_end):
                if span[0] > end + 1e-6:
                    track_end[t] = span[1]
                    break
            else:
                track_end.append(span[1])
                t = len(track_end) - 1
            route.tracks[tag] = t
        counts[corr] = len(track_end)
    return counts


# ----------------------------------------------------------------------
# 4. coordinates
# ----------------------------------------------------------------------
def _rows(boxes, h_tracks, s: _Scale) -> Dict[str, Any]:
    rows = 1 + max(b.row for b in boxes)
    row_h = [0.0] * rows
    for b in boxes:
        row_h[b.row] = max(row_h[b.row], b.height)
    h_y, row_y, y = [], [], 0.0
    for j in range(rows + 1):
        n = h_tracks.get(j, 0)
        lanes = (n - 1) * s.track + 2 * s.track_margin if n else 0.0
        h_y.append(y)
        y += max(s.min_gap if 0 < j < rows else 0.0, lanes)
        if j < rows:
            row_y.append(y)
            y += row_h[j]
    for b in boxes:
        b.y = float(round(row_y[b.row]))
    return {"rows": rows, "height": y, "h_y": h_y, "row_y": row_y}


def _columns(boxes, ends, v_tracks, s: _Scale) -> Dict[str, Any]:
    cols = 1 + max(b.col for b in boxes)
    col_w = [0.0] * cols
    for b in boxes:
        col_w[b.col] = max(col_w[b.col], b.width)
    # how far end labels stick out of each column, per side
    over = {(c, side): 0.0 for c in range(cols) for side in "LR"}
    for end in ends.values():
        b = end.box
        inset = (col_w[b.col] - b.width) / 2
        need = end.label_w + s.label_margin - inset
        over[(b.col, end.side)] = max(over[(b.col, end.side)], need)
    v_width, v_first = [], []
    for i in range(cols + 1):
        left = over[(i - 1, "R")] if i > 0 else 0.0
        right = over[(i, "L")] if i < cols else 0.0
        n = v_tracks.get(i, 0)
        lanes = (n - 1) * s.track + 2 * s.track_margin if n else 0.0
        width = max(s.min_gap if 0 < i < cols else 0.0, left + right + lanes)
        v_width.append(width)
        v_first.append(left + s.track_margin)
    col_x, v_x, x = [], [], 0.0
    for c in range(cols + 1):
        v_x.append(x)
        x += v_width[c]
        if c < cols:
            col_x.append(x)
            x += col_w[c]
    for b in boxes:
        b.x = float(round(col_x[b.col] + (col_w[b.col] - b.width) / 2))   # whole units: a port
        # half a unit off the border makes PD pull the line to the class centre
    return {"cols": cols, "width": x, "v_x": v_x, "v_first": v_first}


def _write_points(routes, ends, geo, s: _Scale) -> None:
    def vx(corr, track):
        return geo["v_x"][corr] + geo["v_first"][corr] + track * s.track

    def hy(corr, track):
        return _h_y(geo, corr, track, s)

    for r in routes:
        ea, eb = ends[(r.edge.key, "src")], ends[(r.edge.key, "dst")]
        pa = _port_point(ea)
        pb = _port_point(eb)
        xa = vx(r.va, r.tracks["va"])
        if r.h is None:
            pts = [pa, (xa, pa[1]), (xa, pb[1]), pb]
        else:
            xb = vx(r.vb, r.tracks["vb"])
            y = hy(r.h, r.tracks["h"])
            pts = [pa, (xa, pa[1]), (xa, y), (xb, y), (xb, pb[1]), pb]
        r.edge.points = _dedupe(pts)


def _port_point(end: _End) -> Tuple[float, float]:
    b = end.box
    x = b.x if end.side == "L" else b.x + b.width
    return (x, b.y + round(end.y))


def _dedupe(pts):
    out = []
    for p in pts:
        p = (round(p[0]), round(p[1]))
        if not out or out[-1] != p:
            out.append(p)
    # drop middle points of straight runs
    clean = [out[0]]
    for i in range(1, len(out) - 1):
        a, b, c = clean[-1], out[i], out[i + 1]
        if (a[0] == b[0] == c[0]) or (a[1] == b[1] == c[1]):
            continue
        clean.append(b)
    if len(out) > 1:
        clean.append(out[-1])
    return clean


__all__ = ["Box", "Edge", "compute_layout", "label_width"]
