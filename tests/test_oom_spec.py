"""Offline tests for OOM spec validation (identifiers, constraints) and end labels."""
from types import SimpleNamespace as NS

import pytest

from pd_mcp.errors import InvalidParamsError
from pd_mcp.powerdesigner.oom_com import _end_labels, _validate_spec


def _spec(**cls):
    base = {"name": "Sesion", "attributes": ["id:Integer", "tokenHash:String"]}
    base.update(cls)
    return {"name": "M", "path": "m.oom", "classes": [base]}


def test_accepts_identifiers_and_constraints():
    _validate_spec(_spec(
        identifiers=[{"name": "ai_token", "attributes": ["tokenHash"]}],
        constraints=[{"name": "tokenUnico", "ocl": "context Sesion inv: true"}]))


@pytest.mark.parametrize("ident, message", [
    ({"attributes": ["tokenHash"]}, "needs a name"),
    ({"name": "ai", "attributes": ["nope"]}, "unknown: ['nope']"),
    ({"name": "ai", "attributes": []}, "needs attributes"),
    ({"name": "ai"}, "must be a list of strings"),
])
def test_rejects_bad_identifiers(ident, message):
    with pytest.raises(InvalidParamsError, match=message.replace("[", r"\[").replace("]", r"\]")):
        _validate_spec(_spec(identifiers=[ident]))


@pytest.mark.parametrize("rule, message", [
    ({"ocl": "x"}, "needs a name"),
    ({"name": "  ", "ocl": "x"}, "needs a name"),
    ({"name": "r"}, "needs an ocl expression"),
    ({"name": "r", "ocl": " "}, "needs an ocl expression"),
])
def test_rejects_bad_constraints(rule, message):
    with pytest.raises(InvalidParamsError, match=message):
        _validate_spec(_spec(constraints=[rule]))


def test_constraint_names_unique_across_classes():
    spec = _spec(constraints=[{"name": "r", "ocl": "x"}])
    spec["classes"].append({"name": "Otra", "constraints": [{"name": "r", "ocl": "y"}]})
    with pytest.raises(InvalidParamsError, match="duplicate constraint names"):
        _validate_spec(spec)


def _assoc_symbol(source_name, object1_name):
    cls = lambda n: NS(Name=n, Code=n.upper(), ObjectID=object())   # IDs never compare equal
    obj = NS(RoleAMultiplicity="1", RoleAName="tipo", RoleBMultiplicity="0..*",
             RoleBName="duraciones", Object1=cls(object1_name))
    return NS(ObjectType="AssociationSymbol", Object=obj,
              SourceSymbol=NS(Object=cls(source_name)))


def test_end_labels_role_a_at_object1_end():
    assert _end_labels(_assoc_symbol("Tipo", "Tipo")) == (("1", "tipo"), ("0..*", "duraciones"))


def test_end_labels_swapped_when_drawn_reversed():
    assert _end_labels(_assoc_symbol("Duracion", "Tipo")) == (("0..*", "duraciones"), ("1", "tipo"))


def test_end_labels_empty_for_non_association():
    assert _end_labels(NS(ObjectType="DependencySymbol", Object=None)) == ((), ())
