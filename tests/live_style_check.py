"""Live colour checks against a running PowerDesigner (not part of the offline suite).

Builds a small leveled DFD with ``styles`` in the spec, restyles a store and one
flow afterwards, saves, closes, reopens and reads every colour back from the
file to prove they persist.  Also checks that bad input is refused.

Usage: python tests/live_style_check.py <existing output directory>
"""
from __future__ import annotations

import sys
from pathlib import Path

from pd_mcp.config import get_config
from pd_mcp.errors import InvalidParamsError
from pd_mcp.powerdesigner import dfd_com
from pd_mcp.powerdesigner.com_adapter import ComAdapter
from pd_mcp.powerdesigner.dfd_com import DfdService
from pd_mcp.powerdesigner.dfd_style import _kind_of, color_hex, parse_color

sys.path.insert(0, str(Path(__file__).parent))
from live_dfd_check import demo_spec  # noqa: E402


def read_back(svc: DfdService, mid: str) -> dict:
    """{(kind, name): (fill, line, width)} over every diagram, as hex strings."""
    def do():
        m = svc._model(mid)
        owners = [m] + [p for p, _, _ in dfd_com._walk_processes(m, 0, None)
                        if dfd_com._safe(p, "Composite", False)]
        out = {}
        for owner in owners:
            for s in dfd_com._iter_coll(dfd_com._diagram_of(owner).Symbols):
                obj = dfd_com._safe(s, "Object", None)
                kind = _kind_of(obj)
                fill = color_hex(s.FillColor) if kind != "flow" else None
                out.setdefault((kind, dfd_com._safe(obj, "Name", "")), set()).add(
                    (fill, color_hex(s.LineColor), s.LineWidth))
        return out
    return svc._call(do)


def main(out_dir: str) -> int:
    out = Path(out_dir)
    svc = DfdService(ComAdapter(get_config()))
    for f in list(out.glob("estilo_test*.bpm")) + list(out.glob("estilo_test*.bpb")):
        f.unlink()
    ok = True

    assert color_hex(parse_color("#FF8000")) == "#FF8000"
    for bad in ("rojo", "#12345", "#GG0000"):
        try:
            parse_color(bad)
            ok = False
            print("accepted bad colour", bad)
        except InvalidParamsError:
            pass

    spec = demo_spec(str(out / "estilo_test.bpm"))
    spec["styles"] = [
        {"kind": "process", "fill": "#FFD966", "line": "#7F6000", "line_width": 2},
        {"kind": "external_entity", "fill": "#C6E0B4", "gradient_end": "#548235"},
        {"kind": "flow", "line": "#2F5597"},
    ]
    res = svc.from_spec(spec)
    mid = res["model"]["model_id"]
    print("built:", res["model"]["counts"], "| check passed:", res["check"]["passed"])

    print("restyle:", svc.set_style(mid, [
        {"targets": ["D1"], "fill": "red", "line": "#000000"},
        {"targets": ["1.1"], "fill": "#F4B084"}]))
    try:
        svc.set_style(mid, [{"targets": ["NOPE"], "fill": "#FFFFFF"}])
        ok = False
        print("unknown target was accepted")
    except Exception as exc:
        print("unknown target refused:", type(exc).__name__)
    for bad in ({"kind": "process"}, {"fill": "#FFFFFF"}, {"kind": "wat", "fill": "#FFFFFF"}):
        try:
            svc.set_style(mid, [bad])
            ok = False
            print("accepted", bad)
        except InvalidParamsError:
            pass

    before = read_back(svc, mid)
    svc.save(mid)
    png = svc.export_images(mid, str(out))
    svc.close(mid)
    mid2 = svc.open_model(str(out / "estilo_test.bpm"))["model_id"]
    after = read_back(svc, mid2)
    for (kind, name), vals in sorted(after.items()):
        print(f"  {kind:16} {name:24} {sorted(vals, key=str)}")
    ok &= before == after
    print("colours identical after save + reopen:", before == after)
    procs = {n: v for (k, n), v in after.items() if k == "process"}
    ok &= all(("#FFD966" in {x[0] for x in v}) or n == "Registrar pedido"
              for n, v in procs.items())
    ok &= {x[0] for x in after[("data_store", "Pedidos")]} == {"#FF0000"}
    ok &= all(x[1] == "#2F5597" for (k, _), v in after.items() if k == "flow" for x in v)
    print("images:", png["files"])
    svc.close(mid2)
    print("RESULT:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
