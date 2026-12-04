"""C4 tools (context, containers, components) on PowerDesigner's architecture model."""

from __future__ import annotations

from typing import Optional

from ..errors import InvalidParamsError, tool_result
from ..server_context import Backend
from .tools_dfd import _load_spec


def register(mcp, backend: Backend) -> None:
    state = {"service": None}

    def svc():
        adapter = backend.connected_adapter()
        current = state["service"]
        if current is None or current._a is not adapter:
            from ..powerdesigner.eam_com import EamService
            state["service"] = EamService(adapter)
        return state["service"]

    @mcp.tool(name="create_c4_model", description=(
        "Create an empty Enterprise Architecture Model (.eam) for C4 diagrams, saved at "
        "once to 'path' (must not exist). Returns its model_id (c4_N). Prefer c4_from_spec."))
    @tool_result
    def create_c4_model(name: str, path: str, code: str = "", comment: str = "") -> dict:
        return {"success": True, "model": svc().create_model(name, path, code, comment)}

    @mcp.tool(name="open_c4_model", description="Open an existing C4 / architecture .eam file.")
    @tool_result
    def open_c4_model(path: str) -> dict:
        return {"success": True, "model": svc().open_model(path)}

    @mcp.tool(name="list_c4_models", description="List open architecture (.eam) models.")
    @tool_result
    def list_c4_models() -> dict:
        models = svc().list_models()
        return {"success": True, "models": models, "count": len(models)}

    @mcp.tool(name="get_c4", description=(
        "Elements, relations and views of a C4 model, as read back from PowerDesigner."))
    @tool_result
    def get_c4(model_id: str) -> dict:
        return {"success": True, **svc().get_structure(model_id)}

    @mcp.tool(name="c4_from_spec", description=(
        "Build a whole C4 model from one spec, save it and check it. spec = {name, path (.eam, "
        "new), code?, comment?, elements: [{code, kind, name, type_label?, description?, "
        "technology?, parent?}], relations: [{code, from, to, label, protocol?, purpose?}] (label "
        "is the short text drawn on the line; purpose is the full description kept in the "
        "model and shown in the matrix), views: [{name, "
        "code, elements: {<element code>: [x, y, width, height]}, boundary?: {name, code, "
        "members: [codes], rect: [x, y, w, h]}, relations?: [codes], label_offsets?: {<relation "
        "code>: [dx, dy]}}]}. kind = person (Role) | "
        "system | external_system (System) | container (Application) | database (Database) | "
        "component (Component); a container/database with parent=<system code> lives inside that "
        "system. A boundary is an Architecture Area (dashed) that contains its members. Each "
        "relation is created once; a person acting on software becomes a Role Association, "
        "anything else an Application Link, labelled 'label [protocol]'. A view draws the "
        "relations listed in 'relations', or every relation whose ends are both in it. "
        "Coordinates are PowerDesigner units (1/100 mm), y pointing up from the top-left corner. "
        "On error the file is removed. Large specs: pass spec_path (.json) instead of spec."))
    @tool_result
    def c4_from_spec(spec: Optional[dict] = None, spec_path: str = "") -> dict:
        if spec is not None and spec_path:
            raise InvalidParamsError("pass either spec or spec_path, not both")
        if spec_path:
            spec = _load_spec(spec_path)
        if spec is None:
            raise InvalidParamsError("pass spec or spec_path")
        return {"success": True, **svc().from_spec(spec)}

    @mcp.tool(name="check_c4", description=(
        "Check a C4 model: type labels and descriptions, relation labels and protocols, relations "
        "and elements missing from views, isolated elements, external systems inside a boundary, "
        "containers outside a system, and (when present) the nine DFD-process components."))
    @tool_result
    def check_c4(model_id: str) -> dict:
        return {"success": True, **svc().check(model_id)}

    @mcp.tool(name="c4_relationship_matrix", description=(
        "The relationship matrix of a C4 model (origin, destination, label, protocol, PowerDesigner "
        "type, views where drawn). Pass output_path (.md or .csv) to also write it to a file."))
    @tool_result
    def c4_relationship_matrix(model_id: str, output_path: str = "") -> dict:
        return {"success": True, **svc().relationship_matrix(model_id, output_path)}

    @mcp.tool(name="export_c4_images", description=(
        "Export every view of a C4 model as a PNG into an existing folder."))
    @tool_result
    def export_c4_images(model_id: str, folder: str) -> dict:
        return {"success": True, **svc().export_images(model_id, folder)}

    @mcp.tool(name="save_c4_model", description="Save a C4 model to its file.")
    @tool_result
    def save_c4_model(model_id: str) -> dict:
        return {"success": True, **svc().save(model_id)}

    @mcp.tool(name="close_c4_model", description="Close a C4 model (save=true saves first).")
    @tool_result
    def close_c4_model(model_id: str, save: bool = False) -> dict:
        return {"success": True, **svc().close(model_id, save)}
