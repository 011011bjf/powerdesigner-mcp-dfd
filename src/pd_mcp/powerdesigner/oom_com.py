"""UML class diagrams on PowerDesigner Object-Oriented Models (.oom) over COM.

Live-verified on PD 16.7.1.6488:

* ``CreateModel(PdOOM.cls_Model=403775584, "", 1)`` creates an empty OOM;
  ``Model.Save(path)`` binds it to a file (there is no SaveAs).
* Classes, interfaces and associations live in packages / the model;
  ``Association.Object1/Object2`` are the A/B ends, and PD draws the RoleA
  multiplicity and name at the Object1 end.
* ``Diagram.AttachObject(cls)`` draws a class; a link needs
  ``Diagram.AttachLinkObject(link, sourceSym, destSym)`` with the symbols found
  by ``Diagram.FindSymbol(obj, True)`` - the 1-argument form draws new copies
  of both classes.
* ``AutoLayoutWithOptions(0, 0, False)`` is PD's hierarchical layout (kept as
  style ``auto``); the default style is the compact grid of ``oom_layout``.

Spec validation lives in ``oom_spec`` (no COM), object creation in
``oom_build``; this module holds the service and the layout on COM.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..errors import (InvalidParamsError, ModelNotFoundError, NotSupportedError,
                      ObjectNotFoundError, OperationFailedError)
from .com_adapter import _iter_coll, _model_file, _safe, _set_name_code, _try_set
from .oom_build import build_diagrams, build_objects
from .oom_layout import Box, Edge, compute_layout
from .oom_spec import (_validate_spec, columns_arg, image_dir, image_formats, layout_args,
                       normalise_spec, spacing_arg, style_arg, target_path, to_code,
                       unique_file_names)
from .svg_check import check_svg

log = logging.getLogger("pdmcp.oom")

PD_OOM_MODEL = 403775584
LINK_TYPES = ("AssociationSymbol", "DependencySymbol", "GeneralizationSymbol",
              "RealizationSymbol", "InnerLinkSymbol")
NODE_TYPES = ("ClassSymbol", "InterfaceSymbol")
SPACING_STEPS = (1.0, 1.3, 1.7)       # tried in order until the check is clean


class OomService:
    """Class-diagram operations, run on the adapter's single COM thread."""

    def __init__(self, adapter: Any):
        if adapter.__class__.__name__ != "ComAdapter":
            raise NotSupportedError(
                "class-diagram tools need the PowerDesigner COM backend")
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
            if entry["key"] == key or entry["obj"] is m:
                entry.update(obj=m, key=key, file=file)
                return mid
        self._counter += 1
        mid = f"oom{self._counter}"
        self._models[mid] = {"obj": m, "file": file, "key": key}
        return mid

    def _model(self, model_id: str) -> Any:
        entry = self._models.get(model_id)
        if entry is None:
            raise ModelNotFoundError(model_id)
        return entry["obj"]

    def _info(self, mid: str, m: Any) -> Dict[str, Any]:
        # Model.Classes / Model.Interfaces already include every package's (live-verified)
        classes = _count(_safe(m, "Classes", None)) + _count(_safe(m, "Interfaces", None))
        return {"model_id": mid, "name": _safe(m, "Name", ""), "code": _safe(m, "Code", ""),
                "file": _model_file(m),
                "counts": {"classes": classes,
                           "associations": _count(_safe(m, "Associations", None)),
                           "dependencies": _count(_safe(m, "Dependencies", None)),
                           "constraints": _count(_safe(m, "BusinessRules", None)),
                           "diagrams": _count(_safe(m, "ClassDiagrams", None))},
                "diagrams": [_safe(d, "Name", "") for d in _iter_coll(_safe(m, "ClassDiagrams", None))]}

    # ------------------------------------------------------------------
    # model management
    # ------------------------------------------------------------------
    def open_model(self, path: str) -> Dict[str, Any]:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise ObjectNotFoundError("File", path)

        def do():
            m = self._find_open(p) or self._a._app.OpenModel(str(p), 0)
            if m is None:
                raise OperationFailedError(f"PowerDesigner could not open {p}")
            if _class_kind(m) != PD_OOM_MODEL:
                raise InvalidParamsError(f"{p} is not an Object-Oriented Model (.oom)")
            return self._info(self._register(m, str(p)), m)
        return self._call(do)

    def list_models(self) -> List[Dict[str, Any]]:
        def do():
            return [self._info(self._register(m, _model_file(m)), m)
                    for m in _iter_coll(self._a._app.Models) if _class_kind(m) == PD_OOM_MODEL]
        return self._call(do)

    def save(self, model_id: str) -> Dict[str, Any]:
        self._model(model_id)

        def do():
            m = self._model(model_id)          # looked up here: a reload may replace it
            _save_bound(m)
            return {"model_id": model_id, "file": _model_file(m), "saved": True}
        return self._call(do)

    def close(self, model_id: str, save: bool = False) -> Dict[str, Any]:
        self._model(model_id)

        def do():
            m = self._model(model_id)
            if save:
                _save_bound(m)
            m.Close()
            self._models.pop(model_id, None)
            return {"model_id": model_id, "closed": True, "saved": save}
        return self._call(do)

    def _find_open(self, path: Path) -> Any:
        want = os.path.normcase(str(path))
        for m in _iter_coll(self._a._app.Models):
            f = _model_file(m)
            if f and os.path.normcase(str(Path(f).resolve())) == want:
                return m
        return None

    # ------------------------------------------------------------------
    # build from a spec
    # ------------------------------------------------------------------
    def from_spec(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        # everything is validated before PowerDesigner touches the target file
        spec = normalise_spec(spec)
        _validate_spec(spec)
        target = target_path(spec["path"], spec.get("replace", False))
        images = image_dir(spec["images_folder"]) if spec.get("images_folder") else None
        lay = layout_args(spec.get("layout"))
        mid, diagrams = self._call(lambda: self._build_into(spec, target))
        layout = self.layout(mid, **lay)
        self.save(mid)
        result = {"model": self._call(lambda: self._info(mid, self._model(mid))),
                  "diagrams": diagrams, "layout": layout,
                  "ok": layout["ok"], "errors": layout["errors"]}
        if images is not None:
            result["images"] = self.export_images(mid, str(images))
        return result

    def _build_into(self, spec: Dict[str, Any], target: Path) -> Tuple[str, List[Dict[str, Any]]]:
        """Build into a temporary file first: the old model stays intact until
        the new one is saved.  COM thread."""
        tmp = target.with_name(f"~pdmcp_{os.getpid()}_{target.name}")
        m = self._a._app.CreateModel(PD_OOM_MODEL, "", 1)
        if m is None:
            raise OperationFailedError("PowerDesigner could not create an OOM")
        try:
            _set_name_code(m, spec["name"], spec.get("code") or to_code(spec["name"]))
            objs = build_objects(m, spec)
            diagrams = build_diagrams(m, spec, objs)
            m.Save(str(tmp))
            m.Close()
        except Exception:
            _close_quietly(m)
            _unlink_quietly(tmp)
            raise
        try:
            self._close_copies(target)
            os.replace(tmp, target)
        except Exception as exc:
            _unlink_quietly(tmp)
            raise OperationFailedError(f"could not replace {target} (is it locked?): {exc}")
        m = self._a._app.OpenModel(str(target), 0)
        if m is None:
            raise OperationFailedError(f"PowerDesigner could not open {target}")
        return self._register(m, str(target)), diagrams

    # ------------------------------------------------------------------
    # layout and checks
    # ------------------------------------------------------------------
    def layout(self, model_id: str, diagram: str = "", style: str = "compact",
               spacing: float = 1.0, columns: Optional[int] = None,
               check: bool = True) -> Dict[str, Any]:
        """``compact`` (default): grid + own track per line + one port per link
        end.  With ``check`` the model is saved and reopened - PowerDesigner
        places link labels for good only when it loads a model - then exported
        to SVG and checked; while anything overlaps the spacing is raised
        (x1.3, x1.7).  ``auto``: PowerDesigner's hierarchical AutoLayout."""
        style, spacing, columns = style_arg(style), spacing_arg(spacing), columns_arg(columns)
        if not isinstance(check, bool):
            raise InvalidParamsError("check must be true or false")

        def names_and_file():
            m = self._model(model_id)
            return [_safe(d, "Name", "") for d in _diagrams(m, diagram)], _model_file(m)
        names, file = self._call(names_and_file)
        out, errors = [], []
        for name in names:
            try:
                out.append({"diagram": name, **self._layout_one(model_id, name, style,
                                                                 spacing, columns, check)})
            except Exception as exc:           # one bad diagram must not stop the rest
                log.warning("layout of %s failed: %s", name, exc)
                out.append({"diagram": name, "error": str(exc)})
                errors.append(f"{name}: {exc}")
        laid_out = len(errors) < len(names)
        return {"style": style, "diagrams": out, "ok": not errors, "errors": errors,
                "saved": bool(check and file and laid_out)}

    def _layout_one(self, mid, name, style, spacing, columns, check) -> Dict[str, Any]:
        # every try starts from the same class sizes: a pass grows classes that
        # need more ports, and the next try must not inherit that growth
        sizes = self._call(lambda: _fresh_sizes(_diagrams(self._model(mid), name)[0]))

        def apply(k):
            def do():
                d = _diagrams(self._model(mid), name)[0]
                if style == "auto":
                    d.AutoLayoutWithOptions(0, 0, False)
                    return {}
                return _apply_compact(self._a._app, d, k, columns, sizes)
            return self._call(do)

        if not check:
            return {**apply(spacing), "spacing": spacing}
        steps = [spacing] if style == "auto" else [spacing * f for f in SPACING_STEPS]
        tries = []
        for k in steps:
            stats = apply(k)
            tries.append((k, stats, self._reloaded_check(mid, name)))
            if tries[-1][2].get("clean"):
                break
        k, stats, report = pick_best(tries)
        if k != tries[-1][0]:
            stats = apply(k)                   # a wider try was worse: go back to the best
            report = self._reloaded_check(mid, name)
        return {**stats, "spacing": round(k, 2), "check": report}

    def _reloaded_check(self, mid: str, name: str) -> Dict[str, Any]:
        """Save, close and reopen the model, then check the diagram."""
        def do():
            m = self._model(mid)
            file = _model_file(m)
            if not file:                       # never saved: check what is in memory
                return _check_diagram(_diagrams(m, name)[0])
            m.Save()
            m.Close()
            try:
                m = self._a._app.OpenModel(file, 0)
            except Exception:
                m = None
            if m is None:                      # do not keep a closed model registered
                self._models.pop(mid, None)
                raise OperationFailedError(
                    f"PowerDesigner could not reopen {file}; the saved file is intact - "
                    "open it again with open_oom_model")
            self._models[mid]["obj"] = m
            return _check_diagram(_diagrams(m, name)[0])
        return self._call(do)

    def _close_copies(self, target: Path) -> None:
        """Close every open copy of ``target`` (PD may hold several) and forget
        their ids.  Unsaved edits in those copies are discarded.  COM thread."""
        want = os.path.normcase(str(target))
        for _ in range(20):
            old = self._find_open(target)
            if old is None:
                break
            old.Close()
        for mid in [k for k, v in self._models.items()
                    if v["file"] and os.path.normcase(str(Path(v["file"]).resolve())) == want]:
            self._models.pop(mid, None)

    def check_layout(self, model_id: str, diagram: str = "") -> Dict[str, Any]:
        self._model(model_id)
        return self._call(lambda: {"diagrams": [
            {"diagram": _safe(d, "Name", ""), **_check_diagram(d)}
            for d in _diagrams(self._model(model_id), diagram)]})

    def export_images(self, model_id: str, folder: str,
                      formats: Optional[List[str]] = None) -> Dict[str, Any]:
        self._model(model_id)
        out_dir = image_dir(folder)
        fmts = image_formats(formats)

        def do():
            diagrams = list(_iter_coll(_safe(self._model(model_id), "ClassDiagrams", None)))
            names = unique_file_names([_safe(d, "Name", "") for d in diagrams])
            files = []
            for d, name in zip(diagrams, names):
                for f in fmts:
                    target = out_dir / f"{name}.{f}"
                    if target.exists():
                        target.unlink()
                    d.ExportImage(str(target))
                    files.append(str(target))
            return {"files": files}
        return self._call(do)


# ----------------------------------------------------------------------
# layout on COM
# ----------------------------------------------------------------------
def _rect_size(sym: Any) -> Tuple[int, int]:
    r = sym.Rect
    return abs(r.Right - r.Left), abs(r.Top - r.Bottom)


def _nodes(d: Any) -> List[Any]:
    return [s for s in _iter_coll(d.Symbols) if _safe(s, "ObjectType", "") in NODE_TYPES]


def _symbol_sizes(d: Any) -> Dict[Any, Tuple[int, int]]:
    """{ObjectID: (width, height)} of the class symbols of a diagram."""
    return {_safe(_safe(s, "Object", None), "ObjectID", None): _rect_size(s) for s in _nodes(d)}


def _fresh_sizes(d: Any) -> Dict[Any, Tuple[int, int]]:
    """Sizes PD gives the classes for their text alone.  A compact pass
    freezes taller boxes (more ports); letting PD fit them again first keeps
    a second layout from inheriting that height."""
    for s in _nodes(d):
        _try_set(s, AutoAdjustToText=True)
    _check_diagram(d)          # PD sizes symbols to their text only when it draws them
    return _symbol_sizes(d)


def _apply_compact(app: Any, d: Any, spacing: float, columns: Optional[int],
                   sizes: Optional[Dict[Any, Tuple[int, int]]] = None) -> Dict[str, Any]:
    boxes, edges, node_sym, link_sym = _layout_input(d, sizes or {})
    stats = compute_layout(boxes, edges, spacing=spacing, columns=columns)
    for b in boxes:
        sym = node_sym[b.key]
        _try_set(sym, AutoAdjustToText=False)       # keep the size we planned for
        x1, y1 = round(b.x), round(b.y)
        sym.Rect = app.NewRect(x1, -y1, x1 + round(b.width), -(y1 + round(b.height)))
    for e in edges:
        if not e.points:
            continue
        sym = link_sym[e.key]
        pts = app.NewPtList()
        for x, y in e.points:
            pts.Add(app.NewPoint(round(x), -round(y)))
        sym.ListOfPoints = pts
        for attr in ("SourceTextOffset", "DestinationTextOffset", "CenterTextOffset"):
            _try_set(sym, **{attr: app.NewPoint(0, 0)})
    return {"classes": len(boxes), "links": len(edges), **stats}


def _layout_input(d: Any, sizes: Dict[Any, Tuple[int, int]]):
    """Boxes and edges for ``compute_layout``, with the symbols they stand for."""
    boxes, edges, node_sym, link_sym = [], [], {}, {}
    by_oid: Dict[Any, int] = {}
    for s in _nodes(d):
        key = len(node_sym)
        node_sym[key] = s
        oid = _safe(_safe(s, "Object", None), "ObjectID", None)
        w, h = sizes.get(oid) or _rect_size(s)
        boxes.append(Box(key, w, h))
        by_oid[oid] = key
    for s in _iter_coll(d.Symbols):
        if _safe(s, "ObjectType", "") not in LINK_TYPES:
            continue
        src = by_oid.get(_end_oid(s, "SourceSymbol"))
        dst = by_oid.get(_end_oid(s, "DestinationSymbol"))
        if src is None or dst is None:
            continue
        key = len(link_sym)
        link_sym[key] = s
        sl, dl = _end_labels(s)
        edges.append(Edge(key, src, dst, sl, dl))
    return boxes, edges, node_sym, link_sym


def _end_oid(sym: Any, end: str) -> Any:
    return _safe(_safe(_safe(sym, end, None), "Object", None), "ObjectID", None)


def _end_labels(sym: Any) -> Tuple[Tuple[str, ...], Tuple[str, ...]]:
    """Texts PD draws at the source and destination ends of a link symbol."""
    obj = _safe(sym, "Object", None)
    if _safe(sym, "ObjectType", "") != "AssociationSymbol":
        return (), ()
    a = (_safe(obj, "RoleAMultiplicity", "") or "", _safe(obj, "RoleAName", "") or "")
    b = (_safe(obj, "RoleBMultiplicity", "") or "", _safe(obj, "RoleBName", "") or "")
    # PD draws RoleA at Object1's end.  Compare by Name and Code: ObjectID
    # read through Object1 and through SourceSymbol.Object does not compare
    # equal over COM (live-verified), which silently swapped both ends.
    src_obj = _safe(_safe(sym, "SourceSymbol", None), "Object", None)
    first = _safe(obj, "Object1", None)
    same = all(_safe(src_obj, k, None) == _safe(first, k, None) for k in ("Name", "Code"))
    return (a, b) if same else (b, a)


def _check_diagram(d: Any) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="pdmcp_svg_") as tmp:
        target = Path(tmp) / "diagram.svg"
        d.ExportImage(str(target))
        return check_svg(str(target))


