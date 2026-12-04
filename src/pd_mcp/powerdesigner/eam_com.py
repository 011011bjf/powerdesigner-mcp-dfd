"""C4 diagrams (context, containers, components) on PowerDesigner's
Enterprise Architecture Model (``.eam``).

PowerDesigner has no C4 notation; its architecture model has the building
blocks, and this service maps them.  Live-verified on PD 16.7.1.6488:

    C4 element           PowerDesigner object      collection / creation
    -------------------  ------------------------  ---------------------------
    person               Role                      Model.Roles
    software system      System                    Model.Systems
    external system      System (type label)       Model.Systems
    container            Application               System.EnterpriseApplications
    database             Database                  System.Databases
    component            Component                 Model.Components
    boundary             Architecture Area         Model.ArchitectureAreas
    interaction          Application Link          Model.ApplicationLinks
    person -> software   Role Association          <owner>.RoleAssociations

Behaviour that shaped the code:

* ``CreateModel`` of an EAM works, but ``Model.Save()`` on an unsaved model
  writes into whatever folder the workspace is using.  A model is therefore
  created by copying ``ShellNew\\PDModel16.eam`` to the target path first.
* Several diagrams share one set of objects: ``Diagram.AttachObject`` of an
  object already in another diagram gives a second symbol of the same object.
* An Architecture Area attaches *with* symbols for its ``AttachedObjects``;
  those sub-symbols must be reused (attaching the members again duplicates
  them) and the links between members are only drawn when they end on them.
* Link names and the Comment line are hidden by default; they show once
  ``ApplicationLink.DisplayName`` and ``<kind>.Comment`` are switched on in the
  diagram's DisplayPreferences.
* A Role Association cannot be named: its text is ``AssociationType`` (free
  text) and its default label also prints the owner's name, which is hidden.
* Symbols with "auto adjust to text" shrink on load; it is switched off.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..errors import (InvalidParamsError, ModelNotFoundError, NotSupportedError,
                      ObjectNotFoundError, OperationFailedError, PdMcpError)
from .com_adapter import _coll_count, _iter_coll, _model_file, _safe, _set_name_code, _try_set
from .dfd_com import (_class_kind, _close_model, _close_quietly, _discard,
                      _normalise_target, _pd_code)

log = logging.getLogger("pdmcp.c4")

EAM_MODEL = 1377159070
TEMPLATE_RELPATH = Path("ShellNew") / "PDModel16.eam"
DIAGRAM_TEMPLATE = "|Diagram=ApplicationArchitectureDiagram"

# element kind -> (creation collection, default type label)
KINDS: Dict[str, Tuple[str, str]] = {
    "person": ("Roles", "Persona"),
    "system": ("Systems", "Sistema de software"),
    "external_system": ("Systems", "Sistema externo"),
    "container": ("EnterpriseApplications", "Contenedor"),
    "database": ("Databases", "Contenedor"),
    "component": ("Components", "Componente"),
}
PREF_KINDS = ("Role", "System", "EnterpriseApplication", "Database", "Component",
              "ArchitectureArea")
DASHED = 2           # PowerDesigner dash style used for the boundary
LABEL_PROTOCOL = re.compile(r"^(?P<label>.*?)(?: \[(?P<protocol>[^\]]+)\])?$", re.S)


class EamService:
    """C4 operations over an Enterprise Architecture Model, on the COM thread."""

    def __init__(self, adapter: Any):
        if adapter.__class__.__name__ != "ComAdapter":
            raise NotSupportedError("C4 tools need the PowerDesigner COM backend")
        self._a = adapter
        self._models: Dict[str, Dict[str, Any]] = {}
        self._counter = 0

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    def _call(self, fn):
        if not self._a.is_connected():
            self._a.connect()
        return self._a._disp.call(fn)

    def _register(self, m: Any, file: Optional[str]) -> str:
        key = os.path.normcase(str(Path(file).resolve())) if file else \
            "oid:" + str(_safe(m, "ObjectID", "") or id(m))
        for mid, entry in self._models.items():
            if entry["key"] == key:
                entry["obj"] = m
                return mid
        self._counter += 1
        mid = f"c4_{self._counter}"
        self._models[mid] = {"obj": m, "file": file, "key": key}
        return mid

    def _model(self, model_id: str) -> Any:
        entry = self._models.get(model_id)
        if entry is None:
            raise ModelNotFoundError(model_id)
        return entry["obj"]

    def _template_path(self) -> Path:
        override = os.environ.get("PDMCP_EAM_TEMPLATE")
        home = _safe(self._a._app, "HomeDirectory", "") or ""
        path = Path(override) if override else Path(home) / TEMPLATE_RELPATH
        if not path.is_file():
            raise OperationFailedError(
                f"EAM template not found at {path}; set PDMCP_EAM_TEMPLATE to an empty .eam")
        return path

    # ------------------------------------------------------------------
    # model management
    # ------------------------------------------------------------------
    def create_model(self, name: str, path: str, code: str = "",
                     comment: str = "") -> Dict[str, Any]:
        target = _normalise_target(path, ".eam", "an architecture model")

        def do():
            shutil.copyfile(self._template_path(), target)
            m = None
            try:
                m = self._a._app.OpenModel(str(target), 0)
                if m is None:
                    raise OperationFailedError(f"PowerDesigner could not open {target}")
                _set_name_code(m, name, code or _pd_code(name))
                if comment:
                    _try_set(m, Comment=comment)
                m.Save()
            except Exception:
                _discard(m, target)
                raise
            return self._info(self._register(m, str(target)), m)
        return self._call(do)

    def open_model(self, path: str) -> Dict[str, Any]:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise ObjectNotFoundError("File", path)

        def do():
            m = self._a._app.OpenModel(str(p), 0)
            if m is None:
                raise OperationFailedError(f"PowerDesigner could not open {p}")
            if _class_kind(m) != EAM_MODEL:
                _close_quietly(m)
                raise InvalidParamsError("not an Enterprise Architecture Model (.eam)")
            return self._info(self._register(m, str(p)), m)
        return self._call(do)

    def list_models(self) -> List[Dict[str, Any]]:
        def do():
            return [self._info(self._register(m, _model_file(m)), m)
                    for m in _iter_coll(self._a._app.Models) if _class_kind(m) == EAM_MODEL]
        return self._call(do)

    def save(self, model_id: str) -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            m.Save()
            return {"model_id": model_id, "file": _model_file(m), "saved": True}
        return self._call(do)

    def close(self, model_id: str, save: bool = False) -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            if save:
                m.Save()
            _close_model(m)
            self._models.pop(model_id, None)
            return {"model_id": model_id, "closed": True, "saved": save}
        return self._call(do)

    def _info(self, mid: str, m: Any) -> Dict[str, Any]:
        inv = _inventory(m)
        return {"model_id": mid, "name": _safe(m, "Name", ""), "code": _safe(m, "Code", ""),
                "file": _model_file(m),
                "counts": {"elements": len(inv["elements"]), "relations": len(inv["relations"]),
                           "views": len(inv["views"])}}

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------
    def from_spec(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        """Build a whole C4 model: elements, relations and views, then save."""
        _validate_spec(spec)
        info = self.create_model(spec["name"], spec["path"], spec.get("code", ""),
                                 spec.get("comment", ""))
        mid = info["model_id"]
        step = "build"
        try:
            self._call(lambda: self._build(self._model(mid), spec))
            step = "save"
            self.save(mid)
            step = "check"
            check = self.check(mid)
        except PdMcpError as exc:
            self._abandon(mid, info["file"])
            raise OperationFailedError(f"{step}: {exc.message}", exc.to_dict())
        except Exception:
            self._abandon(mid, info["file"])
            raise
        return {"model": self._call(lambda: self._info(mid, self._model(mid))), "check": check}

    def _abandon(self, mid: str, file: str) -> None:
        """Undo a failed spec: close the model and remove the file this call made."""
        try:
            self.close(mid, save=False)
        except Exception as exc:
            log.warning("could not close %s after a failed spec: %s", mid, exc)
        try:
            Path(file).unlink()
        except OSError as exc:
            log.warning("could not remove %s: %s", file, exc)

    def _build(self, m: Any, spec: Dict[str, Any]) -> None:
        app = self._a._app
        objs: Dict[str, Any] = {}
        kinds: Dict[str, str] = {}
        for el in spec["elements"]:                  # parents are created first
            parent = objs.get(el.get("parent", ""))
            objs[el["code"]] = _create_element(m, el, parent)
            kinds[el["code"]] = el["kind"]
        rels: Dict[str, Dict[str, Any]] = {}
        for rel in spec["relations"]:
            rels[rel["code"]] = _create_relation(m, rel, objs, kinds)
        for view in spec["views"]:
            _build_view(app, m, view, objs, rels, kinds)
        _drop_empty_process_maps(m)

    # ------------------------------------------------------------------
    # reading, checks, matrix, images
    # ------------------------------------------------------------------
    def get_structure(self, model_id: str) -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            inv = _inventory(m)
            return {"elements": [{k: v for k, v in e.items() if k != "obj"} for e in inv["elements"]],
                    "relations": [{k: v for k, v in r.items() if k != "obj"} for r in inv["relations"]],
                    "views": inv["views"]}
        return self._call(do)

    def check(self, model_id: str) -> Dict[str, Any]:
        m = self._model(model_id)
        return self._call(lambda: _check(_inventory(m)))

    def relationship_matrix(self, model_id: str, output_path: str = "") -> Dict[str, Any]:
        m = self._model(model_id)
        out = None
        if output_path:
            out = Path(output_path).expanduser().resolve()
            if out.suffix.lower() not in (".md", ".csv"):
                raise InvalidParamsError("output_path must be a .md or .csv file")
            if not out.parent.is_dir():
                raise InvalidParamsError(f"directory {out.parent} does not exist")

        def do():
            rows = _matrix_rows(_inventory(m))
            text = _matrix_text(rows, as_csv=bool(out and out.suffix.lower() == ".csv"))
            if out is not None:
                out.write_text(text, encoding="utf-8")
            return {"rows": rows, "count": len(rows), "file": str(out) if out else None,
                    "text": text}
        return self._call(do)

    def export_images(self, model_id: str, folder: str) -> Dict[str, Any]:
        m = self._model(model_id)
        out_dir = Path(folder).expanduser().resolve()
        if not out_dir.is_dir():
            raise InvalidParamsError(f"directory {out_dir} does not exist")

        def do():
            files = []
            for i, d in enumerate(_diagrams(m)):
                name = re.sub(r"[^\w.-]+", "_", _safe(d, "Name", "")).strip("_.") or "vista"
                target = out_dir / f"{i:02d}_{name}.png"
                # a diagram that was never shown has no text extents, so the export
                # is cropped at the symbol rectangles and loses the labels under them
                _try_call(d, "OpenView")
                d.ExportImage(str(target))
                _try_call(d, "CloseView")
                files.append(str(target))
            return {"files": files}
        return self._call(do)


# ----------------------------------------------------------------------
# creating objects
# ----------------------------------------------------------------------
def _create_element(m: Any, el: Dict[str, Any], parent: Any) -> Any:
    coll, default_label = KINDS[el["kind"]]
    if parent is not None and coll not in ("EnterpriseApplications", "Databases"):
        raise InvalidParamsError(f"{el['code']}: only containers and databases can have a parent system")
    owner = parent if parent is not None else m
    obj = getattr(owner, coll).CreateNew()
    _set_name_code(obj, el["name"], _pd_code(el["code"]))
    _try_set(obj, Stereotype=el.get("type_label", default_label))
    text = "\r\n".join(p for p in (el.get("technology", ""), el.get("description", "")) if p)
    if text:
        _try_set(obj, Comment=text)
    return obj


def _relation_label(rel: Dict[str, Any]) -> str:
    return f"{rel['label']} [{rel['protocol']}]" if rel.get("protocol") else rel["label"]


def _create_relation(m: Any, rel: Dict[str, Any], objs: Dict[str, Any],
                     kinds: Dict[str, str]) -> Dict[str, Any]:
    """A person acting on software is a Role Association (as the guide asks);
    everything else is an Application Link.  Returns {obj, ends, type}."""
    a, b = objs[rel["from"]], objs[rel["to"]]
    label = _relation_label(rel)
    if kinds[rel["from"]] == "person" and kinds[rel["to"]] != "person" \
            and _safe(b, "RoleAssociations", None) is not None:
        ra = b.RoleAssociations.CreateNew()
        ra.RolePlayer = a
        ra.AssociationType = label
        if rel.get("purpose"):
            _try_set(ra, Comment=rel["purpose"])
        return {"obj": ra, "ends": (a, b), "type": "RoleAssociation"}
    link = m.ApplicationLinks.CreateNew()
    link.Object1, link.Object2 = a, b
    _set_name_code(link, label, _pd_code(rel["code"]))
    if rel.get("purpose"):
        _try_set(link, Comment=rel["purpose"])
    return {"obj": link, "ends": (a, b), "type": "ApplicationLink"}


# ----------------------------------------------------------------------
# views
# ----------------------------------------------------------------------
def _oid(obj: Any) -> str:
    return str(_safe(obj, "ObjectID", "") or id(obj))


def _try_call(obj: Any, method: str) -> None:
    try:
        getattr(obj, method)()
    except Exception as exc:
        log.warning("%s.%s failed: %s", _safe(obj, "Name", "?"), method, exc)


def _prepare_diagram(d: Any) -> None:
    """Show comments, link names and role-association texts (hidden by default)."""
    prefs = d.GetAttribute("DisplayPreferences")
    for kind in PREF_KINDS:
        prefs = prefs.replace(f"{kind}.Comment=No", f"{kind}.Comment=Yes")
    for old, new in (("ApplicationLink.DisplayName=No", "ApplicationLink.DisplayName=Yes"),
                     ("RoleAssociation.DisplayName=Yes", "RoleAssociation.DisplayName=No"),
                     ("RoleAssociation.AssociationType=No", "RoleAssociation.AssociationType=Yes"),
                     ("RoleAssociation.Stereotype=Yes", "RoleAssociation.Stereotype=No")):
        prefs = prefs.replace(old, new)
    d.SetAttribute("DisplayPreferences", prefs)


def _place(app: Any, sym: Any, rect: List[float]) -> None:
    x, y, w, h = rect
    _try_set(sym, AutoAdjustToText=False)          # else PD shrinks it on load
    sym.Rect = app.NewRect(int(x), int(y), int(x + w), int(y - h))


def _build_view(app: Any, m: Any, view: Dict[str, Any], objs: Dict[str, Any],
                rels: Dict[str, Dict[str, Any]], kinds: Dict[str, str]) -> None:
    d = m.ApplicationArchitectureDiagrams.CreateNew()
    d.Name = view["name"]
    _try_set(d, Code=_pd_code(view["code"]))
    _prepare_diagram(d)
    syms: Dict[str, Any] = {}                      # element code -> symbol in this view
    boundary = view.get("boundary")
    if boundary:
        area = m.ArchitectureAreas.CreateNew()
        _set_name_code(area, boundary["name"], _pd_code(boundary["code"]))
        for code in boundary["members"]:
            area.AttachedObjects.Add(objs[code])
        a_sym = d.AttachObject(area)               # first: it brings the members' symbols
        _place(app, a_sym, boundary["rect"])
        _try_set(a_sym, DashStyle=DASHED)
        by_oid = {_oid(_safe(s, "Object", None)): s for s in _iter_coll(a_sym.SubSymbols)}
        for code in boundary["members"]:
            syms[code] = by_oid[_oid(objs[code])]
    for code, rect in view["elements"].items():
        if code not in syms:
            syms[code] = d.AttachObject(objs[code])
        _place(app, syms[code], rect)
    # by default a view draws every relation whose two ends are in it
    codes = view.get("relations") or [c for c, r in rels.items() if _view_has(view, r, objs)]
    offsets = view.get("label_offsets", {})
    pairs: Dict[frozenset, int] = {}                # links already drawn between two symbols
    for rc in codes:
        rel = rels[rc]
        # ends are (role, owner) for role associations and (from, to) otherwise
        src = _symbol_of(syms, objs, rel["ends"][0])
        dst = _symbol_of(syms, objs, rel["ends"][1])
        if rel["type"] == "RoleAssociation":
            # attached owner -> role, which keeps the role as the RolePlayer (attached
            # the other way round PowerDesigner overwrites it with the owner); the ends
            # are then swapped so the line is drawn role -> owner, as the guide shows
            link_sym = d.AttachLinkObject(rel["obj"], dst, src)
            if link_sym is not None:
                link_sym.SourceSymbol, link_sym.DestinationSymbol = src, dst
        else:
            link_sym = d.AttachLinkObject(rel["obj"], src, dst)
        if link_sym is None:
            raise OperationFailedError(f"view {view['code']}: could not draw relation {rc}")
        key = frozenset((_oid(rel["ends"][0]), _oid(rel["ends"][1])))
        _straighten(app, link_sym, src, dst, pairs.get(key, 0))
        pairs[key] = pairs.get(key, 0) + 1
        if rc in offsets:           # nudge a label that would sit on another one
            dx, dy = offsets[rc]
            link_sym.CenterTextOffset = app.NewPoint(int(dx), int(dy))


PARALLEL_GAP = 1800  # distance between two links joining the same pair of symbols


def _rect_of(sym: Any) -> Tuple[float, float, float, float]:
    r = sym.Rect
    return (r.Left, r.Top, r.Right, r.Bottom)            # y grows upwards: top > bottom


def _edge_point(rect, toward) -> Tuple[float, float]:
    """Where the segment from the rectangle's centre to ``toward`` leaves it."""
    left, top, right, bottom = rect
    cx, cy = (left + right) / 2, (top + bottom) / 2
    dx, dy = toward[0] - cx, toward[1] - cy
    if dx == 0 and dy == 0:
        return cx, cy
    scale = min(((right - left) / 2) / abs(dx) if dx else float("inf"),
                ((top - bottom) / 2) / abs(dy) if dy else float("inf"))
    return cx + dx * scale, cy + dy * scale


