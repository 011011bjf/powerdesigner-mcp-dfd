"""Offline tests of the class-diagram layout (no PowerDesigner needed)."""
from __future__ import annotations

import itertools

import pytest

from pd_mcp.powerdesigner.oom_layout import Box, Edge, compute_layout, label_width


def _segments(edges):
    return [(e.key, p, q) for e in edges for p, q in zip(e.points, e.points[1:])]


def _collinear_overlaps(edges):
    bad = []
    for (ka, p1, p2), (kb, q1, q2) in itertools.combinations(_segments(edges), 2):
        if ka == kb:
            continue
        if p1[0] == p2[0] == q1[0] == q2[0]:
            a, b = sorted((p1[1], p2[1]))
            c, d = sorted((q1[1], q2[1]))
            if min(b, d) > max(a, c):
                bad.append((ka, kb))
        if p1[1] == p2[1] == q1[1] == q2[1]:
            a, b = sorted((p1[0], p2[0]))
            c, d = sorted((q1[0], q2[0]))
            if min(b, d) > max(a, c):
                bad.append((ka, kb))
    return bad


def _through_boxes(edges, boxes):
    bad = []
    for k, p, q in _segments(edges):
        for b in boxes:
            x1, y1, x2, y2 = b.x, b.y, b.x + b.width, b.y + b.height
            if p[0] == q[0] and x1 < p[0] < x2 and \
                    min(max(p[1], q[1]), y2) > max(min(p[1], q[1]), y1):
                bad.append((k, b.key))
            if p[1] == q[1] and y1 < p[1] < y2 and \
                    min(max(p[0], q[0]), x2) > max(min(p[0], q[0]), x1):
                bad.append((k, b.key))
    return bad


def _overlapping_boxes(boxes):
    return [(a.key, b.key) for a, b in itertools.combinations(boxes, 2)
            if min(a.x + a.width, b.x + b.width) > max(a.x, b.x)
            and min(a.y + a.height, b.y + b.height) > max(a.y, b.y)]


def _star_and_chain():
    """A hub with many links plus a chain and a few long links."""
    boxes = [Box(f"C{i}", 9000, 4000 + 600 * (i % 4)) for i in range(14)]
    pairs = [("C0", f"C{i}") for i in range(1, 8)] + \
            [(f"C{i}", f"C{i + 1}") for i in range(7, 13)] + \
            [("C1", "C13"), ("C2", "C12"), ("C3", "C9"), ("C4", "C10")]
    edges = [Edge(i, a, b, ("0..*", "elementos"), ("1", "padre")) for i, (a, b) in enumerate(pairs)]
    return boxes, edges


def test_no_line_runs_on_another_or_through_a_class():
    boxes, edges = _star_and_chain()
    compute_layout(boxes, edges)
    assert all(len(e.points) >= 2 for e in edges)
    assert _collinear_overlaps(edges) == []
    assert _through_boxes(edges, boxes) == []
    assert _overlapping_boxes(boxes) == []


def test_routes_are_orthogonal_and_end_on_a_side_of_their_classes():
    boxes, edges = _star_and_chain()
    compute_layout(boxes, edges)
    by_key = {b.key: b for b in boxes}
    for e in edges:
        for p, q in zip(e.points, e.points[1:]):
            assert p[0] == q[0] or p[1] == q[1], e.points
        for key, pt in ((e.src, e.points[0]), (e.dst, e.points[-1])):
            b = by_key[key]
            assert pt[0] in (b.x, b.x + b.width)            # left or right border
            assert b.y < pt[1] < b.y + b.height


def test_ports_on_one_side_are_far_enough_apart_for_two_label_lines():
    boxes, edges = _star_and_chain()
    compute_layout(boxes, edges)
    ends = {}
    for e in edges:
        ends.setdefault((e.src, e.points[0][0]), []).append(e.points[0][1])
        ends.setdefault((e.dst, e.points[-1][0]), []).append(e.points[-1][1])
    for ys in ends.values():
        ys.sort()
        assert all(b - a >= 1500 for a, b in zip(ys, ys[1:])), ys


def test_coordinates_are_whole_units():
    """Half a unit off a border makes PowerDesigner pull the line to the centre."""
    boxes, edges = _star_and_chain()
    compute_layout(boxes, edges)
    for b in boxes:
        assert b.x == int(b.x) and b.y == int(b.y) and b.height == int(b.height)
    for e in edges:
        assert all(x == int(x) and y == int(y) for x, y in e.points)


def test_related_classes_end_up_close():
    boxes, edges = _star_and_chain()
    compute_layout(boxes, edges)
    by_key = {b.key: b for b in boxes}
    hub = by_key["C0"]
    for i in range(1, 8):
        b = by_key[f"C{i}"]
        assert abs(b.row - hub.row) + abs(b.col - hub.col) <= 3


def test_box_grows_when_its_side_needs_more_ports():
    boxes = [Box("hub", 9000, 3000)] + [Box(f"L{i}", 9000, 3000) for i in range(6)]
    edges = [Edge(i, "hub", f"L{i}") for i in range(6)]
    stats = compute_layout(boxes, edges, columns=2)
    assert stats["grown"] >= 1
    assert boxes[0].height > 3000


def test_corridor_makes_room_for_long_role_names():
    short = [Box("A", 9000, 4000), Box("B", 9000, 4000)]
    long_ = [Box("A", 9000, 4000), Box("B", 9000, 4000)]
    compute_layout(short, [Edge(0, "A", "B", ("1", "a"), ("1", "b"))], columns=2)
    compute_layout(long_, [Edge(0, "A", "B", ("1", "solicitudesDecididas"),
                                ("1", "autorizadorPrincipal"))], columns=2)
    gap = lambda bs: abs(bs[1].x - bs[0].x) - 9000
    assert gap(long_) > gap(short) + 2 * label_width(("solicitudesDecid",)) / 2


def test_spacing_widens_the_diagram():
    a, ea = _star_and_chain()
    b, eb = _star_and_chain()
    w1 = compute_layout(a, ea)["width"]
    w2 = compute_layout(b, eb, spacing=1.7)["width"]
    assert w2 > w1


def test_self_links_and_unknown_ends_are_ignored():
    boxes = [Box("A", 9000, 4000), Box("B", 9000, 4000)]
    edges = [Edge(0, "A", "A"), Edge(1, "A", "Z"), Edge(2, "A", "B")]
    compute_layout(boxes, edges)
    assert edges[0].points == [] and edges[1].points == []
    assert len(edges[2].points) >= 2


def test_empty_diagram():
    assert compute_layout([], []) == {"rows": 0, "columns": 0}


@pytest.mark.parametrize("texts,expected", [((), 0.0), (("", ""), 0.0)])
def test_label_width_of_nothing_is_zero(texts, expected):
    assert label_width(texts) == expected


def test_large_diagram_skips_costly_swaps_but_stays_clean():
    boxes = [Box(f"C{i}", 9000, 5000) for i in range(45)]
    edges = [Edge(i, f"C{i % 45}", f"C{(i * 7 + 3) % 45}") for i in range(70)]
    compute_layout(boxes, edges)
    assert _collinear_overlaps(edges) == []
    assert _through_boxes(edges, boxes) == []
