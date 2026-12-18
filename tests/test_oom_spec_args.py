"""Offline tests for oom_spec: member parsing, tool arguments, names; and the
pure parts of oom_com / oom_build (try selection, code uniqueness, layout input)."""
import math
from types import SimpleNamespace as NS

import pytest

from pd_mcp.errors import InvalidParamsError
from pd_mcp.powerdesigner import oom_spec as s
from pd_mcp.powerdesigner.oom_build import _CodeSet
from pd_mcp.powerdesigner.oom_com import _layout_input, _save_bound, pick_best, score


def _spec(**extra):
    spec = {"name": "M", "path": "m.oom", "classes": [{"name": "C", "attributes": ["id:int"]}]}
    spec.update(extra)
    return spec


# --- operations and attributes -------------------------------------------
def test_generic_parameters_stay_whole():
    name, params, ret = s.parse_operation("find(m: Map<String,Integer>, n:int): List<A,B>")
    assert (name, ret) == ("find", "List<A,B>")
    assert params == [("m", "Map<String,Integer>"), ("n", "int")]


@pytest.mark.parametrize("text, parts", [
    ("", []),
    ("a:int", ["a:int"]),
    ("a:int, b:Pair<X,Y>, c:int[]", ["a:int", "b:Pair<X,Y>", "c:int[]"]),
    ("f:Fn(A,B), g:Map<K,List<V>>", ["f:Fn(A,B)", "g:Map<K,List<V>>"]),
    (" , a:int ,", ["a:int"]),
])
def test_split_params(text, parts):
    assert s.split_params(text) == parts


@pytest.mark.parametrize("op", ["broken", "f(x):void", "f(:int):void", "f(x:):void"])
def test_bad_operations_are_refused(op):
    with pytest.raises(InvalidParamsError):
        s.parse_operation(op, "C")


@pytest.mark.parametrize("attr", [" :int", "x:", "noType", ":"])
def test_bad_attributes_are_refused(attr):
    with pytest.raises(InvalidParamsError, match="name:Type"):
        s.parse_attribute(attr, "C")


def test_attribute_is_trimmed():
    assert s.parse_attribute(" nombre : String ") == ("nombre", "String")


# --- spec validation gaps closed -------------------------------------------
@pytest.mark.parametrize("spec, message", [
    (_spec(classes=[{"name": "C", "attributes": ["id:int", "id:long"]}]), "duplicate C: attribute"),
    (_spec(enums=[{"name": "E", "values": ["A", "A"]}]), "duplicate E: values"),
    (_spec(diagrams=[{"name": "D", "classes": ["C"]}, {"name": "D", "classes": ["C"]}]),
     "duplicate diagram names"),
    (_spec(classes=[{"name": "C", "package": 3}]), "package must be a string"),
    (_spec(replace="true"), "replace must be true or false"),
    (_spec(classes=[{"name": "C", "abstract": 1}]), "abstract must be true or false"),
    ({"name": " ", "path": "m.oom", "classes": [{"name": "C"}]}, "spec.name is required"),
])
def test_validation_gaps_are_closed(spec, message):
    with pytest.raises(InvalidParamsError, match=message):
        s._validate_spec(s.normalise_spec(spec))


def test_default_diagram_names_must_not_collide():
    # the root-package diagram is named after the model: a package named alike collides
    spec = {"name": "P", "path": "m.oom",
            "classes": [{"name": "A"}, {"name": "B", "package": "P"}]}
    with pytest.raises(InvalidParamsError, match="duplicate diagram names"):
        s._validate_spec(s.normalise_spec(spec))


def test_enum_package_is_applied_unless_given():
    out = s.normalise_spec({"name": "M", "path": "p", "enum_package": "Enums",
                            "enums": [{"name": "E"}, {"name": "F", "package": "Own"}]})
    assert [e["package"] for e in out["enums"]] == ["Enums", "Own"]


# --- tool arguments ----------------------------------------------------------
def test_layout_defaults():
    assert s.layout_args(None) == {"style": "compact", "spacing": 1.0, "columns": None,
                                   "check": True}