def straight_points(a_rect, b_rect, nth: int = 0) -> List[Tuple[float, float]]:
    """End points of a straight line joining two symbols, border to border.

    ``nth`` is how many links already join the same pair: later ones are shifted
    sideways (alternating) so that opposite links do not lie on top of each other."""
    ca = ((a_rect[0] + a_rect[2]) / 2, (a_rect[1] + a_rect[3]) / 2)
    cb = ((b_rect[0] + b_rect[2]) / 2, (b_rect[1] + b_rect[3]) / 2)
    p1, p2 = _edge_point(a_rect, cb), _edge_point(b_rect, ca)
    if nth:
        length = max(1.0, ((cb[0] - ca[0]) ** 2 + (cb[1] - ca[1]) ** 2) ** 0.5)
        shift = PARALLEL_GAP * ((nth + 1) // 2) * (1 if nth % 2 else -1)
        nx, ny = -(cb[1] - ca[1]) / length * shift, (cb[0] - ca[0]) / length * shift
        p1, p2 = (p1[0] + nx, p1[1] + ny), (p2[0] + nx, p2[1] + ny)
    return [p1, p2]


def _straighten(app: Any, link_sym: Any, src: Any, dst: Any, nth: int) -> None:
    """Replace PowerDesigner's orthogonal auto-routing (trunks that overlap and
    stack their labels) by a straight line between the two symbols."""
    pts = straight_points(_rect_of(src), _rect_of(dst), nth)
    _try_set(link_sym, CornerStyle=0)               # 1 = orthogonal, re-routes the points
    plist = app.NewPtList()
    for x, y in pts:
        plist.Add(app.NewPoint(int(x), int(y)))
    link_sym.ListOfPoints = plist


def _symbol_of(syms: Dict[str, Any], objs: Dict[str, Any], obj: Any) -> Any:
    for code, sym in syms.items():
        if _oid(objs[code]) == _oid(obj):
            return sym
    raise OperationFailedError("relation end is not in the view")


def _view_has(view: Dict[str, Any], rel: Dict[str, Any], objs: Dict[str, Any]) -> bool:
    present = {_oid(objs[c]) for c in view["elements"]}
    return all(_oid(e) in present for e in rel["ends"])


def _drop_empty_process_maps(m: Any) -> None:
    """The template ships an empty Process Map; remove it once real views exist."""
    if _coll_count(_safe(m, "ApplicationArchitectureDiagrams", None)) == 0:
        return
    for d in list(_iter_coll(_safe(m, "ProcessMapDiagrams", None))):
        if _coll_count(_safe(d, "Symbols", None)) == 0:
            try:
                d.Delete()
            except Exception as exc:
                log.warning("could not remove the default process map: %s", exc)


# ----------------------------------------------------------------------
# reading a model back
# ----------------------------------------------------------------------
def _diagrams(m: Any) -> List[Any]:
    return list(_iter_coll(_safe(m, "ApplicationArchitectureDiagrams", None)))


def _all_symbols(d: Any):
    """Every symbol of a diagram, area sub-symbols included."""
    for s in _iter_coll(_safe(d, "Symbols", None)):
        yield s
        for sub in _iter_coll(_safe(s, "SubSymbols", None)):
            yield sub


def _inventory(m: Any) -> Dict[str, Any]:
    elements: Dict[str, Dict[str, Any]] = {}

    def add(obj: Any, kind: str, parent: Any = None) -> None:
        oid = _oid(obj)
        if oid in elements:
            return
        label = _safe(obj, "Stereotype", "") or ""
        if kind == "system" and "externo" in label.lower():
            kind = "external_system"
        elements[oid] = {"obj": obj, "oid": oid, "kind": kind, "name": _safe(obj, "Name", ""),
                         "code": _safe(obj, "Code", ""), "type_label": label,
                         "description": _safe(obj, "Comment", "") or "",
                         "parent": _safe(parent, "Code", "") if parent is not None else ""}

    for r in _iter_coll(_safe(m, "Roles", None)):
        add(r, "person")
    for s in _iter_coll(_safe(m, "Systems", None)):
        add(s, "system")
        for a in _iter_coll(_safe(s, "EnterpriseApplications", None)):
            add(a, "container", s)
        for db in _iter_coll(_safe(s, "Databases", None)):
            add(db, "database", s)
    for a in _iter_coll(_safe(m, "EnterpriseApplications", None)):
        add(a, "container")
    for db in _iter_coll(_safe(m, "Databases", None)):
        add(db, "database")
    for c in _iter_coll(_safe(m, "Components", None)):
        add(c, "component")

    relations: Dict[str, Dict[str, Any]] = {}
    for lk in _iter_coll(_safe(m, "ApplicationLinks", None)):
        label, proto = _split_label(_safe(lk, "Name", ""))
        relations[_oid(lk)] = {"obj": lk, "oid": _oid(lk), "type": "ApplicationLink",
                               "code": _safe(lk, "Code", ""), "label": label, "protocol": proto,
                               "purpose": _safe(lk, "Comment", "") or "",
                               "from": _oid(_safe(lk, "Object1", None)),
                               "to": _oid(_safe(lk, "Object2", None)), "views": []}
    for e in list(elements.values()):
        for ra in _iter_coll(_safe(e["obj"], "RoleAssociations", None)):
            label, proto = _split_label(_safe(ra, "AssociationType", ""))
            relations[_oid(ra)] = {"obj": ra, "oid": _oid(ra), "type": "RoleAssociation", "code": "",
                                   "label": label, "protocol": proto,
                                   "purpose": _safe(ra, "Comment", "") or "",
                                   "from": _oid(_safe(ra, "RolePlayer", None)), "to": e["oid"],
                                   "views": []}
    areas = []
    for ar in _iter_coll(_safe(m, "ArchitectureAreas", None)):
        areas.append({"name": _safe(ar, "Name", ""),
                      "members": [_oid(o) for o in _iter_coll(_safe(ar, "AttachedObjects", None))]})
    views = []
    for d in _diagrams(m):
        nodes, links = set(), set()
        for s in _all_symbols(d):
            obj = _safe(s, "Object", None)
            if obj is None:
                continue
            (links if str(_safe(s, "ObjectType", "")).endswith("LinkSymbol") else nodes).add(_oid(obj))
        for oid in links:
            if oid in relations:
                relations[oid]["views"].append(_safe(d, "Name", ""))
        views.append({"name": _safe(d, "Name", ""), "nodes": sorted(nodes), "links": sorted(links)})
    return {"elements": list(elements.values()), "relations": list(relations.values()),
            "views": views, "areas": areas}


def _split_label(text: str) -> Tuple[str, str]:
    m = LABEL_PROTOCOL.match(text or "")
    return (m.group("label") or "").strip(), (m.group("protocol") or "")


# ----------------------------------------------------------------------
# checks and matrix
# ----------------------------------------------------------------------
def _issue(code: str, obj: str, message: str) -> Dict[str, str]:
    return {"code": code, "object": obj, "message": message}


def _check(inv: Dict[str, Any]) -> Dict[str, Any]:
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    by_oid = {e["oid"]: e for e in inv["elements"]}
    for e in inv["elements"]:
        who = e["code"] or e["name"]
        if not e["type_label"]:
            warnings.append(_issue("NO_TYPE_LABEL", who, "Element has no type label ([Persona], [Contenedor]...)"))
        if not e["description"]:
            warnings.append(_issue("NO_DESCRIPTION", who, "Element has no description"))
        if e["kind"] in ("container", "database") and not e["parent"]:
            warnings.append(_issue("CONTAINER_OUTSIDE_SYSTEM", who, "Container is not inside a software system"))
    for r in inv["relations"]:
        a, b = by_oid.get(r["from"]), by_oid.get(r["to"])
        who = r["code"] or f"{a['name'] if a else '?'} -> {b['name'] if b else '?'}"
        if not r["label"]:
            errors.append(_issue("RELATION_NO_LABEL", who, "Relation has no action label"))
        if not r["views"]:
            warnings.append(_issue("RELATION_NOT_DRAWN", who, "Relation is in no view"))
        # internal Java calls between components and the context level (system to
        # system) carry no protocol; everything else between software elements does
        context_level = a and b and {a["kind"], b["kind"]} <= {"system", "external_system"}
        if a and b and not r["protocol"] and a["kind"] != "person" and b["kind"] != "person" \
                and not (a["kind"] == b["kind"] == "component") and not context_level:
            warnings.append(_issue("RELATION_NO_PROTOCOL", who, "Relation between software elements has no protocol"))
    for area in inv["areas"]:
        for oid in area["members"]:
            if by_oid.get(oid, {}).get("kind") == "external_system":
                errors.append(_issue("EXTERNAL_INSIDE_BOUNDARY", area["name"],
                                     f"External system '{by_oid[oid]['name']}' is inside the boundary"))
    drawn = {oid for v in inv["views"] for oid in v["nodes"]}
    for e in inv["elements"]:
        if e["oid"] not in drawn:
            warnings.append(_issue("ELEMENT_NOT_DRAWN", e["code"] or e["name"], "Element is in no view"))
    rel_ends = {x for r in inv["relations"] for x in (r["from"], r["to"])}
    for e in inv["elements"]:
        if e["oid"] in drawn and e["oid"] not in rel_ends:
            warnings.append(_issue("ELEMENT_ISOLATED", e["code"] or e["name"], "Element has no relations"))
    _check_dfd_trace(inv, errors, warnings)
    return {"passed": not errors, "errors": errors, "warnings": warnings,
            "summary": {"errors": len(errors), "warnings": len(warnings),
                        "elements": len(inv["elements"]), "relations": len(inv["relations"]),
                        "views": len(inv["views"])}}


def _check_dfd_trace(inv, errors, warnings) -> None:
    """If the model has numbered component modules (code ...M1 - ...M9), each one
    must say which DFD process it implements."""
    modules = {}
    for e in inv["elements"]:
        m = re.search(r"(?:^|[_-])M([1-9])$", e["code"])
        if e["kind"] == "component" and m:
            modules[int(m.group(1))] = e
    if not modules:
        return
    for n in range(1, 10):
        e = modules.get(n)
        if e is None:
            errors.append(_issue("DFD_TRACE_MISSING", f"M{n}", f"No component for DFD process {n}.0"))
        elif f"{n}.0" not in e["description"]:
            warnings.append(_issue("DFD_TRACE_UNLABELLED", e["code"],
                                   f"Description does not name DFD process {n}.0"))


def _matrix_rows(inv: Dict[str, Any]) -> List[Dict[str, Any]]:
    by_oid = {e["oid"]: e for e in inv["elements"]}
    rows = []
    for i, r in enumerate(inv["relations"], 1):
        a, b = by_oid.get(r["from"], {}), by_oid.get(r["to"], {})
        rows.append({"n": i, "code": r["code"], "from": a.get("name", "?"), "to": b.get("name", "?"),
                     "label": r["label"], "protocol": r["protocol"], "purpose": r.get("purpose", ""),
                     "type": r["type"], "views": ", ".join(r["views"])})
    return rows


def _matrix_text(rows: List[Dict[str, Any]], as_csv: bool = False) -> str:
    head = ["#", "Código", "Origen", "Destino", "Relación", "Protocolo", "Finalidad",
            "Tipo PowerDesigner", "Vistas"]
    cells = [[str(r["n"]), r["code"], r["from"], r["to"], r["label"], r["protocol"], r["purpose"],
              r["type"], r["views"]] for r in rows]
    if as_csv:
        import csv
        import io
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(head)
        w.writerows(cells)
        return buf.getvalue()
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")  # noqa: E731
    lines = ["# Matriz de relaciones C4", "", "| " + " | ".join(head) + " |",
             "| " + " | ".join("---" for _ in head) + " |"]
    lines += ["| " + " | ".join(esc(c) for c in row) + " |" for row in cells]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------
# spec validation
# ----------------------------------------------------------------------
def _validate_spec(spec: Dict[str, Any]) -> None:
    if not isinstance(spec, dict):
        raise InvalidParamsError("spec must be an object")
    for key in ("name", "path"):
        if not spec.get(key):
            raise InvalidParamsError(f"spec.{key} is required")
    codes: Dict[str, str] = {}
    for i, el in enumerate(spec.get("elements", [])):
        where = f"spec.elements[{i}]"
        if not isinstance(el, dict) or not el.get("code") or not el.get("name"):
            raise InvalidParamsError(f"{where} needs code and name")
        if el.get("kind") not in KINDS:
            raise InvalidParamsError(f"{where}.kind must be one of {sorted(KINDS)}")
        if el["code"] in codes:
            raise InvalidParamsError(f"{where}: duplicate code '{el['code']}'")
        parent = el.get("parent")
        if parent and codes.get(parent) not in ("system", "external_system"):
            raise InvalidParamsError(f"{where}.parent '{parent}' must be an earlier system")
        codes[el["code"]] = el["kind"]
    rel_codes = set()
    for i, rel in enumerate(spec.get("relations", [])):
        where = f"spec.relations[{i}]"
        if not isinstance(rel, dict) or not rel.get("code") or not rel.get("label"):
            raise InvalidParamsError(f"{where} needs code and label")
        if not isinstance(rel.get("purpose", ""), str):
            raise InvalidParamsError(f"{where}.purpose must be text")
        if rel["code"] in rel_codes:
            raise InvalidParamsError(f"{where}: duplicate code '{rel['code']}'")
        rel_codes.add(rel["code"])
        for end in ("from", "to"):
            if rel.get(end) not in codes:
                raise InvalidParamsError(f"{where}.{end} '{rel.get(end)}' is not an element")
        if codes[rel["from"]] == "person" and codes[rel["to"]] == "person":
            raise InvalidParamsError(f"{where}: a relation between two persons is not allowed")
    for i, view in enumerate(spec.get("views", [])):
        where = f"spec.views[{i}]"
        if not view.get("name") or not view.get("code"):
            raise InvalidParamsError(f"{where} needs name and code")
        els = view.get("elements") or {}
        for code, rect in els.items():
            if code not in codes:
                raise InvalidParamsError(f"{where}.elements: unknown element '{code}'")
            _check_rect(rect, f"{where}.elements.{code}")
        b = view.get("boundary")
        if b:
            _check_rect(b.get("rect"), f"{where}.boundary.rect")
            for code in b.get("members", []):
                if code not in els:
                    raise InvalidParamsError(f"{where}.boundary member '{code}' must also be in elements")
        for rc in view.get("relations", []):
            if rc not in rel_codes:
                raise InvalidParamsError(f"{where}.relations: unknown relation '{rc}'")
        for rc, off in (view.get("label_offsets") or {}).items():
            if rc not in rel_codes or not (isinstance(off, (list, tuple)) and len(off) == 2
                                           and all(isinstance(v, (int, float)) for v in off)):
                raise InvalidParamsError(f"{where}.label_offsets['{rc}'] must be [dx, dy] of a known relation")
    if not spec.get("views"):
        raise InvalidParamsError("spec.views must hold at least one view")


def _check_rect(rect: Any, where: str) -> None:
    if not (isinstance(rect, (list, tuple)) and len(rect) == 4
            and all(isinstance(v, (int, float)) for v in rect)):
        raise InvalidParamsError(f"{where} must be [x, y, width, height]")
