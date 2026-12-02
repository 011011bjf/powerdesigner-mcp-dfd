"""Live DFD checks against a running PowerDesigner (not part of the offline suite).

1. A context diagram with many flows between the same pairs of symbols, built
   with ``dfd_from_spec``: it must keep every flow, pass the check and survive a
   second layout without adding symbols.
2. A small leveled model that exercises decomposition, data stores, balancing
   (including a deliberately unbalanced flow), cross-level flows between a
   child process and a sibling of its parent, and access validation.

Usage: python tests/live_dfd_check.py <existing output directory>
"""
from __future__ import annotations

import sys
from pathlib import Path

from pd_mcp.config import get_config
from pd_mcp.powerdesigner import dfd_com
from pd_mcp.powerdesigner.com_adapter import ComAdapter
from pd_mcp.powerdesigner.dfd_com import DfdService

PARTNERS = {"E1": "Cliente", "E2": "Almacen", "E3": "Proveedor"}
FLOWS_PER_PARTNER = 8   # 8 in + 8 out per partner -> 16 flows per symbol pair


def context_spec(path: str) -> dict:
    entities = [{"name": f"{c} {n}", "code": c} for c, n in PARTNERS.items()]
    data, flows = {}, []
    for code in PARTNERS:
        for i in range(1, FLOWS_PER_PARTNER + 1):
            for direction, (src, dst) in (("in", (code, "P0")), ("out", ("P0", code))):
                name = f"dato_{code.lower()}_{direction}_{i}"
                data[name] = {"name": name, "definition": f"{name} = campo_a + campo_b"}
                flows.append({"source": src, "destination": dst, "name": name, "data": [name]})
    return {"name": "Contexto de prueba", "code": "CTX", "path": path,
            "external_entities": entities,
            "processes": [{"name": "0 Sistema de pedidos", "code": "P0"}],
            "data": list(data.values()), "flows": flows,
            "diagram_names": {"": "Nivel 0 - Contexto"}}


def demo_spec(path: str) -> dict:
    return {
        "name": "Demo procesos criticos", "code": "DEMO", "path": path,
        "external_entities": [{"name": "Cliente", "code": "E2"},
                              {"name": "Servicio de correo", "code": "E5"}],
        "data_stores": [{"name": "Pedidos", "code": "D1"}],
        "processes": [{"name": "Registrar pedido", "code": "1.1", "parent": "1"},
                      {"name": "Gestionar pedidos", "code": "1"},
                      {"name": "Notificar cliente", "code": "1.2", "parent": "1"}],
        "data": [{"name": "solicitud de pedido", "definition": "cliente + articulos"},
                 {"name": "comprobante de pedido"}, {"name": "mensaje de pedido"},
                 {"name": "pedido registrado"}],
        "flows": [
            {"source": "E2", "destination": "1", "data": ["solicitud de pedido"]},
            {"source": "1", "destination": "E2", "data": ["comprobante de pedido"]},
            {"source": "1", "destination": "E5", "data": ["mensaje de pedido"]},
            {"source": "E2", "destination": "1.1", "data": ["solicitud de pedido"]},
            {"source": "1.1", "destination": "E2", "data": ["comprobante de pedido"]},
            {"source": "1.1", "destination": "D1", "data": ["pedido registrado"]},
            {"source": "D1", "destination": "1.2", "data": ["pedido registrado"]},
            # 'mensaje de pedido' to E5 is deliberately missing at level 1
        ]}


def symbol_counts(svc: DfdService, mid: str) -> list:
    def count():
        m = svc._model(mid)
        owners = [m] + [p for p, _, _ in dfd_com._walk_processes(m, 0, None)
                        if dfd_com._safe(p, "Composite", False)]
        return [dfd_com._diagram_of(o).Symbols.Count for o in owners]
    return svc._call(count)


def main(out_dir: str) -> int:
    out = Path(out_dir)
    svc = DfdService(ComAdapter(get_config()))
    ok = True
    for f in list(out.glob("*_test*.bpm")) + list(out.glob("*_test*.bpb")):
        f.unlink()

    # ---- 1. context diagram
    res = svc.from_spec(context_spec(str(out / "contexto_test.bpm")))
    mid = res["model"]["model_id"]
    expected = len(PARTNERS) * FLOWS_PER_PARTNER * 2
    counts = res["model"]["counts"]
    print("CONTEXT:", counts, "| check errors:", [e["code"] for e in res["check"]["errors"]])
    ok &= counts["flows"] == expected and res["check"]["passed"] and not res["layout_failed"]
    before = symbol_counts(svc, mid)
    svc.layout(mid)
    after = symbol_counts(svc, mid)
    print("symbols before/after a second layout:", before, after)
    ok &= before == after
    dd = svc.data_dictionary(mid, str(out / "diccionario_test.md"))
    print("dictionary entries:", dd["count"])
    ok &= dd["count"] == len(PARTNERS) * FLOWS_PER_PARTNER * 2

    # ---- 2. leveled demo; the context model stays open: two copies of the
    #         same template must get distinct ids
    res2 = svc.from_spec(demo_spec(str(out / "demo_test.bpm")))
    mid2 = res2["model"]["model_id"]
    open_ids = {x["model_id"] for x in svc.list_models()}
    distinct = mid2 != mid and {mid, mid2} <= open_ids
    print("distinct model ids with two DFDs open:", distinct)
    ok &= distinct
    svc.close(mid)
    errs = res2["check"]["errors"]
    print("DEMO:", res2["model"]["counts"], "| errors:", [(e["code"], e["message"]) for e in errs])
    unbalanced = [e for e in errs if e["code"] == "DFD_UNBALANCED"]
    ok &= len(unbalanced) == 1 and "mensaje de pedido" in unbalanced[0]["message"]
    store_flows = [f for f in svc.get_structure(mid2)["flows"]
                   if "data_store" in (f["source_kind"], f["destination_kind"])]
    print("store flows:", [(f["source"], f["destination"], f["access"]) for f in store_flows])
    ok &= {tuple(f["access"]) for f in store_flows} == {("update",), ("read",)}
    svc.add_flow(mid2, "1.2", "E5", data=["mensaje de pedido"])
    fixed = svc.check(mid2)
    print("after fixing the missing flow:", fixed["passed"])
    ok &= fixed["passed"]

    # a sibling of the decomposed process must be balanced by a cross-level flow
    svc.add_process(mid2, "Consultar stock", "2")
    svc.add_flow(mid2, "1", "2", data=["pedido registrado"])
    svc.add_flow(mid2, "2", "E2", data=["stock"])
    sib = [e for e in svc.check(mid2)["errors"] if e["code"] == "DFD_UNBALANCED"]
    print("sibling without a child-level flow:", [e["message"] for e in sib])
    ok &= len(sib) == 1
    cross = svc.add_flow(mid2, "1.2", "2", data=["pedido registrado"])
    print("cross-level flow drawn on:", cross["diagram_of"], "| drawn:", cross["drawn"])
    ok &= cross["diagram_of"] == "1" and svc.check(mid2)["passed"]

    # rules the service must refuse
    for label, call in (
        ("read access into a store", lambda: svc.add_flow(
            mid2, "1.1", "D1", data=["pedido registrado"], access="read")),
        ("flow between a process and its own child", lambda: svc.add_flow(
            mid2, "1", "1.1", data=["pedido registrado"])),
    ):
        try:
            call()
            print("FAIL accepted:", label)
            ok = False
        except Exception as exc:
            print("rejected:", label, "->", type(exc).__name__)
    svc.save(mid2)
    svc.close(mid2)
    print("RESULT", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
