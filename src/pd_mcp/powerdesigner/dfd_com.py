"""Data Flow Diagrams (Yourdon/DeMarco) on PowerDesigner over COM.

PowerDesigner has no DFD model type of its own: a DFD is a Business Process
Model whose process language is "Data Flow Diagram" (``Resource Files\\Process
Languages\\Data Flow Diagram.xpl``).  Live-verified on PD 16.7.1.6488:

* ``CreateModel(PdBPM_Model, "|Language=...")`` ignores the language and
  always yields "Analysis", and the model offers no ChangeProcessLanguage.
  A DFD model is therefore created by copying PowerDesigner's own
  ``Examples\\DFD sample.bpm`` to the target path, opening it and clearing it.
* DFD vocabulary -> BPM objects:
    process          Process (``Composite=True`` gives it a child diagram,
                     its own Processes/Flows/ResourceFlows - the level-N DFD)
    external entity  OrganizationUnit, stereotype "External Entity"
    data store       Resource, stereotype "Data Store"
    data flow        Flow (Source/Destination) between processes/entities;
                     ResourceFlow (Process/Resource + Read/Update/Create/
                     DeleteAccess) between a process and a data store
    data dictionary  Data objects (``Model.Data``), attached to flows via
                     ``flow.Data.Add``; the composition goes in Description
* Link symbols need ``Diagram.AttachLinkObject(link, sourceSym, destSym)``;
  plain AttachObject does not draw them.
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
from .com_adapter import (_coll_count, _iter_coll, _model_file, _safe,
                          _set_name_code, _try_set)
from .dfd_layout import apply_layout
from .dfd_style import apply_styles, validate_style

log = logging.getLogger("pdmcp.dfd")

PD_BPM_MODEL = 1027358876
PD_BPM_DATA = -764527136
DFD_LANGUAGE = "Data Flow Diagram"
ENTITY_STEREOTYPE = "External Entity"
STORE_STEREOTYPE = "Data Store"
TEMPLATE_RELPATH = Path("Examples") / "DFD sample.bpm"
TEMPORAL_MARK = "[evento temporal]"
ACCESS_FLAGS = {"read": "ReadAccess", "create": "CreateAccess",
                "update": "UpdateAccess", "delete": "DeleteAccess"}


class DfdService:
    """DFD operations, run on the adapter's single COM thread."""

    def __init__(self, adapter: Any):
        if adapter.__class__.__name__ != "ComAdapter":
            raise NotSupportedError(
                "DFD tools need the PowerDesigner COM backend (the mock backend "
                "has no process models)")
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
        # Every DFD is a copy of the same template and keeps its ObjectID, so
        # the file path is the identity; ObjectID only covers unsaved models.
        key = os.path.normcase(str(Path(file).resolve())) if file else \
            "oid:" + str(_safe(m, "ObjectID", "") or id(m))
        for mid, entry in self._models.items():
            if entry["key"] == key:
                entry["obj"] = m
                return mid
        self._counter += 1
        mid = f"dfd{self._counter}"
        self._models[mid] = {"obj": m, "file": file, "key": key}
        return mid

    def _model(self, model_id: str) -> Any:
        entry = self._models.get(model_id)
        if entry is None:
            raise ModelNotFoundError(model_id)
        return entry["obj"]

    def _template_path(self) -> Path:
        override = os.environ.get("PDMCP_DFD_TEMPLATE")
        if override:
            path = Path(override)
        else:
            home = _safe(self._a._app, "HomeDirectory", "") or ""
            path = Path(home) / TEMPLATE_RELPATH
        if not path.is_file():
            raise OperationFailedError(
                f"DFD template not found at {path}. PowerDesigner ships it as "
                f"'{TEMPLATE_RELPATH}'; set PDMCP_DFD_TEMPLATE to any .bpm that "
                f"uses the '{DFD_LANGUAGE}' process language")
        return path

    # ------------------------------------------------------------------
    # model management
    # ------------------------------------------------------------------
    def create_model(self, name: str, path: str, code: str = "",
                     comment: str = "") -> Dict[str, Any]:
        target = _normalise_target(path)

        def do():
            shutil.copyfile(self._template_path(), target)
            m = None
            try:
                m = self._a._app.OpenModel(str(target), 0)
                if m is None:
                    raise OperationFailedError(f"PowerDesigner could not open {target}")
                _clear_model(m)
                _set_name_code(m, name, code or _to_code(name))
                if comment:
                    _try_set(m, Comment=comment)
                m.Save()
            except Exception:
                _discard(m, target)
                raise
            mid = self._register(m, str(target))
            return self._info(mid, m)
        return self._call(do)

    def open_model(self, path: str) -> Dict[str, Any]:
        p = Path(path).expanduser().resolve()
        if not p.is_file():
            raise ObjectNotFoundError("File", path)

        def do():
            m = self._a._app.OpenModel(str(p), 0)
            if m is None:
                raise OperationFailedError(f"PowerDesigner could not open {p}")
            try:
                _require_dfd(m)
            except InvalidParamsError:
                _close_quietly(m)
                raise
            mid = self._register(m, str(p))
            return self._info(mid, m)
        return self._call(do)

    def list_models(self) -> List[Dict[str, Any]]:
        def do():
            out = []
            for m in _iter_coll(self._a._app.Models):
                if _class_kind(m) == PD_BPM_MODEL and _language(m) == DFD_LANGUAGE:
                    mid = self._register(m, _model_file(m))
                    out.append(self._info(mid, m))
            return out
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
        flows = list(_walk_flows(m, 0, None))
        return {"model_id": mid, "name": _safe(m, "Name", ""),
                "code": _safe(m, "Code", ""), "file": _model_file(m),
                "language": _language(m),
                "counts": {"external_entities": len(_entities(m)),
                           "data_stores": len(_stores(m)),
                           "processes": len(list(_walk_processes(m, 0, None))),
                           "flows": len(flows),
                           "data_elements": _coll_count(_safe(m, "Data", None))}}

    # ------------------------------------------------------------------
    # objects
    # ------------------------------------------------------------------
    def add_external_entity(self, model_id: str, name: str, code: str = "",
                            comment: str = "", temporal: bool = False) -> Dict[str, Any]:
        """``temporal=True`` models a temporal event (Ward-Mellor clock): it is
        drawn only where a flow uses it and is left out of balancing."""
        m = self._model(model_id)
        if temporal:
            comment = f"{TEMPORAL_MARK} {comment}".strip()
        return self._call(lambda: _node_dict(_add_classified(
            m, "OrganizationUnits", ENTITY_STEREOTYPE, name, code, comment,
            draw=not temporal), "external_entity"))

    def add_data_store(self, model_id: str, name: str, code: str = "",
                       comment: str = "") -> Dict[str, Any]:
        m = self._model(model_id)
        # not drawn yet: a store appears on the diagram(s) where flows use it,
        # which keeps level-1 stores off the context diagram
        return self._call(lambda: _node_dict(_add_classified(
            m, "Resources", STORE_STEREOTYPE, name, code, comment, draw=False), "data_store"))

    def add_process(self, model_id: str, name: str, code: str = "",
                    comment: str = "", parent: str = "") -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            container = m
            if parent:
                container, _ = _find_process(m, parent, model_id)
                _make_composite(container)
            p = container.Processes.CreateNew()
            _set_name_code(p, name, code or _to_code(name))
            if comment:
                _try_set(p, Comment=comment)
            _symbol(_diagram_of(container), p)
            out = _node_dict(p, "process")
            out["parent"] = _safe(container, "Code", "") if parent else None
            return out
        return self._call(do)

    def name_diagram(self, model_id: str, name: str, process: str = "") -> Dict[str, Any]:
        """Rename the top diagram (no process) or a composite process's diagram."""
        m = self._model(model_id)
        if not name.strip():
            raise InvalidParamsError("name must not be empty")

        def do():
            owner = _find_process(m, process, model_id)[0] if process else m
            diagram = _diagram_of(owner)
            diagram.Name = name
            return {"diagram": _safe(diagram, "Name", ""),
                    "process": _safe(owner, "Code", "") if process else None}
        return self._call(do)

    def decompose_process(self, model_id: str, process: str) -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            p, _ = _find_process(m, process, model_id)
            _make_composite(p)
            return {"process": _safe(p, "Code", ""), "composite": True,
                    "diagram": _safe(_diagram_of(p), "Name", "")}
        return self._call(do)

    def add_data_element(self, model_id: str, name: str, code: str = "",
                         definition: str = "", comment: str = "") -> Dict[str, Any]:
        m = self._model(model_id)
        return self._call(lambda: _data_dict(
            _upsert_data(m, name, code, definition, comment), []))

    def add_flow(self, model_id: str, source: str, destination: str,
                 name: str = "", code: str = "", data: Optional[List[str]] = None,
                 access: str = "", comment: str = "") -> Dict[str, Any]:
        m = self._model(model_id)
        return self._call(lambda: _add_flow(m, model_id, source, destination, name,
                                            code, data or [], access, comment))

    # ------------------------------------------------------------------
    # reading, dictionary, checks, layout
    # ------------------------------------------------------------------
    def get_structure(self, model_id: str) -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            return {"model": self._info(model_id, m),
                    "external_entities": [_node_dict(e, "external_entity") for e in _entities(m)],
                    "data_stores": [_node_dict(s, "data_store") for s in _stores(m)],
                    "processes": [dict(_node_dict(p, "process"), level=lvl,
                                       parent=_safe(par, "Code", "") if par is not None else None,
                                       composite=bool(_safe(p, "Composite", False)))
                                  for p, lvl, par in _walk_processes(m, 0, None)],
                    "flows": [f for f in _walk_flows(m, 0, None)]}
        return self._call(do)

    def data_dictionary(self, model_id: str, output_path: str = "") -> Dict[str, Any]:
        m = self._model(model_id)

        def do():
            usage: Dict[str, List[str]] = {}
            for f in _walk_flows(m, 0, None):
                for d in f["data"]:
                    usage.setdefault(d, []).append(f["code"] or f["name"])
            entries = [_data_dict(d, usage.get(_safe(d, "Name", ""), []))
                       for d in _iter_coll(_safe(m, "Data", None))]
            entries.sort(key=lambda e: e["name"].lower())
            markdown = _dictionary_markdown(_safe(m, "Name", ""), entries)
            written = None
            if output_path:
                out = Path(output_path).expanduser().resolve()
                if out.suffix.lower() != ".md":
                    raise InvalidParamsError("output_path must be a .md file")
                if not out.parent.is_dir():
                    raise InvalidParamsError(f"directory {out.parent} does not exist")
                out.write_text(markdown, encoding="utf-8")
                written = str(out)
            return {"entries": entries, "count": len(entries),
                    "markdown": markdown, "file": written}
        return self._call(do)

    def check(self, model_id: str) -> Dict[str, Any]:
        m = self._model(model_id)
        return self._call(lambda: _check_model(m))

    def layout(self, model_id: str, style: str = "lanes") -> Dict[str, Any]:
        """``lanes`` (default): one lane per flow so labels never pile up;
        ``auto``: PowerDesigner's AutoLayout."""
        m = self._model(model_id)
        if style not in ("lanes", "auto"):
            raise InvalidParamsError("style must be 'lanes' or 'auto'")

        # PD adds shortcut symbols of its own when flows cross levels; they must
        # be left alone - deleting one cascades to flows PD rewired through the
        # shortcut (live-verified: 4 flows of 4.0's diagram vanished)
        def one(owner, label):
            diagram = _diagram_of(owner)
            if style == "auto":
                return label if _auto_layout(diagram) else None
            children = {_safe(c, "ObjectID", None)
                        for c in _iter_coll(_safe(owner, "Processes", None))
                        if not _is_shortcut(c)}
            apply_layout(self._a._app, diagram, children, _flow_label, _is_shortcut, _safe)
            return label

        def do():
            owners = [(m, _safe(m, "Name", ""))] + [
                (p, _safe(p, "Code", "")) for p, _, _ in _walk_processes(m, 0, None)
                if _safe(p, "Composite", False)]
            done, failed = [], []
            for owner, label in owners:      # one bad diagram must not stop the rest
                try:
                    if one(owner, label):
                        done.append(label)
                except Exception as exc:
                    log.warning("layout of %s failed: %s", label, exc)
                    failed.append({"diagram": label, "error": str(exc)})
            return {"laid_out": done, "failed": failed, "style": style}
        return self._call(do)

    def export_images(self, model_id: str, folder: str) -> Dict[str, Any]:
        """Export every diagram of the model as a PNG into ``folder``."""
        m = self._model(model_id)
        out_dir = Path(folder).expanduser().resolve()
        if not out_dir.is_dir():
            raise InvalidParamsError(f"directory {out_dir} does not exist")

        def do():
            owners = [m] + [p for p, _, _ in _walk_processes(m, 0, None)
                            if _safe(p, "Composite", False)]
            files = []
            for i, owner in enumerate(owners):
                diagram = _diagram_of(owner)
                name = re.sub(r"[^\w.-]+", "_", _safe(diagram, "Name", "")).strip("_.") or "diagram"
                target = out_dir / f"{i:02d}_{name}.png"     # index keeps names unique
                diagram.ExportImage(str(target))
                files.append(str(target))
            return {"files": files}
        return self._call(do)

    def set_style(self, model_id: str, styles: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Colour symbols on every diagram (top, children, shortcuts).  Each
        style picks symbols by ``targets`` (codes/names) and/or ``kind``."""
        m = self._model(model_id)
        checked = [validate_style(s) for s in styles]

        def do():
            owners = [m] + [p for p, _, _ in _walk_processes(m, 0, None)
                            if _safe(p, "Composite", False)]
            counts = apply_styles([_diagram_of(o) for o in owners], checked)
            if not any(counts.values()):
                raise ObjectNotFoundError("Symbol", str([s["targets"] or s["kind"] for s in checked]),
                                          model_id)
            return {"styled_symbols": counts, "styles": len(checked)}
        return self._call(do)

    # ------------------------------------------------------------------
    # one-shot construction
    # ------------------------------------------------------------------
    def from_spec(self, spec: Dict[str, Any]) -> Dict[str, Any]:
        _validate_spec(spec)
        info = self.create_model(spec["name"], spec["path"], spec.get("code", ""),
                                 spec.get("comment", ""))
        mid = info["model_id"]
        item = "spec"
        try:
            if spec.get("hide_process_numbers"):
                # before any child diagram exists, so each one copies the setting
                self._call(lambda: _hide_process_numbers(_diagram_of(self._model(mid))))
            for d in spec.get("data", []):
                item = f"data '{d['name']}'"
                self.add_data_element(mid, d["name"], d.get("code", ""),
                                      d.get("definition", ""), d.get("comment", ""))
            for e in spec.get("external_entities", []):
                item = f"external entity '{e['name']}'"
                self.add_external_entity(mid, e["name"], e.get("code", ""), e.get("comment", ""),
                                         bool(e.get("temporal", False)))
            for s in spec.get("data_stores", []):
                item = f"data store '{s['name']}'"
                self.add_data_store(mid, s["name"], s.get("code", ""), s.get("comment", ""))
            for p in _ordered_processes(spec.get("processes", [])):
                item = f"process '{p['name']}'"
                self.add_process(mid, p["name"], p.get("code", ""), p.get("comment", ""),
                                 p.get("parent", ""))
            for i, f in enumerate(spec.get("flows", [])):
                item = f"flows[{i}] {f['source']} -> {f['destination']} '{f.get('name', '')}'"
                self.add_flow(mid, f["source"], f["destination"], f.get("name", ""),
                              f.get("code", ""), f.get("data"), f.get("access", ""),
                              f.get("comment", ""))
            for process, title in (spec.get("diagram_names") or {}).items():
                item = f"diagram name for '{process or 'top'}'"
                self.name_diagram(mid, title, process)
            item = "layout"
            layout = self.layout(mid)
            if spec.get("styles"):
                item = "styles"
                self.set_style(mid, spec["styles"])
            item = "save"
            self.save(mid)
            item = "check"
            check = self.check(mid)
        except PdMcpError as exc:
            self._abandon(mid, info["file"])
            raise OperationFailedError(f"{item}: {exc.message}", exc.to_dict())
        except Exception:
            self._abandon(mid, info["file"])
            raise
        return {"model": self._call(lambda: self._info(mid, self._model(mid))),
                "laid_out": layout["laid_out"], "layout_failed": layout["failed"],
                "check": check}

    def _abandon(self, mid: str, file: str) -> None:
        """Undo a failed spec: close the model and remove the file this call
        created, so the same path can be used again."""
        try:
            self.close(mid, save=False)
        except Exception as exc:  # keep the original error
            log.warning("could not close %s after a failed spec: %s", mid, exc)
        try:
            Path(file).unlink()
        except OSError as exc:
            log.warning("could not remove %s: %s", file, exc)


# ----------------------------------------------------------------------
# model helpers (COM thread)
# ----------------------------------------------------------------------
def _normalise_target(path: str, suffix: str = ".bpm", what: str = "a DFD model") -> Path:
    if not path:
        raise InvalidParamsError(f"path is required: {what} is file-bound from the start")
    target = Path(path).expanduser().resolve()
    if target.suffix.lower() != suffix:
        target = target.with_name(target.name + suffix)
    if target.exists():
        raise InvalidParamsError(f"{target} already exists; choose a new file name")
    if not target.parent.is_dir():
        raise InvalidParamsError(f"directory {target.parent} does not exist")
    return target


def _class_kind(m: Any) -> Optional[int]:
    try:
        return int(str(_safe(m, "ClassKind", "")).strip())
    except ValueError:
        return None


def _language(m: Any) -> str:
    return _safe(_safe(m, "ProcessLanguage", None), "Name", "") or ""


def _require_dfd(m: Any) -> None:
    if _class_kind(m) != PD_BPM_MODEL:
        raise InvalidParamsError("not a Business Process Model (.bpm)")
    if _language(m) != DFD_LANGUAGE:
        raise InvalidParamsError(
            f"model uses the '{_language(m)}' process language, not '{DFD_LANGUAGE}'")


_TEMPLATE_COLLECTIONS = ("Flows", "ResourceFlows", "Processes", "Resources",
                         "OrganizationUnits", "Data")


def _clear_model(m: Any) -> None:
    """Delete every object the template brought along (links first)."""
    for coll in _TEMPLATE_COLLECTIONS:
        for obj in reversed(list(_iter_coll(_safe(m, coll, None)))):
            try:
                obj.Delete()
            except Exception as exc:
                log.warning("could not delete %s from template: %s",
                            _safe(obj, "Name", "?"), exc)
    left = {c: _coll_count(_safe(m, c, None)) for c in _TEMPLATE_COLLECTIONS}
    if any(left.values()):
        raise OperationFailedError(f"template objects could not be removed: {left}")


def _close_model(m: Any) -> None:
    try:
        m.Close()
    except Exception as exc:
        raise OperationFailedError(f"could not close the model: {exc}")


def _close_quietly(m: Any) -> None:
    try:
        m.Close()
    except Exception as exc:
        log.warning("could not close %s: %s", _safe(m, "Name", "?"), exc)


def _discard(m: Any, target: Path) -> None:
    """Undo a failed create: close the model and remove the copied file."""
    if m is not None:
        _close_quietly(m)
    try:
        target.unlink()
    except OSError as exc:
        log.warning("could not remove %s: %s", target, exc)


def _to_code(name: str) -> str:
    return "_".join(name.strip().split())


def _entities(m: Any) -> List[Any]:
    return [o for o in _iter_coll(_safe(m, "OrganizationUnits", None))
            if _safe(o, "Stereotype", "") == ENTITY_STEREOTYPE]


def _stores(m: Any) -> List[Any]:
    return [o for o in _iter_coll(_safe(m, "Resources", None))
            if _safe(o, "Stereotype", "") == STORE_STEREOTYPE]


def _pd_code(ident: str) -> str:
    """How PowerDesigner stores a code: it replaces characters such as '.'
    with '_' (live-verified: process code '1.1' is saved as '1_1')."""
    return re.sub(r"[^0-9A-Za-z_]", "_", ident.strip())


def _matches(obj: Any, ident: str) -> bool:
    if not ident:
        return False
    code, name = _safe(obj, "Code", ""), _safe(obj, "Name", "")
    return ident in (code, name) or _pd_code(ident) == code


def _is_shortcut(obj: Any) -> bool:
    try:
        return bool(obj.IsShortcut())
    except Exception:
        return False


def _walk_processes(container: Any, level: int, parent: Any):
    for p in _iter_coll(_safe(container, "Processes", None)):
        # PD drops a shortcut of a sibling process into a composite's child
        # diagram when the two are linked (live-verified); it is not a child
        if _is_shortcut(p):
            continue
        yield p, level, parent
        if _safe(p, "Composite", False):
            yield from _walk_processes(p, level + 1, p)


def _find_process(m: Any, ident: str, model_id: str) -> Tuple[Any, Any]:
    """(process, container) - container is the model or the parent process."""
    for p, _, parent in _walk_processes(m, 0, None):
        if _matches(p, ident):
            return p, (parent if parent is not None else m)
    raise ObjectNotFoundError("Process", ident, model_id)


def _find_node(m: Any, ident: str, model_id: str) -> Tuple[str, Any, Any]:
    """(kind, object, container) for a process, external entity or data store."""
    for e in _entities(m):
        if _matches(e, ident):
            return "external_entity", e, None
    for s in _stores(m):
        if _matches(s, ident):
            return "data_store", s, None
    p, container = _find_process(m, ident, model_id)
    return "process", p, container


def _add_classified(m: Any, coll: str, stereotype: str, name: str,
                    code: str, comment: str, draw: bool = True) -> Any:
    obj = getattr(m, coll).CreateNew()
    _set_name_code(obj, name, code or _to_code(name))
    _try_set(obj, Stereotype=stereotype)
    if _safe(obj, "Stereotype", "") != stereotype:
        obj.Delete()
        raise OperationFailedError(
            f"PowerDesigner rejected the '{stereotype}' stereotype - is the model "
            f"using the '{DFD_LANGUAGE}' process language?")
    if comment:
        _try_set(obj, Comment=comment)
    if draw:
        _symbol(_diagram_of(m), obj)
    return obj


_NUMBER_ATTR = re.compile(
    r'\s*<StandardAttribute Name="Qualified Number ID"[^>]*/>(?:\[CRLF\])?')


def _hide_process_numbers(diagram: Any) -> bool:
    """Stop process symbols from printing PowerDesigner's own hierarchical
    number ('1.4.1').  It counts from the system (1) and clashes with numbers
    kept in the process names ('4.1 Validar ...'); the IDs stay in the model."""
    prefs = diagram.GetAttribute("DisplayPreferences")
    changed = _NUMBER_ATTR.sub("", prefs)
    changed = changed.replace("Process.QualifiedNumberID=Yes", "Process.QualifiedNumberID=No")
    if changed == prefs:
        return False
    diagram.SetAttribute("DisplayPreferences", changed)
    return True


def _make_composite(p: Any) -> None:
    if _safe(p, "Composite", False):
        return
    p.Composite = True
    # A child diagram starts from PD's generic BPM preferences: flows without a
    # centre label and automatic link routing on (live-verified).  Copy the
    # DFD template's top-diagram preferences before anything is drawn on it,
    # since a symbol keeps the label set it was created with.
    model = _safe(p, "Model", None)
    try:
        prefs = _diagram_of(model).GetAttribute("DisplayPreferences")
        _diagram_of(p).SetAttribute("DisplayPreferences", prefs)
    except Exception as exc:
        log.warning("could not copy display preferences to %s: %s",
                    _safe(p, "Code", "?"), exc)


def _diagram_of(container: Any) -> Any:
    diagrams = _safe(container, "BusinessProcessDiagrams", None)
    if diagrams is None or _coll_count(diagrams) == 0:
        raise OperationFailedError(
            f"'{_safe(container, 'Name', '?')}' has no diagram (decompose it first)")
    return diagrams.Item(0)


def _symbol(diagram: Any, obj: Any) -> Any:
    """Existing symbol of ``obj`` in ``diagram``, else a newly attached one.

    A symbol may show a *shortcut* of ``obj`` - PD adds one to a composite's
    child diagram for each sibling it is linked to - so shortcuts are matched
    through their target to avoid drawing the same process twice."""
    oid = _safe(obj, "ObjectID", None)
    for s in _iter_coll(_safe(diagram, "Symbols", None)):
        target = _safe(s, "Object", None)
        if target is None or not oid:
            continue
        if _is_shortcut(target):
            target = _safe(target, "TargetObject", None) or target
        if _safe(target, "ObjectID", None) == oid:
            return s
    return diagram.AttachObject(obj)


def _attach_link(diagram: Any, link: Any, src_obj: Any, dst_obj: Any) -> bool:
    src, dst = _symbol(diagram, src_obj), _symbol(diagram, dst_obj)
    try:
        return diagram.AttachLinkObject(link, src, dst) is not None
    except Exception as exc:
        log.warning("AttachLinkObject failed for %s: %s", _safe(link, "Name", "?"), exc)
        return False


def _flow_label(flow: Any) -> str:
    """The text PD prints on a flow symbol: its data, else its name."""
    names = [_safe(d, "Name", "") for d in _iter_coll(_safe(flow, "Data", None))]
    names = [n for n in names if n]
    return max(names, key=len) if names else _safe(flow, "Name", "")


def _auto_layout(diagram: Any) -> bool:
    try:
        import pythoncom
        ole = diagram._oleobj_
        ole.Invoke(ole.GetIDsOfNames(0, "AutoLayout"), 0, pythoncom.DISPATCH_METHOD, False)
        return True
    except Exception as exc:
        log.warning("AutoLayout failed on %s: %s", _safe(diagram, "Name", "?"), exc)
        return False


# ----------------------------------------------------------------------
# flows and data
# ----------------------------------------------------------------------
def _same(a: Any, b: Any) -> bool:
    return a is b or (_safe(a, "ObjectID", 1) == _safe(b, "ObjectID", 2))


def _flow_container(m: Any, model_id: str, kinds: Tuple[str, str],
                    containers: Tuple[Any, Any], objects: Tuple[Any, Any]) -> Any:
    """Where a flow lives: the diagram level of its process end(s).

    Two processes normally share a parent.  The one exception DFDs allow is a
    child process exchanging data with a *sibling of its parent* (A4: 4.3 ->
    7.0, 3.0 -> 6.1): the flow is drawn on the child diagram, where PD shows
    the sibling as a shortcut."""
    proc_containers = [c for k, c in zip(kinds, containers) if k == "process"]
    if not proc_containers:
        raise InvalidParamsError(
            "a data flow needs at least one process end: entity/store-to-entity/"
            "store flows are not allowed in a DFD")
    if len(proc_containers) == 1 or _same(*proc_containers):
        return proc_containers[0]
    a, b = proc_containers
    pa, pb = (o for k, o in zip(kinds, objects) if k == "process")
    for inner, outer, outer_proc in ((a, b, pb), (b, a, pa)):
        if inner is m or _same(outer_proc, inner):
            continue   # a process cannot exchange data with its own child
        _, inner_parent = _find_process(m, _safe(inner, "Code", ""), model_id)
        if _same(inner_parent, outer):
            return inner
    raise InvalidParamsError(
        "the two processes must share a parent, or one must be a sibling of the "
        "other's parent process")


def _add_flow(m: Any, model_id: str, source: str, destination: str, name: str,
              code: str, data: List[str], access: str, comment: str) -> Dict[str, Any]:
    if not isinstance(data, list) or not all(isinstance(d, str) and d.strip() for d in data):
        raise InvalidParamsError("data must be a list of data-element names")
    sk, so, sc = _find_node(m, source, model_id)
    dk, do, dc = _find_node(m, destination, model_id)
    container = _flow_container(m, model_id, (sk, dk), (sc, dc), (so, do))
    label = name or (data[0] if data else "")
    if not label:
        raise InvalidParamsError("a data flow needs a name or at least one data element")
    if "data_store" in (sk, dk):
        flow = _store_flow(container, sk, so, do, _store_access(sk, access))
        proc, store = (do, so) if sk == "data_store" else (so, do)
        drawn = _attach_link(_diagram_of(container), flow, proc, store)
    else:
        flow = container.Flows.CreateNew()
        flow.Source, flow.Destination = so, do
        drawn = _attach_link(_diagram_of(container), flow, so, do)
    _set_name_code(flow, label, code or _to_code(label))
    if comment:
        _try_set(flow, Comment=comment)
    for item in data:
        flow.Data.Add(_upsert_data(m, item, "", "", ""))
    out = _flow_dict(flow, 0, container if container is not m else None)
    out["drawn"] = drawn
    return out


def _store_access(src_kind: str, access: str) -> str:
    """Validate the access mode before anything is created."""
    store_is_source = src_kind == "data_store"
    mode = (access or ("read" if store_is_source else "update")).lower()
    if mode not in ACCESS_FLAGS:
        raise InvalidParamsError(f"access must be one of {sorted(ACCESS_FLAGS)}")
    if store_is_source and mode != "read":
        raise InvalidParamsError("a flow out of a data store is a read access")
    if not store_is_source and mode == "read":
        raise InvalidParamsError("a read access flows out of the data store: "
                                 "swap source and destination")
    return mode


def _store_flow(container: Any, src_kind: str, src: Any, dst: Any, mode: str) -> Any:
    flow = container.ResourceFlows.CreateNew()
    store_is_source = src_kind == "data_store"
    try:
        flow.Process = dst if store_is_source else src
        flow.Resource = src if store_is_source else dst
        setattr(flow, ACCESS_FLAGS[mode], True)
    except Exception:
        flow.Delete()
        raise
    return flow


def _upsert_data(m: Any, name: str, code: str, definition: str, comment: str) -> Any:
    for d in _iter_coll(_safe(m, "Data", None)):
        if _matches(d, name) or (code and _matches(d, code)):
            break
    else:
        d = m.Data.CreateNew(PD_BPM_DATA)
        _set_name_code(d, name, code or _to_code(name))
    if definition:
        _try_set(d, Description=definition)
    if comment:
        _try_set(d, Comment=comment)
    return d


def _walk_flows(container: Any, level: int, owner: Any):
    for f in _iter_coll(_safe(container, "Flows", None)):
        yield _flow_dict(f, level, owner)
    for f in _iter_coll(_safe(container, "ResourceFlows", None)):
        yield _flow_dict(f, level, owner)
    for p in _iter_coll(_safe(container, "Processes", None)):
        if _safe(p, "Composite", False):
            yield from _walk_flows(p, level + 1, p)


def _flow_dict(f: Any, level: int, owner: Any) -> Dict[str, Any]:
    is_store_flow = _safe(f, "Resource", None) is not None
    if is_store_flow:
        proc, store = _safe(f, "Process", None), _safe(f, "Resource", None)
        reads = bool(_safe(f, "ReadAccess", False))
        src, dst = (store, proc) if reads else (proc, store)
        access = [k for k, attr in ACCESS_FLAGS.items() if _safe(f, attr, False)]
    else:
        src, dst = _safe(f, "Source", None), _safe(f, "Destination", None)
        access = []
    return {"name": _safe(f, "Name", ""), "code": _safe(f, "Code", ""),
            "source": _safe(src, "Code", ""), "source_kind": _node_kind(src),
            "destination": _safe(dst, "Code", ""), "destination_kind": _node_kind(dst),
            "data": [_safe(d, "Name", "") for d in _iter_coll(_safe(f, "Data", None))],
            "access": access, "level": level,
            "diagram_of": _safe(owner, "Code", "") if owner is not None else None}


def _node_kind(obj: Any) -> str:
    if obj is None:
        return ""
    stereo = _safe(obj, "Stereotype", "")
    if stereo == ENTITY_STEREOTYPE:
        return "external_entity"
    if stereo == STORE_STEREOTYPE:
        return "data_store"
    return "process"


def _node_dict(obj: Any, kind: str) -> Dict[str, Any]:
    return {"kind": kind, "name": _safe(obj, "Name", ""), "code": _safe(obj, "Code", ""),
            "comment": _safe(obj, "Comment", "")}


def _data_dict(d: Any, used_in: List[str]) -> Dict[str, Any]:
    return {"name": _safe(d, "Name", ""), "code": _safe(d, "Code", ""),
            "definition": _safe(d, "Description", ""), "comment": _safe(d, "Comment", ""),
            "used_in": sorted(set(used_in))}


def _dictionary_markdown(model_name: str, entries: List[Dict[str, Any]]) -> str:
    def cell(text: str) -> str:
        return str(text or "").replace("|", "\\|").replace("\n", " ").strip()
    lines = [f"# Diccionario de datos - {model_name}", "",
             "| Nombre | Código | Definición | Comentario | Usado en flujos |",
             "| --- | --- | --- | --- | --- |"]
    for e in entries:
        lines.append(f"| {cell(e['name'])} | {cell(e['code'])} | {cell(e['definition'])} "
                     f"| {cell(e['comment'])} | {cell(', '.join(e['used_in']))} |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------
# checks
# ----------------------------------------------------------------------
def _check_model(m: Any) -> Dict[str, Any]:
    errors: List[Dict[str, str]] = []
    warnings: List[Dict[str, str]] = []
    flows = list(_walk_flows(m, 0, None))
    processes = list(_walk_processes(m, 0, None))
    if not processes:
        errors.append(_issue("DFD_NO_PROCESS", _safe(m, "Code", ""), "Model has no process"))
    temporal = {_safe(e, "Code", "") for e in _entities(m)
                if str(_safe(e, "Comment", "")).startswith(TEMPORAL_MARK)}
    _check_process_io(processes, flows, errors, warnings)
    _check_isolated(m, flows, warnings)
    _check_flow_data(m, flows, warnings)
    _check_context(m, processes, flows, warnings)
    _check_balancing(processes, flows, temporal, errors)
    return {"passed": not errors, "errors": errors, "warnings": warnings,
            "summary": {"errors": len(errors), "warnings": len(warnings),
                        "processes": len(processes), "flows": len(flows)}}


def _issue(code: str, obj: str, message: str) -> Dict[str, str]:
    return {"code": code, "object": obj, "message": message}


def _check_process_io(processes, flows, errors, warnings) -> None:
    for p, _, _ in processes:
        if _safe(p, "Composite", False):
            continue  # a composite's own flows are checked by balancing
        code = _safe(p, "Code", "")
        ins = [f for f in flows if f["destination"] == code]
        outs = [f for f in flows if f["source"] == code]
        if not ins and not outs:
            warnings.append(_issue("PROCESS_ISOLATED", code, "Process has no data flows"))
        elif not outs:
            errors.append(_issue("PROCESS_BLACK_HOLE", code,
                                 "Process has inputs but no outputs (black hole)"))
        elif not ins:
            errors.append(_issue("PROCESS_MIRACLE", code,
                                 "Process has outputs but no inputs (miracle)"))


def _check_isolated(m, flows, warnings) -> None:
    used = {f["source"] for f in flows} | {f["destination"] for f in flows}
    for e in _entities(m):
        if _safe(e, "Code", "") not in used:
            warnings.append(_issue("ENTITY_ISOLATED", _safe(e, "Code", ""),
                                   "External entity has no data flows"))
    for s in _stores(m):
        code = _safe(s, "Code", "")
        reads = [f for f in flows if f["source"] == code]
        writes = [f for f in flows if f["destination"] == code]
        if not reads and not writes:
            warnings.append(_issue("STORE_ISOLATED", code, "Data store has no data flows"))
        elif not reads:
            warnings.append(_issue("STORE_WRITE_ONLY", code, "Data store is written but never read"))
        elif not writes:
            warnings.append(_issue("STORE_READ_ONLY", code, "Data store is read but never written"))


def _check_flow_data(m, flows, warnings) -> None:
    referenced = set()
    for f in flows:
        if not f["data"]:
            warnings.append(_issue("FLOW_NO_DATA", f["code"] or f["name"],
                                   "Flow is not described in the data dictionary"))
        referenced.update(f["data"])
    elements = list(_iter_coll(_safe(m, "Data", None)))
    # an elementary item is used when another element's definition names it
    # (DeMarco composition: cita = @id_cita + inicio + ...)
    for d in elements:
        own = _safe(d, "Name", "")
        for token in re.findall(r"[^\W\d][\w]*", str(_safe(d, "Description", ""))):
            if token != own:
                referenced.add(token)
    for d in elements:
        if _safe(d, "Name", "") not in referenced:
            warnings.append(_issue("DATA_UNUSED", _safe(d, "Code", ""),
                                   "Data element is neither carried by a flow nor part "
                                   "of another element's definition"))


def _check_context(m, processes, flows, warnings) -> None:
    top = [p for p, lvl, _ in processes if lvl == 0]
    if len(top) == 1 and any(f["level"] == 0 and "data_store" in
                             (f["source_kind"], f["destination_kind"]) for f in flows):
        warnings.append(_issue("CONTEXT_HAS_STORE", _safe(top[0], "Code", ""),
                               "A context diagram (single process) should not show data stores"))


def _check_balancing(processes, flows, temporal: set, errors) -> None:
    """Every flow between a composite process and a partner must reappear
    between one of its child processes and the same partner.

    * entities and sibling processes: same direction and same data;
    * data stores: same direction (read / write) - Yourdon balances a store
      by its access, and level-N flows name the slice of the store they use;
    * stores that only appear inside the child diagram are internal, and
      temporal events (clock) are not part of the parent interface."""
    for p, lvl, _ in processes:
        if not _safe(p, "Composite", False):
            continue
        code = _safe(p, "Code", "")
        children = {_safe(c, "Code", "") for c, _, _ in _walk_processes(p, 0, None)}
        outer, parent_partners = set(), set()
        for f in flows:
            if f["level"] != lvl or code not in (f["source"], f["destination"]):
                continue
            key = _boundary_key(f, f["source"] == code)
            if key:
                outer.add(key)
                parent_partners.add(key.split(":")[1])
        inner = set()
        for f in flows:
            if f["diagram_of"] != code:
                continue
            src_in, dst_in = f["source"] in children, f["destination"] in children
            if src_in == dst_in:
                continue  # flow between two child processes
            key = _boundary_key(f, src_in)
            if not key or key.split(":")[1] in temporal:
                continue
            if key.split(":")[2] == "data_store" and key.split(":")[1] not in parent_partners:
                continue  # internal store of the child diagram
            inner.add(key)
        outer = {k for k in outer if k.split(":")[1] not in temporal}
        for key in sorted(outer - inner):
            errors.append(_issue("DFD_UNBALANCED", code,
                                 f"Parent flow {_describe(key)} is missing in the child diagram"))
        for key in sorted(inner - outer):
            errors.append(_issue("DFD_UNBALANCED", code,
                                 f"Child flow {_describe(key)} does not exist at the parent level"))


def _boundary_key(f: Dict[str, Any], source_inside: bool) -> str:
    """'direction:partner:partner_kind[:data]' for a flow crossing a boundary."""
    if source_inside:
        partner, kind, direction = f["destination"], f["destination_kind"], "out"
    else:
        partner, kind, direction = f["source"], f["source_kind"], "in"
    if not partner:
        return ""
    if kind == "data_store":
        return f"{direction}:{partner}:{kind}"
    data = ",".join(sorted(f["data"])) or f["name"]
    return f"{direction}:{partner}:{kind}:{data}"


def _describe(key: str) -> str:
    parts = key.split(":")
    arrow = "from" if parts[0] == "in" else "to"
    access = (" (read)" if parts[0] == "in" else " (write)") if parts[2] == "data_store" else ""
    data = f" carrying {parts[3]}" if len(parts) > 3 else ""
    return f"{arrow} {parts[1]}{access}{data}"


# ----------------------------------------------------------------------
# spec helpers
# ----------------------------------------------------------------------
def _validate_spec(spec: Dict[str, Any]) -> None:
    if not isinstance(spec, dict):
        raise InvalidParamsError("spec must be an object")
    for key in ("name", "path"):
        if not spec.get(key):
            raise InvalidParamsError(f"spec.{key} is required")
    for section in ("external_entities", "data_stores", "processes", "data"):
        for i, item in enumerate(spec.get(section, [])):
            if not isinstance(item, dict) or not item.get("name"):
                raise InvalidParamsError(f"spec.{section}[{i}] needs a name")
    for i, f in enumerate(spec.get("flows", [])):
        if not isinstance(f, dict) or not f.get("source") or not f.get("destination"):
            raise InvalidParamsError(f"spec.flows[{i}] needs source and destination")
        if "data" in f and not (isinstance(f["data"], list)
                                and all(isinstance(d, str) for d in f["data"])):
            raise InvalidParamsError(f"spec.flows[{i}].data must be a list of names")
    names = spec.get("diagram_names") or {}
    if not isinstance(names, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                              for k, v in names.items()):
        raise InvalidParamsError("spec.diagram_names must map process codes to titles")
    for style in spec.get("styles") or []:     # fail before anything is built
        validate_style(style)


def _ordered_processes(processes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Parents before children, whatever order the spec lists them in."""
    done, ordered, pending = set(), [], list(processes)
    while pending:
        progressed = False
        for p in list(pending):
            parent = p.get("parent", "")
            if not parent or parent in done or _pd_code(parent) in done:
                ordered.append(p)
                code = p.get("code") or _to_code(p["name"])
                done.update({code, _pd_code(code), p["name"]})
                pending.remove(p)
                progressed = True
        if not progressed:
            names = [p["name"] for p in pending]
            raise InvalidParamsError(f"unknown or circular parent for processes {names}")
    return ordered
