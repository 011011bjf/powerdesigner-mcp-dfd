"""Data Flow Diagram tools (context diagram, level-N decomposition, data dictionary)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from ..errors import InvalidParamsError, tool_result
from ..server_context import Backend


def register(mcp, backend: Backend) -> None:
    state = {"service": None}

    def svc():
        adapter = backend.connected_adapter()
        current = state["service"]
        if current is None or current._a is not adapter:
            from ..powerdesigner.dfd_com import DfdService
            state["service"] = DfdService(adapter)
        return state["service"]

    @mcp.tool(name="create_dfd_model", description=(
        "Create a new, empty Data Flow Diagram model (PowerDesigner BPM with the "
        "'Data Flow Diagram' language), saved at once to 'path' (.bpm, must not exist). "
        "Returns its model_id (dfdN) for the other DFD tools."))
    @tool_result
    def create_dfd_model(name: str, path: str, code: str = "", comment: str = "") -> dict:
        return {"success": True, "model": svc().create_model(name, path, code, comment)}

    @mcp.tool(name="open_dfd_model", description="Open an existing DFD .bpm file.")
    @tool_result
    def open_dfd_model(path: str) -> dict:
        return {"success": True, "model": svc().open_model(path)}

    @mcp.tool(name="list_dfd_models", description=(
        "List open DFD models with counts of entities, stores, processes, flows "
        "and data elements."))
    @tool_result
    def list_dfd_models() -> dict:
        models = svc().list_models()
        return {"success": True, "models": models, "count": len(models)}

    @mcp.tool(name="get_dfd", description=(
        "Full structure of a DFD: external entities, data stores, the process tree "
        "(level, parent, composite) and every flow with source, destination, data "
        "and the diagram it is drawn on (diagram_of=null means the top diagram)."))
    @tool_result
    def get_dfd(model_id: str) -> dict:
        return {"success": True, **svc().get_structure(model_id)}

    @mcp.tool(name="add_dfd_external_entity", description=(
        "Add an external entity (actor or external system) - a rectangle in Yourdon "
        "notation. temporal=true models a temporal event such as the system clock: "
        "it is drawn only where a flow uses it and is ignored by balancing."))
    @tool_result
    def add_dfd_external_entity(model_id: str, name: str, code: str = "",
                                comment: str = "", temporal: bool = False) -> dict:
        return {"success": True,
                "entity": svc().add_external_entity(model_id, name, code, comment, temporal)}

    @mcp.tool(name="add_dfd_data_store", description=(
        "Add a data store (file/table). Do not use stores in a context diagram; "
        "they belong to level 1 and below."))
    @tool_result
    def add_dfd_data_store(model_id: str, name: str, code: str = "", comment: str = "") -> dict:
        return {"success": True, "store": svc().add_data_store(model_id, name, code, comment)}

    @mcp.tool(name="add_dfd_process", description=(
        "Add a process. Without 'parent' it goes on the top diagram (the context "
        "diagram's single process '0', or the level-1 processes). With parent=<process "
        "code> it is a child process of that one (the parent becomes composite and "
        "gets its own diagram). Use the code as the process number: '0', '1', '1.1'."))
    @tool_result
    def add_dfd_process(model_id: str, name: str, code: str = "", comment: str = "",
                        parent: str = "") -> dict:
        return {"success": True,
                "process": svc().add_process(model_id, name, code, comment, parent)}

    @mcp.tool(name="name_dfd_diagram", description=(
        "Rename a DFD diagram: the top diagram when process is empty, otherwise the "
        "child diagram of that composite process (e.g. 'Nivel 2 - 4.0 Gestionar citas')."))
    @tool_result
    def name_dfd_diagram(model_id: str, name: str, process: str = "") -> dict:
        return {"success": True, **svc().name_diagram(model_id, name, process)}

    @mcp.tool(name="decompose_dfd_process", description=(
        "Make a process composite so it gets a child diagram (exploding a critical "
        "process into the next DFD level)."))
    @tool_result
    def decompose_dfd_process(model_id: str, process: str) -> dict:
        return {"success": True, **svc().decompose_process(model_id, process)}

    @mcp.tool(name="add_dfd_flow", description=(
        "Add a data flow and draw it. source/destination are codes or names of "
        "processes, external entities or data stores; at least one end must be a "
        "process. Two processes must share a parent, or one must be a sibling of the "
        "other's parent (e.g. child 4.3 -> 7.0: drawn on 4.0's child diagram). A flow touching a "
        "data store becomes a store access: out of the store = 'read', into it = "
        "'update' (or pass access='create'|'delete'). Name it with a noun (the data); "
        "'data' lists data-dictionary elements it carries (created when missing). "
        "The flow is drawn on the diagram of its process end."))
    @tool_result
    def add_dfd_flow(model_id: str, source: str, destination: str, name: str = "",
                     code: str = "", data: Optional[list] = None, access: str = "",
                     comment: str = "") -> dict:
        return {"success": True,
                "flow": svc().add_flow(model_id, source, destination, name, code,
                                       data, access, comment)}

    @mcp.tool(name="add_dfd_data_element", description=(
        "Add or update a data-dictionary element. 'definition' holds the composition "
        "in DeMarco notation, e.g. 'credenciales = usuario + contraseña', "
        "'paciente = identificacion + nombres + (correo)'."))
    @tool_result
    def add_dfd_data_element(model_id: str, name: str, code: str = "",
                             definition: str = "", comment: str = "") -> dict:
        return {"success": True,
                "data": svc().add_data_element(model_id, name, code, definition, comment)}

    @mcp.tool(name="dfd_data_dictionary", description=(
        "Build the data dictionary of a DFD: every data element with its definition "
        "and the flows that carry it, as JSON plus a Markdown table. Pass output_path "
        "(.md) to also write it to a file."))
    @tool_result
    def dfd_data_dictionary(model_id: str, output_path: str = "") -> dict:
        return {"success": True, **svc().data_dictionary(model_id, output_path)}

    @mcp.tool(name="check_dfd", description=(
        "Check DFD rules: black holes / miracles / isolated processes, isolated or "
        "write-only/read-only stores, isolated entities, flows not in the data "
        "dictionary, unused data, stores on a context diagram, and parent/child "
        "balancing of every decomposed process."))
    @tool_result
    def check_dfd(model_id: str) -> dict:
        return {"success": True, **svc().check(model_id)}

    @mcp.tool(name="layout_dfd", description=(
        "Lay out the top diagram and every child diagram of a DFD. style='lanes' "
        "(default): one row per process, every flow on its own straight lane so no "
        "two labels overlap; partners talking to several processes are drawn once per "
        "row (graphical synonyms, ': n' suffix). style='auto': PowerDesigner's "
        "AutoLayout. Save and reopen the model to see the final label positions."))
    @tool_result
    def layout_dfd(model_id: str, style: str = "lanes") -> dict:
        return {"success": True, **svc().layout(model_id, style)}

    @mcp.tool(name="style_dfd", description=(
        "Change the colours/line of DFD symbols on every diagram of the model (top, "
        "child diagrams and shortcuts). Pick symbols by 'targets' (process/entity/"
        "store/flow codes or names) and/or 'kind' (process | external_entity | "
        "data_store | flow); with only a kind, all of that kind. Colours are #RRGGBB "
        "(or red, green, blue, yellow, orange, purple, gray, black, white, pink, cyan). "
        "fill = solid fill (nodes only); gradient_end = second colour, makes a "
        "gradient from fill; line = outline/flow colour; line_width 0-20; dash = "
        "PowerDesigner dash style number (1 = solid). Call save_dfd_model afterwards. "
        "Several styles can be passed in one call via 'styles' (list of the same "
        "fields plus targets/kind), applied in order."))
    @tool_result
    def style_dfd(model_id: str, targets: Optional[list] = None, kind: str = "",
                  fill: str = "", line: str = "", gradient_end: str = "",
                  line_width: Optional[int] = None, dash: Optional[int] = None,
                  styles: Optional[list] = None) -> dict:
        batch = list(styles or [])
        single = {"targets": targets, "kind": kind, "fill": fill, "line": line,
                  "gradient_end": gradient_end, "line_width": line_width, "dash": dash}
        if targets or kind or any(single[k] not in (None, "") for k in
                                  ("fill", "line", "gradient_end", "line_width", "dash")):
            batch.insert(0, single)
        if not batch:
            raise InvalidParamsError("pass a style (targets/kind + fill/line/...) or styles")
        return {"success": True, **svc().set_style(model_id, batch)}

    @mcp.tool(name="save_dfd_model",description="Save a DFD model to its file.")
    @tool_result
    def save_dfd_model(model_id: str) -> dict:
        return {"success": True, **svc().save(model_id)}

    @mcp.tool(name="close_dfd_model", description="Close a DFD model (save=true saves first).")
    @tool_result
    def close_dfd_model(model_id: str, save: bool = False) -> dict:
        return {"success": True, **svc().close(model_id, save)}

    @mcp.tool(name="dfd_from_spec", description=(
        "Build a whole DFD in one call, lay it out, save it and check it. spec = {"
        "name, path (.bpm, new), code?, comment?, "
        "data: [{name, code?, definition?, comment?}], "
        "external_entities: [{name, code?, comment?, temporal?}], "
        "data_stores: [{name, code?, comment?}], "
        "processes: [{name, code?, comment?, parent?}]  (parent = code of a process "
        "to explode; any order), "
        "flows: [{source, destination, name?, code?, data?: [names], access?, comment?}], "
        "diagram_names?: {\"\": top diagram title, <process code>: child diagram title}, "
        "hide_process_numbers?: true to hide PowerDesigner's own '1.4.1' numbering on "
        "process symbols when the names already carry their numbers, "
        "styles?: [{targets?, kind?, fill?, line?, gradient_end?, line_width?, dash?}] "
        "(colours, see style_dfd)}. "
        "Context diagram: one process, entities, flows, no stores. Critical processes: "
        "add children with parent=<code> plus their flows and stores. On error the "
        "file is left as an empty DFD. Large specs: pass spec_path (a UTF-8 .json "
        "file with the same shape) instead of spec."))
    @tool_result
    def dfd_from_spec(spec: Optional[dict] = None, spec_path: str = "") -> dict:
        if spec is not None and spec_path:
            raise InvalidParamsError("pass either spec or spec_path, not both")
        if spec_path:
            spec = _load_spec(spec_path)
        if spec is None:
            raise InvalidParamsError("pass spec or spec_path")
        return {"success": True, **svc().from_spec(spec)}

    @mcp.tool(name="export_dfd_images", description=(
        "Export every diagram of a DFD model (top and each decomposed process) as "
        "PNG files into an existing folder. Labels are placed as PowerDesigner shows "
        "them after the model is saved and reopened."))
    @tool_result
    def export_dfd_images(model_id: str, folder: str) -> dict:
        return {"success": True, **svc().export_images(model_id, folder)}


def _load_spec(spec_path: str) -> dict:
    path = Path(spec_path).expanduser().resolve()
    if path.suffix.lower() != ".json" or not path.is_file():
        raise InvalidParamsError(f"spec_path must be an existing .json file: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))   # tolerate a BOM
    except ValueError as exc:
        raise InvalidParamsError(f"{path} is not valid JSON: {exc}")
    if not isinstance(data, dict):
        raise InvalidParamsError(f"{path} must contain a JSON object")
    return data