def score(report: Dict[str, Any]) -> int:
    """Lower is better.  A label crossed by a line is a blemish; anything else
    (overlapping labels, lines or classes) counts ten times as much."""
    c = report.get("counts", {})
    return (10 * (c.get("label_overlap", 0) + c.get("line_overlap", 0) +
                  c.get("line_on_class", 0) + c.get("class_overlap", 0) +
                  c.get("label_on_class", 0)) + c.get("label_on_line", 0))


def pick_best(tries: List[Tuple[float, Dict[str, Any], Dict[str, Any]]]):
    """The (spacing, stats, report) with the lowest score; the tighter spacing
    (earlier try) wins a tie."""
    if not tries:
        raise ValueError("no layout tries")
    return min(enumerate(tries), key=lambda it: (score(it[1][2]), it[0]))[1]


# ----------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------
def _save_bound(m: Any) -> None:
    """Save a model that has a file; PD would open a modal Save As dialog
    for one that has none and block the COM thread."""
    if not _model_file(m):
        raise InvalidParamsError("this model has no file yet; save it once in PowerDesigner "
                                 "or rebuild it with class_diagram_from_spec")
    m.Save()


def _diagrams(m: Any, name: str) -> List[Any]:
    found = [d for d in _iter_coll(_safe(m, "ClassDiagrams", None))
             if not name or _safe(d, "Name", "") == name or _safe(d, "Code", "") == name]
    if not found:
        raise ObjectNotFoundError("ClassDiagram", name or "(any)")
    return found


def _class_kind(m: Any) -> Optional[int]:
    try:
        return int(str(_safe(m, "ClassKind", "")).strip())
    except ValueError:
        return None


def _count(coll: Any) -> int:
    try:
        return int(coll.Count)
    except Exception:
        return 0


def _close_quietly(m: Any) -> None:
    try:
        m.Close()
    except Exception as exc:
        log.warning("could not close a model: %s", exc)


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        log.warning("could not remove %s: %s", path, exc)


__all__ = ["OomService", "normalise_spec", "pick_best", "score"]