@pytest.mark.parametrize("raw, message", [
    ("grid", "must be an object"),
    ({"style": "grid"}, "style must be"),
    ({"spacing": "abc"}, "spacing must be"),
    ({"spacing": math.inf}, "spacing must be"),
    ({"spacing": math.nan}, "spacing must be"),
    ({"spacing": 0}, "spacing must be"),
    ({"spacing": 50}, "spacing must be"),
    ({"spacing": True}, "spacing must be"),
    ({"check": "false"}, "check must be true or false"),
    ({"columns": 2.5}, "columns must be"),
    ({"colums": 2}, "unknown keys"),
])
def test_bad_layout_options_are_refused(raw, message):
    with pytest.raises(InvalidParamsError, match=message):
        s.layout_args(raw)


@pytest.mark.parametrize("value, expected", [(None, None), ("", None), (0, None),
                                             (3, 3), ("4", 4), (2.0, 2)])
def test_columns(value, expected):
    assert s.columns_arg(value) == expected


def test_image_formats():
    assert s.image_formats(None) == ["png", "svg"]
    assert s.image_formats([".PNG", "png", "svg"]) == ["png", "svg"]
    for bad in (["gif"], "png", [], [3]):
        with pytest.raises(InvalidParamsError):
            s.image_formats(bad)


def test_image_dir(tmp_path):
    assert s.image_dir(str(tmp_path)) == tmp_path.resolve()
    for bad in (None, 3, "", str(tmp_path / "missing")):
        with pytest.raises(InvalidParamsError):
            s.image_dir(bad)


def test_target_path_rules(tmp_path):
    assert s.target_path(str(tmp_path / "m"), False).name == "m.oom"
    (tmp_path / "x.oom").write_text("")
    with pytest.raises(InvalidParamsError, match="replace=true"):
        s.target_path(str(tmp_path / "x.oom"), False)
    assert s.target_path(str(tmp_path / "x.oom"), True).is_absolute()
    with pytest.raises(InvalidParamsError, match="does not exist"):
        s.target_path(str(tmp_path / "no" / "m.oom"), True)


def test_unique_file_names():
    assert s.unique_file_names(["A B", "A/B", "a_b", "", "..", "Dominio"]) == \
        ["A_B", "A_B_2", "a_b_3", "diagram", "diagram_2", "Dominio"]


# --- pure parts of oom_com / oom_build ---------------------------------------
def _report(**counts):
    return {"counts": counts, "clean": not any(counts.values())}


def test_score_weights_blemishes_less():
    assert score(_report(label_on_line=3)) < score(_report(label_overlap=1))
    assert score({}) == 0


def test_pick_best_prefers_lowest_score_then_tighter_spacing():
    tries = [(1.0, {"n": 1}, _report(label_on_line=2)),
             (1.3, {"n": 2}, _report(label_on_line=1)),
             (1.7, {"n": 3}, _report(label_on_line=1))]
    assert pick_best(tries)[0] == 1.3
    with pytest.raises(ValueError):
        pick_best([])


def test_codes_are_unique_case_insensitively():
    codes = _CodeSet()
    assert [codes.take(n) for n in ("tiene", "tiene", "Tiene", "a b")] == \
        ["tiene", "tiene_2", "Tiene_3", "a_b"]


def test_unsaved_model_is_not_saved():
    with pytest.raises(InvalidParamsError, match="no file"):
        _save_bound(NS(FileName="", Save=lambda: pytest.fail("Save must not run")))


def _sym(otype, oid=None, **kw):
    return NS(ObjectType=otype, Object=NS(ObjectID=oid, Name=str(oid), Code=str(oid)),
              Rect=NS(Left=0, Right=100, Top=0, Bottom=-50), **kw)


def test_layout_input_uses_given_sizes_and_skips_dangling_links():
    a, b = _sym("ClassSymbol", "A"), _sym("ClassSymbol", "B")
    link = _sym("DependencySymbol", "L", SourceSymbol=a, DestinationSymbol=b)
    dangling = _sym("DependencySymbol", "X", SourceSymbol=a,
                    DestinationSymbol=_sym("ClassSymbol", "Z"))
    diagram = NS(Symbols=_Coll([a, b, link, dangling]))
    boxes, edges, nodes, links = _layout_input(diagram, {"A": (300, 80)})
    assert [(x.width, x.height) for x in boxes] == [(300, 80), (100, 50)]
    assert len(edges) == 1 and (edges[0].src, edges[0].dst) == (0, 1)
    assert nodes[0] is a and links[0] is link


class _Coll:
    """Enough of a PD collection for com_adapter._iter_coll."""

    def __init__(self, items):
        self._items = items
        self.Count = len(items)

    def Item(self, i):
        return self._items[i]
