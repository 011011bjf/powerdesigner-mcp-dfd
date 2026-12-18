"""Spec -> OOM objects and diagrams.  Runs on the COM thread, after
``oom_spec._validate_spec`` accepted the spec."""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from ..errors import InvalidParamsError
from .com_adapter import _iter_coll, _safe, _set_name_code, _try_set
from .oom_spec import default_diagrams, package_of, parse_attribute, parse_operation, to_code


def build_objects(m: Any, spec: Dict[str, Any]) -> Dict[str, Any]:
    """Create packages, enums, classes, associations and dependencies;
    return ``{class name: PD object}``."""
    owner = _package_factory(m)
    objs: Dict[str, Any] = {}
    for e in spec.get("enums", []):
        objs[e["name"]] = _build_enum(owner(e.get("package", "")), e)
    for k in spec.get("classes", []):
        objs[k["name"]] = _build_class(m, owner(k.get("package", "")), k)
    codes = _CodeSet()
    for a in spec.get("associations", []):
        _build_association(m, objs, a, codes)
    for d in spec.get("dependencies", []):
        _build_dependency(m, objs, d, codes)
    return objs


def _package_factory(m: Any) -> Callable[[str], Any]:
    packages: Dict[str, Any] = {}

    def owner(name: str) -> Any:
        if not name:
            return m
        if name not in packages:
            p = m.Packages.CreateNew()
            _set_name_code(p, name, to_code(name))
            packages[name] = p
        return packages[name]
    return owner


def _build_enum(parent: Any, e: Dict[str, Any]) -> Any:
    c = parent.Classes.CreateNew()
    _set_name_code(c, e["name"], e.get("code") or e["name"])
    c.Stereotype = "enumeration"
    if e.get("comment"):
        c.Comment = e["comment"]
    for v in e.get("values", []):
        a = c.Attributes.CreateNew()
        _set_name_code(a, v, v)
        # A literal is of its enum's type; an empty type fails PD's Check Model
        # ("Data type assignment") and leaves a dangling ":" in the symbol.
        _try_set(a, DataType=e["name"])
    return c


def _build_class(m: Any, parent: Any, k: Dict[str, Any]) -> Any:
    stereo = k.get("stereotype", "")
    coll = "Interfaces" if (k.get("interface") or stereo == "interface") else "Classes"
    c = getattr(parent, coll).CreateNew()
    _set_name_code(c, k["name"], k.get("code") or k["name"])
    if stereo and coll == "Classes":
        c.Stereotype = stereo
    if k.get("comment"):
        c.Comment = k["comment"]
    if k.get("abstract"):
        _try_set(c, Abstract=True)
    for at in k.get("attributes", []):
        _add_attribute(c, at)
    for op in k.get("operations", []):
        _add_operation(c, op)
    for ident in k.get("identifiers", []):
        _add_identifier(c, ident)
    for rule in k.get("constraints", []):
        _add_constraint(m, c, rule)
    return c


class _CodeSet:
    """Hands out codes unique in the model: UML allows two associations
    named alike (``tiene``), PowerDesigner codes must differ."""

    def __init__(self):
        self._used = set()

    def take(self, name: str) -> str:
        base = to_code(name)
        code, n = base, 2
        while code.lower() in self._used:
            code, n = f"{base}_{n}", n + 1
        self._used.add(code.lower())
        return code


def _build_association(m: Any, objs: Dict[str, Any], a: Dict[str, Any], codes: _CodeSet) -> None:
    x = m.Associations.CreateNew()
    name = a.get("name") or f"{a['a']}_{a['b']}"
    _set_name_code(x, name, codes.take(name))
    x.Object1, x.Object2 = objs[a["a"]], objs[a["b"]]
    _try_set(x, RoleAMultiplicity=a.get("a_multiplicity", ""),
             RoleBMultiplicity=a.get("b_multiplicity", ""),
             RoleAName=a.get("a_role", ""), RoleBName=a.get("b_role", ""))


