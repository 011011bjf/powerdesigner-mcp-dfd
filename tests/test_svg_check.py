"""Offline tests of the SVG overlap check and the OOM spec normaliser."""
from __future__ import annotations

import pytest

from pd_mcp.errors import InvalidParamsError
from pd_mcp.powerdesigner.oom_com import _validate_spec, normalise_spec
from pd_mcp.powerdesigner.svg_check import check_svg

HEAD = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'viewBox="0 0 800 600">')


def _cls(ident, x, y, w=100, h=60):
    return (f'<a xlink:href="#{ident}"><rect x="{x}" y="{y}" width="{w}" height="{h}"/>'
            f'<text x="{x + w / 2}" y="{y + 12}" font-size="10" text-anchor="middle">{ident}</text></a>')


def _link(ident, points, labels=()):
    texts = "".join(f'<text x="{x}" y="{y}" font-size="10" text-anchor="middle">{t}</text>'
                    for t, x, y in labels)
    return (f'<a xlink:href="#{ident}"><polyline points="{points}"/>'
            f'<polyline points="0,0 5,5 0,10"/>{texts}</a>')


def _write(tmp_path, *parts):
    f = tmp_path / "d.svg"
    f.write_text(HEAD + "".join(parts) + "</svg>", encoding="utf-8")
    return str(f)


def test_clean_diagram(tmp_path):
    svg = _write(tmp_path, _cls("A", 0, 0), _cls("B", 300, 0),
                 _link("L1", "100,30 300,30", [("1", 120, 25), ("0..*", 280, 25)]))
    r = check_svg(svg)
    assert r["clean"], r
    assert (r["classes"], r["links"], r["labels"]) == (2, 1, 2)


def test_overlapping_labels_are_found(tmp_path):
    svg = _write(tmp_path, _cls("A", 0, 0), _cls("B", 300, 0),
                 _link("L1", "100,20 300,20", [("medicos", 150, 45)]),
                 _link("L2", "100,40 300,40", [("medico", 152, 47)]))
    assert check_svg(svg)["counts"]["label_overlap"] == 1


def test_label_crossed_by_another_line(tmp_path):
    svg = _write(tmp_path, _cls("A", 0, 0), _cls("B", 300, 0),
                 _link("L1", "100,30 300,30", [("solicitudes", 200, 80)]),
                 _link("L2", "200,0 200,200"))
    assert check_svg(svg)["counts"]["label_on_line"] == 1


def test_lines_on_top_of_each_other_and_through_a_class(tmp_path):
    svg = _write(tmp_path, _cls("A", 0, 0), _cls("B", 300, 0), _cls("C", 150, 100),
                 _link("L1", "100,30 300,30"), _link("L2", "120,30 250,30"),
                 _link("L3", "200,0 200,300"))
    c = check_svg(svg)["counts"]
    assert c["line_overlap"] == 1
    assert c["line_on_class"] >= 1


def test_overlapping_classes(tmp_path):
    svg = _write(tmp_path, _cls("A", 0, 0), _cls("B", 50, 20))
    assert check_svg(svg)["counts"]["class_overlap"] == 1


def test_short_keys_are_normalised_without_touching_the_input():
    spec = {"name": "M", "path": "x.oom", "enum_package": "Enums",
            "enums": [{"name": "E", "values": ["A"]}],
            "classes": [{"name": "C", "pkg": "P", "attrs": ["id:Long"], "ops": ["f():void"]}],
            "associations": [{"a": "C", "b": "E", "am": "1", "bm": "0..*", "ar": "c", "br": "es"}],
            "dependencies": [["C", "E"]]}
    out = normalise_spec(spec)
    assert out["classes"][0] == {"name": "C", "package": "P", "attributes": ["id:Long"],
                                 "operations": ["f():void"]}
    assert out["enums"][0]["package"] == "Enums"
    assert out["associations"][0]["a_role"] == "c" and out["associations"][0]["b_multiplicity"] == "0..*"
    assert out["dependencies"] == [{"from": "C", "to": "E"}]
    assert "pkg" in spec["classes"][0]          # input left unchanged
    _validate_spec(out)


@pytest.mark.parametrize("bad,msg", [
    ({"name": "M", "path": "x.oom", "classes": [{"name": "C"}, {"name": "C"}]}, "duplicate"),
    ({"name": "M", "path": "x.oom", "classes": [{"name": "C"}],
      "associations": [{"a": "C", "b": "Z"}]}, "not a class"),
    ({"name": "M", "path": "x.oom", "classes": [{"name": "C", "ops": ["broken"]}]}, "operation"),
    ({"name": "M", "path": "x.oom", "classes": [{"name": "C", "attrs": ["noType"]}]}, "attribute"),
    ({"path": "x.oom", "classes": [{"name": "C"}]}, "name"),
])
def test_bad_specs_are_refused(bad, msg):
    with pytest.raises(InvalidParamsError, match=msg):
        _validate_spec(normalise_spec(bad))


def test_bad_dependency_pair_is_refused():
    with pytest.raises(InvalidParamsError):
        normalise_spec({"name": "M", "path": "x", "classes": [{"name": "C"}],
                        "dependencies": [["C"]]})


def test_short_straight_link_is_not_taken_for_an_arrow_head(tmp_path):
    svg = _write(tmp_path, _cls("A", 0, 0), _cls("B", 115, 0),
                 _link("L1", "100,30 115,30"), _link("L2", "100,30 115,30"))
    r = check_svg(svg)
    assert r["links"] == 2 and r["counts"]["line_overlap"] == 1


@pytest.mark.parametrize("bad,msg", [
    ({"name": "M", "path": "x", "classes": ["C"]}, "must be an object"),
    ({"name": "M", "path": "x", "classes": {"C": {}}}, "must be a list"),
    ({"name": "M", "path": "x", "classes": [{"name": "C", "attrs": "id:Long"}]}, "list of strings"),
    ({"name": "M", "path": "x", "classes": [{"name": "C"}], "diagrams": [{"package": "P"}]},
     "needs a name"),
    ({"name": "M", "path": "x", "classes": [{"name": "C", "pkg": "P"}],
      "diagrams": [{"name": "D", "package": "Q"}]}, "package in use"),
    ({"name": "M", "path": "x", "classes": [{"name": "C"}],
      "diagrams": [{"name": "D", "classes": ["Z"]}]}, "unknown classes"),
])
def test_malformed_specs_get_a_clear_error(bad, msg):
    with pytest.raises(InvalidParamsError, match=msg):
        _validate_spec(normalise_spec(bad))


@pytest.mark.parametrize("value", [-1, "x", 2.5j])
def test_bad_columns_are_refused(value):
    from pd_mcp.powerdesigner.oom_spec import columns_arg as _columns_arg
    with pytest.raises(InvalidParamsError):
        _columns_arg(value)


def test_existing_directory_is_never_a_target(tmp_path):
    from pd_mcp.powerdesigner.oom_spec import target_path as _target
    (tmp_path / "x.oom").mkdir()
    with pytest.raises(InvalidParamsError, match="not a file"):
        _target(str(tmp_path / "x.oom"), replace=True)
