"""FastMCP server assembly."""

from __future__ import annotations

import logging

from mcp.server.fastmcp import FastMCP

from ..server_context import Backend
from . import prompts, resources
from . import (tools_advanced, tools_dfd, tools_eam, tools_model, tools_modify, tools_oom,
               tools_read)

log = logging.getLogger("pdmcp.server")

INSTRUCTIONS = """\
PowerDesigner Database Modeling Automation MCP.

 lets AI agents operate PowerDesigner (CDM/LDM/PDM) like a database modeling
 engineer: manage models, create tables/columns/primary keys/foreign
 keys/indexes/domains, apply structured schema patches, validate designs
 against rules, generate DDL and convert CDM->LDM->PDM - all through the
 official PowerDesigner COM Automation API (never by touching .pdm binaries).

Key behaviours:
* Every mutating tool accepts dry_run=true to preview the plan.
* apply_schema_patch / create_database_schema run atomically (auto-rollback).
* begin_transaction / rollback_transaction give exact file-level restore.
* Object references ("ref") returned by list/get tools can be passed to
  other tools; most tools also accept object codes for convenience.
* Recommended course-design loop: inspect -> design -> dry_run -> apply ->
  validate_model / check_database_design -> fix -> generate_ddl -> save_model.

Data Flow Diagrams (Yourdon/DeMarco) live in separate .bpm models handled by the
*_dfd tools (model ids dfdN): create_dfd_model or dfd_from_spec -> external
entities, processes (parent=<code> explodes a critical process into a child
diagram), data stores, flows carrying data-dictionary elements -> check_dfd
(including parent/child balancing) -> dfd_data_dictionary -> layout_dfd -> save.

C4 diagrams (context, containers, components) live in architecture models (.eam)
handled by the *_c4* tools (model ids c4_N): c4_from_spec builds elements (Role,
System, Application, Database, Component), relations (Application Link / Role
Association) and views (with Architecture Area boundaries) in one call ->
check_c4 -> c4_relationship_matrix -> export_c4_images.

UML class diagrams live in Object-Oriented Models (.oom) handled by the *oom* /
*class_diagram* tools (model ids oomN): class_diagram_from_spec builds packages,
classes, enums, attributes, operations, associations and dependencies, one diagram
per package, lays them out compactly (own track per line, own port per link end)
and checks the drawing for overlaps -> check_class_diagram_layout ->
export_class_diagram_images.
"""


def create_server(backend: Backend | None = None) -> FastMCP:
    backend = backend or Backend()
    mcp = FastMCP("powerdesigner", instructions=INSTRUCTIONS)

    tools_model.register(mcp, backend)
    tools_read.register(mcp, backend)
    tools_modify.register(mcp, backend)
    tools_advanced.register(mcp, backend)
    tools_dfd.register(mcp, backend)
    tools_eam.register(mcp, backend)
    tools_oom.register(mcp, backend)
    resources.register(mcp, backend)
    prompts.register(mcp, backend)

    return mcp
