"""Live check against a running PowerDesigner: FK must not merge onto the child PK.

Run: powerdesigner-mcp python env ->  python tests/live_fk_check.py
"""
import sys

from pd_mcp.config import get_config
from pd_mcp.powerdesigner.com_adapter import ComAdapter
from pd_mcp.services.validation import validate_model


def main() -> int:
    a = ComAdapter(get_config())
    a.connect()
    ok = True
    mid = a.create_model("PDM", "FkCheck", "FKCHECK", "PostgreSQL 9.x")["model_id"]
    p = a.create_table(mid, "Paciente", "paciente")["ref"]
    a.create_column(mid, p, {"name": "Id", "code": "id", "data_type": "INTEGER",
                             "mandatory": True, "primary": True})
    c = a.create_table(mid, "Cita", "cita")["ref"]
    a.create_column(mid, c, {"name": "Id", "code": "id", "data_type": "INTEGER",
                             "mandatory": True, "primary": True})
    n = a.create_table(mid, "Nota", "nota")["ref"]
    a.create_column(mid, n, {"name": "NotaId", "code": "nota_id", "data_type": "INTEGER",
                             "mandatory": True, "primary": True})
    for child in ("cita", "nota"):
        ref = a.create_reference(mid, "paciente", child, code=f"fk_{child}_paciente")
        joins = [(j["parent_column"], j["child_column"]) for j in ref["joins"]]
        good = joins == [("id", "paciente_id")]
        ok &= good
        print(("PASS" if good else "FAIL"), child, joins)
    report = validate_model(a, mid)
    print("validate errors:", [e["code"] for e in report["errors"]])
    ok &= not report["errors"]
    try:
        a.create_model("PDM", "Bad", "BAD", "pgsql9.xdb")
        print("FAIL invalid DBMS accepted")
        ok = False
    except Exception as exc:
        print("PASS invalid DBMS rejected:", str(exc)[:80])
    a.close_model(mid, False)
    print("RESULT", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