def _build_dependency(m: Any, objs: Dict[str, Any], d: Dict[str, Any], codes: _CodeSet) -> None:
    x = m.Dependencies.CreateNew()
    x.Object1, x.Object2 = objs[d["from"]], objs[d["to"]]
    if d.get("name"):
        _set_name_code(x, d["name"], codes.take(d["name"]))
    if d.get("stereotype"):
        _try_set(x, Stereotype=d["stereotype"])


def _add_attribute(cls: Any, spec: str) -> None:
    name, dtype = parse_attribute(spec, _safe(cls, "Name", ""))
    a = cls.Attributes.CreateNew()
    _set_name_code(a, name, name)
    a.DataType = dtype
    _try_set(a, Visibility="-")


def _add_operation(cls: Any, spec: str) -> None:
    name, params, ret = parse_operation(spec, _safe(cls, "Name", ""))
    op = cls.Operations.CreateNew()
    _set_name_code(op, name, name)
    op.ReturnType = ret
    _try_set(op, Visibility="+")
    for pname, ptype in params:
        par = op.Parameters.CreateNew()
        _set_name_code(par, pname, pname)
        par.DataType = ptype


def _add_identifier(cls: Any, spec: Dict[str, Any]) -> None:
    """A UML {unique} key: an OOM identifier over attributes of the class."""
    attrs = {_safe(a, "Name", ""): a for a in _iter_coll(cls.Attributes)}
    ident = cls.Identifiers.CreateNew()
    _set_name_code(ident, spec["name"], to_code(spec["name"]))
    for name in spec["attributes"]:
        ident.Attributes.Add(attrs[name])


def _add_constraint(m: Any, cls: Any, spec: Dict[str, Any]) -> None:
    """An OCL constraint: a business rule of type 'OCL Constraint' attached
    to the class.  PD draws its name inside the class as ``{name}``
    (live-verified), the OCL text stays in the model."""
    rule = m.BusinessRules.CreateNew()
    code = to_code(f"{_safe(cls, 'Code', '')}_{spec.get('code') or spec['name']}")
    _set_name_code(rule, spec["name"], code)
    rule.SetAttributeText("Type", "OCL Constraint")   # OCLConstraint is refused otherwise
    rule.OCLConstraint = spec["ocl"]
    if spec.get("comment"):
        rule.Comment = spec["comment"]
    cls.AttachedRules.Add(rule)


def build_diagrams(m: Any, spec: Dict[str, Any], objs: Dict[str, Any]) -> List[Dict[str, Any]]:
    wanted = spec.get("diagrams") or default_diagrams(spec)
    pkg = package_of(spec)
    built = []
    for i, d in enumerate(wanted):
        diag = m.ClassDiagrams.Item(0) if i == 0 else m.ClassDiagrams.CreateNew()
        _set_name_code(diag, d["name"], to_code(d["name"]))
        names = d["classes"] if "classes" in d else \
            [n for n, p in pkg.items() if p == d.get("package", "")]
        missing = [n for n in names if n not in objs]
        if missing:
            raise InvalidParamsError(f"diagram '{d['name']}': unknown classes {missing}")
        for n in names:
            diag.AttachObject(objs[n])
        built.append({"name": d["name"], "classes": len(names),
                      "links": _attach_links(m, diag, set(names))})
    return built


def _attach_links(m: Any, diag: Any, shown: set) -> int:
    links = 0
    for coll in ("Associations", "Dependencies"):
        for link in _iter_coll(_safe(m, coll, None)):
            a, b = _safe(link, "Object1", None), _safe(link, "Object2", None)
            if _safe(a, "Name", None) in shown and _safe(b, "Name", None) in shown:
                diag.AttachLinkObject(link, diag.FindSymbol(a, True), diag.FindSymbol(b, True))
                links += 1
    return links
