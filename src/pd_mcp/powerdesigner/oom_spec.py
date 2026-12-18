"""Class-diagram specs: normalisation and validation, without COM.

Everything here runs before PowerDesigner is touched, so a bad spec fails
fast and never destroys the file it would replace.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..errors import InvalidParamsError

IMAGE_FORMATS = ("png", "svg", "jpg", "bmp", "emf", "wmf")
LAYOUT_STYLES = ("compact", "auto")
SPACING_RANGE = (0.1, 10.0)
_OP_RE = re.compile(r"^\s*(\w+)\s*\((.*)\)\s*:\s*(.+?)\s*$")
_CLASS_ALIASES = {"pkg": "package", "attrs": "attributes", "ops": "operations"}
_ASSOC_ALIASES = {"am": "a_multiplicity", "bm": "b_multiplicity",
                  "ar": "a_role", "br": "b_role"}


# ----------------------------------------------------------------------
# normalisation
# ----------------------------------------------------------------------
def normalise_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """Return a new spec in the long form: accepts the short keys ``pkg``,
    ``attrs``, ``ops``, ``am``/``bm``/``ar``/``br``, dependencies given as
    ``[from, to]`` pairs, and ``enum_package`` for enums without a package."""
    if not isinstance(spec, dict):
        raise InvalidParamsError("spec must be an object")
    enum_pkg = spec.get("enum_package", "")
    out = {k: v for k, v in spec.items()
           if k not in ("classes", "enums", "associations", "dependencies")}
    out["classes"] = [{_CLASS_ALIASES.get(k, k): v for k, v in c.items()}
                      for c in _objects(spec, "classes")]
    out["enums"] = [{"package": enum_pkg, **{_CLASS_ALIASES.get(k, k): v for k, v in e.items()}}
                    for e in _objects(spec, "enums")]
    out["associations"] = [{_ASSOC_ALIASES.get(k, k): v for k, v in a.items()}
                           for a in _objects(spec, "associations")]
    out["dependencies"] = _dependencies(spec.get("dependencies"))
    return out


def _dependencies(raw: Any) -> List[Dict[str, Any]]:
    raw = raw or []
    if not isinstance(raw, list):
        raise InvalidParamsError("spec.dependencies must be a list")
    deps = []
    for i, d in enumerate(raw):
        if isinstance(d, (list, tuple)):
            if len(d) != 2:
                raise InvalidParamsError(f"dependencies[{i}] {d} must be [from, to]")
            d = {"from": d[0], "to": d[1]}
        if not isinstance(d, dict):
            raise InvalidParamsError(f"dependencies[{i}] must be an object or [from, to]")
        deps.append(dict(d))
    return deps


# ----------------------------------------------------------------------
# validation
# ----------------------------------------------------------------------
def _validate_spec(spec: Dict[str, Any]) -> None:
    """Reject, before building, every spec that would give a broken model."""
    if not isinstance(spec, dict):
        raise InvalidParamsError("spec must be an object")
    for key in ("name", "path"):
        if not isinstance(spec.get(key), str) or not spec[key].strip():
            raise InvalidParamsError(f"spec.{key} is required")
    _flags("spec", spec, ("replace",))
    known = _validate_names(spec)
    _validate_links(spec, known)
    for c in spec.get("classes", []):
        _validate_class(c)
    _unique("constraint names in the model",
            [r["name"] for c in spec.get("classes", []) for r in c.get("constraints", [])])
    for e in spec.get("enums", []):
        _unique(f"{e['name']}: values", _strings(e["name"], "values", e.get("values", [])))
    _validate_diagrams(spec, known)


def _validate_names(spec: Dict[str, Any]) -> set:
    items = spec.get("classes", []) + spec.get("enums", [])
    names = [x.get("name") for x in items]
    if not names or not all(isinstance(n, str) and n.strip() for n in names):
        raise InvalidParamsError("spec needs classes/enums, each with a name")
    _unique("class names", names)
    for x in items:
        if not isinstance(x.get("package", ""), str):
            raise InvalidParamsError(f"{x['name']}: package must be a string")
    return set(names)


def _validate_links(spec: Dict[str, Any], known: set) -> None:
    for kind, ends in (("associations", ("a", "b")), ("dependencies", ("from", "to"))):
        for i, link in enumerate(spec.get(kind, [])):
            for end in ends:
                if link.get(end) not in known:
                    raise InvalidParamsError(f"{kind}[{i}].{end} '{link.get(end)}' is not a class")


def _validate_class(c: Dict[str, Any]) -> None:
    owner = c["name"]
    _flags(owner, c, ("interface", "abstract"))
    for op in _strings(owner, "operations", c.get("operations", [])):
        parse_operation(op, owner)
    attrs = [parse_attribute(a, owner)[0]
             for a in _strings(owner, "attributes", c.get("attributes", []))]
    _unique(f"{owner}: attribute names", attrs)
    _validate_rules(c, set(attrs))


def _validate_rules(cls: Dict[str, Any], attr_names: set) -> None:
    owner = cls["name"]
    for i, ident in enumerate(_objects(cls, "identifiers")):
        if not ident.get("name"):
            raise InvalidParamsError(f"{owner}: identifiers[{i}] needs a name")
        cols = _strings(owner, f"identifier '{ident['name']}' attributes", ident.get("attributes"))
        missing = [a for a in cols if a not in attr_names]
        if not cols or missing:
            raise InvalidParamsError(f"{owner}: identifier '{ident['name']}' needs attributes "
                                     f"of the class (unknown: {missing})")
    for i, rule in enumerate(_objects(cls, "constraints")):
        if not isinstance(rule.get("name"), str) or not rule["name"].strip():
            raise InvalidParamsError(f"{owner}: constraints[{i}] needs a name")
        if not isinstance(rule.get("ocl"), str) or not rule["ocl"].strip():
            raise InvalidParamsError(f"{owner}: constraint '{rule['name']}' needs an ocl expression")


def _validate_diagrams(spec: Dict[str, Any], known: set) -> None:
    if "diagrams" not in spec:
        _unique("diagram names", [d["name"] for d in default_diagrams(spec)])
        return
    packages = set(package_of(spec).values())
    diagrams = _objects(spec, "diagrams")
    for i, d in enumerate(diagrams):
        if not isinstance(d.get("name"), str) or not d["name"].strip():
            raise InvalidParamsError(f"diagrams[{i}] needs a name")
        if "classes" in d:
            unknown = [n for n in _strings(d["name"], "classes", d["classes"]) if n not in known]
            if unknown:
                raise InvalidParamsError(f"diagram '{d['name']}': unknown classes {unknown}")
        elif d.get("package", "") not in packages:
            raise InvalidParamsError(f"diagram '{d['name']}' needs classes or the name "
                                     f"of a package in use ({sorted(packages)})")
    _unique("diagram names", [d["name"] for d in diagrams])


# ----------------------------------------------------------------------
# members
# ----------------------------------------------------------------------
def parse_attribute(text: str, owner: str = "") -> Tuple[str, str]:
    """``"name:Type"`` -> ``(name, Type)``; both parts are required."""
    name, sep, dtype = text.partition(":")
    if not sep or not name.strip() or not dtype.strip():
        raise InvalidParamsError(f"{owner}: attribute '{text}' must look like 'name:Type'")
    return name.strip(), dtype.strip()


def parse_operation(text: str, owner: str = "") -> Tuple[str, List[Tuple[str, str]], str]:
    """``"name(p:Type, q:Map<K,V>):Return"`` -> ``(name, [(p, Type), ...], Return)``.

    Parameters are split only on top-level commas, so generic types such as
    ``Map<String,Integer>`` stay whole."""
    found = _OP_RE.match(text)
    if not found:
        raise InvalidParamsError(f"{owner}: operation '{text}' must look like "
                                 "'name(param:Type, ...):ReturnType'")
    name, params, ret = found.groups()
    parsed = []
    for p in split_params(params):
        pname, sep, ptype = p.partition(":")
        if not sep or not pname.strip() or not ptype.strip():
            raise InvalidParamsError(f"{owner}: parameter '{p}' of '{name}' must look like "
                                     "'name:Type'")
        parsed.append((pname.strip(), ptype.strip()))
    return name, parsed, ret


def split_params(params: str) -> List[str]:
    """Split on commas outside ``<>``, ``()`` and ``[]``; drop empty parts."""
    parts, depth, current = [], 0, []
    for ch in params:
        if ch in "<([":
            depth += 1
        elif ch in ">)]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


# ----------------------------------------------------------------------
# tool arguments
# ----------------------------------------------------------------------
def layout_args(raw: Any) -> Dict[str, Any]:
    """Validated ``layout`` options: {style, spacing, columns, check}."""
    raw = raw if raw is not None else {}
    if not isinstance(raw, dict):
        raise InvalidParamsError("layout must be an object")
    unknown = sorted(set(raw) - {"style", "spacing", "columns", "check"})
    if unknown:
        raise InvalidParamsError(f"layout: unknown keys {unknown}")
    _flags("layout", raw, ("check",))
    return {"style": style_arg(raw.get("style", "compact")),
            "spacing": spacing_arg(raw.get("spacing", 1.0)),
            "columns": columns_arg(raw.get("columns")),
            "check": raw.get("check", True)}


def style_arg(style: Any) -> str:
    if style not in LAYOUT_STYLES:
        raise InvalidParamsError(f"style must be one of {list(LAYOUT_STYLES)}")
    return style


def spacing_arg(spacing: Any) -> float:
    lo, hi = SPACING_RANGE
    try:
        value = float(spacing)
    except (TypeError, ValueError):
        value = math.nan
    if isinstance(spacing, bool) or not math.isfinite(value) or not lo <= value <= hi:
        raise InvalidParamsError(f"spacing must be a number from {lo} to {hi}")
    return value


def columns_arg(columns: Any) -> Optional[int]:
    if columns in (None, "", 0):
        return None
    if isinstance(columns, bool) or (isinstance(columns, float) and not columns.is_integer()):
        raise InvalidParamsError("columns must be a whole number >= 1")
    try:
        value = int(columns)
    except (TypeError, ValueError):
        raise InvalidParamsError("columns must be a whole number >= 1")
    if value < 1:
        raise InvalidParamsError("columns must be a whole number >= 1")
    return value


def image_formats(formats: Any) -> List[str]:
    formats = ["png", "svg"] if formats is None else formats
    if not isinstance(formats, list) or not formats or \
            not all(isinstance(f, str) for f in formats):
        raise InvalidParamsError("formats must be a non-empty list of strings")
    fmts = [f.lower().lstrip(".") for f in formats]
    bad = [f for f in fmts if f not in IMAGE_FORMATS]
    if bad:
        raise InvalidParamsError(f"unsupported image formats: {bad} (use {list(IMAGE_FORMATS)})")
    return list(dict.fromkeys(fmts))


def target_path(path: str, replace: bool) -> Path:
    target = Path(path).expanduser().resolve()
    if target.suffix.lower() != ".oom":
        target = target.with_name(target.name + ".oom")
    if not target.parent.is_dir():
        raise InvalidParamsError(f"directory {target.parent} does not exist")
    if target.exists():
        if not target.is_file():
            raise InvalidParamsError(f"{target} exists and is not a file")
        if not replace:
            raise InvalidParamsError(f"{target} already exists; pass replace=true to rebuild it")
    return target


def image_dir(folder: Any) -> Path:
    if not isinstance(folder, str) or not folder.strip():
        raise InvalidParamsError("images folder must be a path")
    out_dir = Path(folder).expanduser().resolve()
    if not out_dir.is_dir():
        raise InvalidParamsError(f"directory {out_dir} does not exist")
    return out_dir


def unique_file_names(names: List[str]) -> List[str]:
    """File-system-safe names, one per input, unique case-insensitively."""
    out, used = [], set()
    for raw in names:
        base = re.sub(r"[^\w.-]+", "_", raw or "").strip("_.") or "diagram"
        name, n = base, 2
        while name.lower() in used:
            name, n = f"{base}_{n}", n + 1
        used.add(name.lower())
        out.append(name)
    return out


# ----------------------------------------------------------------------
# shared helpers
# ----------------------------------------------------------------------
def package_of(spec: Dict[str, Any]) -> Dict[str, str]:
    out = {e["name"]: e.get("package", "") for e in spec.get("enums", [])}
    out.update({c["name"]: c.get("package", "") for c in spec.get("classes", [])})
    return out


def default_diagrams(spec: Dict[str, Any]) -> List[Dict[str, Any]]:
    """One diagram per package, in order of first appearance."""
    seen: List[str] = []
    for pkg in package_of(spec).values():
        if pkg not in seen:
            seen.append(pkg)
    return [{"name": p or spec["name"], "package": p} for p in seen]


def to_code(name: str) -> str:
    return re.sub(r"\W+", "_", name.strip()).strip("_") or "x"


def _objects(spec: Dict[str, Any], key: str) -> List[Dict[str, Any]]:
    items = spec.get(key) or []
    if not isinstance(items, list):
        raise InvalidParamsError(f"spec.{key} must be a list")
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise InvalidParamsError(f"spec.{key}[{i}] must be an object")
    return items


def _strings(owner: str, what: str, items: Any) -> List[str]:
    if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
        raise InvalidParamsError(f"{owner}: {what} must be a list of strings")
    return items


def _unique(what: str, values: List[str]) -> None:
    dup = sorted({v for v in values if values.count(v) > 1})
    if dup:
        raise InvalidParamsError(f"duplicate {what}: {dup}")


def _flags(owner: str, obj: Dict[str, Any], keys: Tuple[str, ...]) -> None:
    for key in keys:
        if key in obj and not isinstance(obj[key], bool):
            raise InvalidParamsError(f"{owner}: {key} must be true or false")
