"""UML class-diagram tools on Object-Oriented Models (.oom)."""

from __future__ import annotations

from typing import List, Optional

from ..errors import InvalidParamsError, tool_result
from ..server_context import Backend
from .tools_dfd import _load_spec


def register(mcp, backend: Backend) -> None:
    state = {"service": None}

    def svc():
        adapter = backend.connected_adapter()
        current = state["service"]
        if current is None or current._a is not adapter:
            from ..powerdesigner.oom_com import OomService
            state["service"] = OomService(adapter)
        return state["service"]

    @mcp.tool(name="class_diagram_from_spec", description=(
        "Build a UML class diagram (PowerDesigner OOM) in one call, lay it out "
        "compactly, check it for overlaps and save it. spec = {name, path (.oom), "
        "code?, replace? (true rebuilds an existing file; open copies of it in "
        "PowerDesigner are closed and their unsaved edits lost), "
        "enum_package? (package of enums that name none), "
        "enums: [{name, values: [..], package?, code?, comment?}], "
        "classes: [{name, code?, package?, stereotype? ('service', 'interface', ...), "
        "interface?, abstract?, comment?, attributes: ['name:Type'], "
        "operations: ['name(p:Type, ...):Return'] (generic types such as Map<K,V> are "
        "fine), identifiers?: [{name, attributes: [..]}] "
        "(UML {unique} keys), constraints?: [{name, ocl, comment?}] (OCL constraints, "
        "drawn inside the class as {name})}], "
        "associations: [{a, b, name?, a_multiplicity?, b_multiplicity?, a_role?, b_role?}], "
        "dependencies: [{from, to, name?, stereotype?} or [from, to]], "
        "diagrams?: [{name, package? | classes: [names]}] (default: one per package), "
        "layout?: {style: 'compact'|'auto', spacing?: 1.0 (0.1-10), columns?, check?: true}, "
        "images_folder? (exports PNG+SVG there)}. Short keys pkg/attrs/ops/am/bm/ar/br "
        "are accepted. Large specs: pass spec_path (UTF-8 .json) instead of spec; "
        "name/path given here override the spec's. The whole spec is validated before "
        "the target file is touched. success is false, with errors per diagram, when a "
        "diagram could not be laid out (the model is still saved)."))
    @tool_result
    def class_diagram_from_spec(spec: Optional[dict] = None, spec_path: str = "",
                                name: str = "", path: str = "",
                                replace: Optional[bool] = None) -> dict:
        if spec is not None and spec_path:
            raise InvalidParamsError("pass either spec or spec_path, not both")
        if spec_path:
            spec = _load_spec(spec_path)
        if spec is None:
            raise InvalidParamsError("pass spec or spec_path")
        spec = dict(spec)
        if name:
            spec["name"] = name
        if path:
            spec["path"] = path
        if replace is not None:
            spec["replace"] = replace
        result = svc().from_spec(spec)
        return {"success": result["ok"], **result}

    @mcp.tool(name="open_oom_model", description="Open an existing Object-Oriented Model (.oom).")
    @tool_result
    def open_oom_model(path: str) -> dict:
        return {"success": True, "model": svc().open_model(path)}

    @mcp.tool(name="list_oom_models", description=(
        "List open Object-Oriented Models with their class diagrams and counts."))
    @tool_result
    def list_oom_models() -> dict:
        models = svc().list_models()
        return {"success": True, "models": models, "count": len(models)}

    @mcp.tool(name="layout_class_diagram", description=(
        "Re-arrange class diagrams. style 'compact' (default): related classes on a "
        "tight grid, every line orthogonal in the corridors between classes with its "
        "own track (lines never run on top of each other nor through a class), every "
        "link end on its own port so multiplicities and role names never pile up; "
        "classes grow taller when they need more ports. With check=true (default) the "
        "model is SAVED and reopened (PowerDesigner places link labels for good on load), "
        "exported to SVG and checked, and spacing is widened (x1.3, x1.7) while anything "
        "still overlaps. check=false only moves symbols (save with save_oom_model). "
        "style 'auto': PowerDesigner's hierarchical layout. diagram='' lays out every "
        "class diagram. success is false, with errors per diagram, when one failed."))
    @tool_result
    def layout_class_diagram(model_id: str, diagram: str = "", style: str = "compact",
                             spacing: float = 1.0, columns: Optional[int] = None,
                             check: bool = True) -> dict:
        result = svc().layout(model_id, diagram, style, spacing, columns, check)
        return {"success": result["ok"], **result}

    @mcp.tool(name="check_class_diagram_layout", description=(
        "Check class diagrams as PowerDesigner draws them (via an SVG export) for "
        "overlapping labels, labels on classes or crossed by other lines, lines "
        "running on top of each other, lines through classes and overlapping classes."))
    @tool_result
    def check_class_diagram_layout(model_id: str, diagram: str = "") -> dict:
        return {"success": True, **svc().check_layout(model_id, diagram)}

    @mcp.tool(name="export_class_diagram_images", description=(
        "Export every class diagram of an OOM into an existing folder, one file per "
        "diagram and format (default png and svg)."))
    @tool_result
    def export_class_diagram_images(model_id: str, folder: str,
                                    formats: Optional[List[str]] = None) -> dict:
        return {"success": True, **svc().export_images(model_id, folder, formats)}

    @mcp.tool(name="save_oom_model", description=(
        "Save an open Object-Oriented Model to its file (a model that was never saved "
        "is refused instead of opening a Save As dialog)."))
    @tool_result
    def save_oom_model(model_id: str) -> dict:
        return {"success": True, **svc().save(model_id)}

    @mcp.tool(name="close_oom_model", description="Close an Object-Oriented Model (save=true saves first).")
    @tool_result
    def close_oom_model(model_id: str, save: bool = False) -> dict:
        return {"success": True, **svc().close(model_id, save)}
