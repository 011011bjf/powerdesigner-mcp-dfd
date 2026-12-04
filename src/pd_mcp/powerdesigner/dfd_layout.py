"""Row layout for DFD diagrams.

PowerDesigner's AutoLayout bundles every flow between the same two symbols
into one fan, so their labels land on the same spot.  This layout draws each
process of the diagram as a *row*:

    [entity / outer process copies]  ----lanes---->  [process]  ----lanes---->  [store copies]

* each flow gets its own horizontal lane, so every line is straight and its
  label - which PD centres on the middle of the line, above it, when the
  model loads (live-verified) - has a row of its own;
* a partner that talks to several processes is drawn once per row, as
  graphical synonyms of the same object (the practice A3 recommends: "duplicar
  las entidades ... práctica aceptada en DFD"); the model is unchanged;
* process<->process flows run in a channel beside the column, with room of
  their own so their labels do not meet the lane labels.

Units are PowerDesigner's (1/100 mm); y grows downwards here and is flipped
when written to PD.  ``compute_layout`` is pure and testable; ``apply_layout``
talks to COM.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

CHAR_W = 380          # average character width as PD renders labels/names (measured)
TEXT_PAD = 1400       # horizontal padding inside a node
LANE = 1300           # vertical distance between lanes: one label (~720 high) above each
NODE_PAD = 800        # space between a partner's border and its first/last lane
MARGIN = 1300         # free space on each side of a label
ROW_GAP = 2600        # vertical gap between two process rows
BLOCK_GAP = 1400      # vertical gap between two partner copies in a row
INTERNAL_SLOT = 450   # spacing of process<->process ends at the top of a process
CHANNEL_STEP = 520    # spacing of process<->process channel lines
MIN_W, MIN_H = 6000, 3600
KIND_ORDER = {"outer": 0, "entity": 1, "store": 2}


@dataclass
class Node:
    key: Any
    kind: str          # core | entity | store | outer
    text: str
    width: float = 0
    height: float = 0
    x: float = 0       # left
    y: float = 0       # top (y down)
    side: str = ""
    copy_of: Any = None   # set on graphical synonyms created by the layout
    obj: Any = None       # model object shown; synonyms share it (None = key)

    @property
    def ident(self) -> Any:
        return self.key if self.obj is None else self.obj


@dataclass
class Link:
    key: Any
    src: Any
    dst: Any
    label: str
    points: List[Tuple[float, float]] = field(default_factory=list)
    label_at: Any = None   # (x, y) where the label must sit, when not at mid-line
    orig: Tuple[Any, Any] = (None, None)   # ends as read, to write back only changes


def text_width(text: str) -> float:
    return len(text) * CHAR_W


def node_width(kind: str, text: str) -> float:
    # a data store reserves a strip on its left for its number, and PD appends
    # " : n" to every graphical synonym
    extra = 1500 if kind == "store" else 0
    return max(MIN_W, text_width(text + " : 9") * 1.1 + TEXT_PAD + extra)


def path_midpoint(points: List[Tuple[float, float]]) -> Tuple[float, float]:
    """Point halfway along a polyline - where PD anchors a link's label."""
    seg = [((x1, y1), (x2, y2), ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5)
           for (x1, y1), (x2, y2) in zip(points, points[1:])]
    half = sum(s[2] for s in seg) / 2
    for (x1, y1), (x2, y2), length in seg:
        if half <= length and length:
            t = half / length
            return (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
        half -= length
    return points[-1]


def compute_layout(nodes: List[Node], links: List[Link]) -> Dict[str, Any]:
    """Place nodes and route links; may append synonym nodes (``copy_of``)
    and re-point link ends to them."""
    by_key = {n.key: n for n in nodes}
    core = sorted((n for n in nodes if n.kind == "core"), key=lambda n: _natural(n.text))
    if not core:
        return {"nodes": nodes, "links": links}
    for n in nodes:
        if n.kind != "core":
            n.side = "right" if n.kind == "store" else "left"
    if not any(n.kind == "store" for n in nodes):
        _balance_sides([n for n in nodes if n.kind != "core"], links, by_key)
    boundary = [lk for lk in links if _kinds(lk, by_key).count(True) == 1]
    internal = [lk for lk in links if _kinds(lk, by_key) == (True, True)]
    channel = _quiet_side(boundary, by_key) if internal else "right"

    width = max([MIN_W] + [text_width(n.text) * 1.25 + 2 * TEXT_PAD for n in core])
    gaps = _gaps(boundary, internal, by_key, channel)
    # existing symbols of each partner object, reused before any new synonym
    used: Dict[Any, List[Node]] = {}
    for n in list(nodes):
        if n.kind != "core":
            used.setdefault(n.ident, []).append(n)
    internal_ends = _internal_ends(internal, core, by_key)
    # a channel label sits in the free gap below the upper row of its flow, where
    # no lane line crosses it: the gap grows to hold one label per flow
    label_gap = _label_gap_counts(internal, core)
    y = 0.0
    for idx, c in enumerate(core):
        c.width, c.x, c.y = width, -width / 2, y
        bottoms = [y + MIN_H]
        n_int = len(internal_ends.get(c.key, []))
        for side in ("left", "right"):
            start = y + NODE_PAD + (n_int * INTERNAL_SLOT if side == channel else 0)
            blocks = _blocks(c, boundary, by_key, side)
            zone = _channel_zone(internal) if side == channel else 0.0
            bottoms.append(_place_blocks(blocks, c, start, side, width / 2 + gaps[side],
                                         used, nodes, by_key, zone))
        c.height = max(bottoms) - y + (NODE_PAD if max(bottoms) > y + MIN_H else 0)
        y += c.height + max(ROW_GAP, (label_gap.get(idx, 0) + 1) * LANE)
    _place_orphans(nodes, y, width, gaps)
    _route_channel(internal, internal_ends, by_key, channel, width / 2, core)
    return {"nodes": nodes, "links": links}


# ----------------------------------------------------------------------
def _natural(text: str):
    head = text.split(" ", 1)[0]
    try:
        return (0, [int(p) for p in head.split(".")], text)
    except ValueError:
        return (1, [], text)


def _kinds(lk: Link, by_key) -> Tuple[bool, bool]:
    a, b = by_key.get(lk.src), by_key.get(lk.dst)
    if a is None or b is None:
        return (False, False)
    return (a.kind == "core", b.kind == "core")


def _core(lk: Link, by_key) -> Node:
    a = by_key[lk.src]
    return a if a.kind == "core" else by_key[lk.dst]


def _partner(lk: Link, by_key) -> Node:
    a = by_key[lk.src]
    return by_key[lk.dst] if a.kind == "core" else a


def _balance_sides(partners, links, by_key) -> None:
    """Balance flow counts per side; every symbol of one object gets one side."""
    load: Dict[Any, int] = {}
    text: Dict[Any, str] = {}
    for p in partners:
        load.setdefault(p.ident, 0)
        text[p.ident] = p.text
    for lk in links:
        for k in (lk.src, lk.dst):
            n = by_key.get(k)
            if n is not None and n.kind != "core":
                load[n.ident] += 1
    side: Dict[Any, str] = {}
    totals = {"left": 0, "right": 0}
    for ident in sorted(load, key=lambda i: (-load[i], text[i])):
        side[ident] = min(totals, key=lambda s: (totals[s], s))
        totals[side[ident]] += load[ident]
    for p in partners:
        p.side = side[p.ident]


def _quiet_side(boundary, by_key) -> str:
    count = {"left": 0, "right": 0}
    for lk in boundary:
        count[_partner(lk, by_key).side] += 1
    return "right" if count["right"] <= count["left"] else "left"


def _channel_zone(internal) -> float:
    """Width beside the column taken by channel lines plus their labels."""
    if not internal:
        return 0.0
    return (900 + len(internal) * CHANNEL_STEP + 400
            + max(text_width(lk.label) for lk in internal) + MARGIN)


def _gaps(boundary, internal, by_key, channel) -> Dict[str, float]:
    gaps = {}
    for side in ("left", "right"):
        widths = [text_width(lk.label) for lk in boundary if _partner(lk, by_key).side == side]
        gaps[side] = max(widths or [4000]) + 2 * MARGIN
        if side == channel:
            gaps[side] += _channel_zone(internal)
    return gaps


def _blocks(c: Node, boundary, by_key, side) -> List[Tuple[Node, List[Link]]]:
    """One block per partner *object* (all its symbols merged) in this row."""
    groups: Dict[Any, List[Link]] = {}
    sample: Dict[Any, Node] = {}
    for lk in boundary:
        p = _partner(lk, by_key)
        if _core(lk, by_key) is c and p.side == side:
            groups.setdefault(p.ident, []).append(lk)
            sample.setdefault(p.ident, p)
    out = []
    for ident, lks in groups.items():
        lks.sort(key=lambda lk: (by_key[lk.src].kind == "core", lk.label))   # inputs first
        out.append((sample[ident], lks))
    out.sort(key=lambda b: (KIND_ORDER.get(b[0].kind, 3), b[0].text))
    return out


def _take_symbol(p: Node, used: Dict[Any, List[Node]], nodes, by_key, side) -> Node:
    """A not-yet-placed symbol of ``p``'s object, or a new synonym."""
    for n in used.get(p.ident, []):
        if not n.width:
            return n
    copy_of = used[p.ident][0].key
    node = Node(("copy", copy_of, len(used[p.ident])), p.kind, p.text, side=side,
                copy_of=copy_of, obj=p.obj)
    nodes.append(node)
    by_key[node.key] = node
    used[p.ident].append(node)
    return node


def _place_blocks(blocks, c, start, side, inner, used, nodes, by_key, zone=0.0) -> float:
    """Stack partner symbols down the row; returns the lowest bottom.  ``zone``
    is the channel strip beside the column: lane labels are centred on the
    free space past it instead of on the middle of the line."""
    cursor, bottom = start, start
    for p, lks in blocks:
        node = _take_symbol(p, used, nodes, by_key, side)
        for lk in lks:                       # re-point every flow of the block
            if by_key[lk.src].kind != "core":
                lk.src = node.key
            else:
                lk.dst = node.key
        span = (len(lks) - 1) * LANE
        node.height = max(MIN_H if node.kind == "outer" else 2000, span + 2 * NODE_PAD)
        node.width = node_width(node.kind, node.text)
        node.y = cursor
        node.x = inner if side == "right" else -inner - node.width
        first = cursor + (node.height - span) / 2
        core_x = c.x + c.width if side == "right" else c.x
        part_x = node.x if side == "right" else node.x + node.width
        for i, lk in enumerate(lks):
            lane = first + i * LANE
            pts = [(part_x, lane), (core_x, lane)]
            lk.points = pts if lk.src == node.key else pts[::-1]
            if zone:
                sign = 1 if side == "right" else -1
                lk.label_at = ((core_x + sign * zone + part_x) / 2, lane)
        cursor = node.y + node.height + BLOCK_GAP
        bottom = node.y + node.height
    return bottom


def _internal_ends(internal, core, by_key) -> Dict[Any, List[Tuple[Any, Any]]]:
    rank = {c.key: i for i, c in enumerate(core)}
    ends: Dict[Any, List[Tuple[Any, Any]]] = {}
    for lk in internal:
        for here, other in ((lk.src, lk.dst), (lk.dst, lk.src)):
            ends.setdefault(here, []).append((rank[other], lk.key))
    for k in ends:
        ends[k].sort()
    return ends


def _label_gap_counts(internal, core) -> Dict[int, int]:
    """Number of channel labels held by the gap below each row (by row index)."""
    rank = {c.key: i for i, c in enumerate(core)}
    counts: Dict[int, int] = {}
    for lk in internal:
        i = min(rank[lk.src], rank[lk.dst])
        counts[i] = counts.get(i, 0) + 1
    return counts


def _route_channel(internal, internal_ends, by_key, side, half_width, core) -> None:
    sign = 1 if side == "right" else -1
    slot = {}
    for node_key, items in internal_ends.items():
        node = by_key[node_key]
        for i, (_, lk_key) in enumerate(items):
            slot[(lk_key, node_key)] = node.y + 400 + i * INTERNAL_SLOT
    spans = sorted(internal, key=lambda lk: abs(by_key[lk.src].y - by_key[lk.dst].y))
    for k, lk in enumerate(spans):
        ya, yb = slot[(lk.key, lk.src)], slot[(lk.key, lk.dst)]
        x_edge = sign * half_width
        x_lane = sign * (half_width + 900 + k * CHANNEL_STEP)
        lk.points = [(x_edge, ya), (x_lane, ya), (x_lane, yb), (x_edge, yb)]
    # labels in a column just past the channel, inside the gap below the upper
    # row of each flow (no lane line crosses a gap), evenly spaced
    labels_x = half_width + 900 + len(internal) * CHANNEL_STEP + 400
    rank = {c.key: i for i, c in enumerate(core)}
    by_gap: Dict[int, List[Link]] = {}
    for lk in internal:
        by_gap.setdefault(min(rank[lk.src], rank[lk.dst]), []).append(lk)
    for i, lks in by_gap.items():
        top = core[i].y + core[i].height
        bottom = core[i + 1].y
        lks.sort(key=lambda lk: (max(rank[lk.src], rank[lk.dst]), lk.label))
        step = (bottom - top) / (len(lks) + 1)
        for k, lk in enumerate(lks, 1):
            lk.label_at = (sign * (labels_x + text_width(lk.label) / 2), top + k * step)


def _place_orphans(nodes, y, width, gaps) -> None:
    """Partners no flow reaches (e.g. shortcuts PD adds on its own) go below."""
    x = -width / 2 - gaps["left"]
    for n in nodes:
        if n.kind != "core" and not n.width:
            n.width = node_width(n.kind, n.text)
            n.height, n.x, n.y = 2000, x - n.width, y
            x -= n.width + BLOCK_GAP


# ----------------------------------------------------------------------
# COM
# ----------------------------------------------------------------------
def apply_layout(app: Any, diagram: Any, owner_children: set, label_of, is_shortcut,
                 safe) -> Dict[str, int]:
    """Lay out ``diagram``.  ``owner_children`` = ObjectIDs of the processes
    that belong to this diagram; anything else is a partner."""
    nodes, links, sym_of, link_sym = [], [], {}, {}
    ident: Dict[Any, Tuple[Any, Tuple]] = {}
    for s in _iter(diagram.Symbols):
        otype = safe(s, "ObjectType", "")
        obj = safe(s, "Object", None)
        if obj is None or otype in ("FlowSymbol", "ResourceFlowSymbol"):
            continue
        key = len(sym_of)
        sym_of[key] = s
        oid = safe(obj, "ObjectID", None)
        ident[key] = (oid, _rect(s, safe))
        nodes.append(Node(key, _node_kind(otype, obj, owner_children, is_shortcut, safe),
                          safe(obj, "Name", ""), obj=oid))
    for s in _iter(diagram.Symbols):
        if safe(s, "ObjectType", "") not in ("FlowSymbol", "ResourceFlowSymbol"):
            continue
        ends = [_symbol_key(safe(s, e, None), ident, safe)
                for e in ("SourceSymbol", "DestinationSymbol")]
        if None in ends:
            continue
        link_sym[len(link_sym)] = s
        links.append(Link(len(link_sym) - 1, ends[0], ends[1],
                          label_of(safe(s, "Object", None)), orig=(ends[0], ends[1])))
    compute_layout(nodes, links)
    created = []
    try:
        for n in nodes:                  # graphical synonyms first
            if n.copy_of is not None:
                sym = diagram.AttachObject(safe(sym_of[n.copy_of], "Object", None))
                if sym is None:
                    raise RuntimeError(f"PowerDesigner refused a second symbol of '{n.text}'")
                sym_of[n.key] = sym
                created.append(sym)
        stats = _write(app, nodes, links, sym_of, link_sym, safe)
    except Exception:
        # synonyms created by this call carry no links yet: safe to remove
        # (unlike shortcut symbols, whose deletion cascades to flows)
        for sym in created:
            try:
                sym.Delete()
            except Exception:
                pass
        raise
    stats["synonyms"] = len(created)
    return stats


def _rect(sym: Any, safe) -> Tuple:
    r = safe(sym, "Rect", None)
    return (r.Left, r.Top, r.Right, r.Bottom) if r is not None else ()


def _write(app, nodes, links, sym_of, link_sym, safe) -> Dict[str, int]:
    moved = 0
    for n in nodes:
        if not n.width:
            continue
        sym = sym_of[n.key]
        try:
            sym.AutoAdjustToText = False   # else PD shrinks it on load
        except Exception:
            pass
        sym.Rect = app.NewRect(int(n.x), int(-n.y), int(n.x + n.width), int(-(n.y + n.height)))
        moved += 1
    routed = 0
    for lk in links:
        sym = link_sym[lk.key]
        if lk.src != lk.orig[0]:
            sym.SourceSymbol = sym_of[lk.src]
        if lk.dst != lk.orig[1]:
            sym.DestinationSymbol = sym_of[lk.dst]
        if not lk.points:
            continue
        pts = app.NewPtList()
        for x, y in lk.points:
            pts.Add(app.NewPoint(int(x), int(-y)))
        sym.ListOfPoints = pts
        # PD anchors the label on the middle of the line (recomputed on load)
        # plus this offset, which it keeps (live-verified); y is flipped
        dx, dy = 0, 0
        if lk.label_at is not None:
            mx, my = path_midpoint(lk.points)
            dx, dy = lk.label_at[0] - mx, -(lk.label_at[1] - my)
        try:
            sym.CenterTextOffset = app.NewPoint(int(dx), int(dy))
        except Exception:
            pass
        routed += 1
    return {"nodes": moved, "links": routed}


def _symbol_key(sym: Any, ident: Dict[Any, Tuple[Any, Tuple]], safe):
    """Key of a node symbol.  Synonyms share an object, so the rectangle tells
    them apart; an end whose object cannot be read is left unmatched."""
    if sym is None:
        return None
    oid = safe(safe(sym, "Object", None), "ObjectID", None)
    if oid is None:
        return None
    rect = _rect(sym, safe)
    fallback = None
    for k, (o, r) in ident.items():
        if o == oid:
            if r == rect:
                return k
            fallback = k if fallback is None else fallback
    return fallback


def _node_kind(otype: str, obj: Any, owner_children: set, is_shortcut, safe) -> str:
    if otype == "ResourceSymbol":
        return "store"
    if otype == "ProcessSymbol":
        if is_shortcut(obj):
            return "outer"
        return "core" if safe(obj, "ObjectID", None) in owner_children else "outer"
    return "entity"


def _iter(coll: Any):
    try:
        n = int(coll.Count)
    except Exception:
        return
    for i in range(n):
        try:
            yield coll.Item(i)
        except Exception:
            continue


__all__ = ["Node", "Link", "compute_layout", "apply_layout"]
