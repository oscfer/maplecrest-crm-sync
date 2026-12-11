"""Check the live CRM against the starting copy and the audit log.

Every field that differs from the starting copy is marked as written by the app (an audit row wrote exactly
the value the CRM holds now) or changed outside the app. Every value the app wrote that the CRM no longer
holds is listed too. Reads only: the caller passes in what it read.
"""
import json

IGNORE = {"updated_at"}
ACCOUNT_OPS = {"update", "create", "note"}
CONTACT_OPS = {"contact-update", "contact-create"}


def _same(a, b):
    return ("" if a is None else a) == ("" if b is None else b)


def _written(audit_rows):
    """(kind, id) -> {field: (value, audit row)}: the last value the app wrote to each field."""
    out = {}
    for r in audit_rows:
        kind = "account" if r["op"] in ACCOUNT_OPS else "contact" if r["op"] in CONTACT_OPS else None
        after = json.loads(r["after"]) if r.get("after") else None
        if not kind or not isinstance(after, dict):
            continue
        for field, value in after.items():
            out.setdefault((kind, r["account_id"]), {})[field] = (value, r)
    return out


def _side(kind, key, base, now, written):
    """Rows for one kind of record (accounts or contacts)."""
    base_by = {x[key]: x for x in base}
    changes = []
    for x in now:
        xid, b = x[key], base_by.get(x[key])
        wrote = written.get((kind, xid), {})
        created = any(r["op"] in ("create", "contact-create") for _, r in wrote.values())
        if b is None:
            changes.append({"kind": kind, "id": x[key], "rec": x, "field": None, "old": None, "new": None,
                            "by_app": created, "row": next((r for _, r in wrote.values()), None)})
            continue
        for field, value in x.items():
            if field in IGNORE or _same(b.get(field), value):
                continue
            w = wrote.get(field)
            changes.append({"kind": kind, "id": xid, "rec": x, "field": field, "old": b.get(field), "new": value,
                            "by_app": bool(w) and _same(w[0], value), "row": w[1] if w else None,
                            "app_wrote": w[0] if w else None})
    now_by = {x[key]: x for x in now}
    missing = [{"kind": kind, "id": i, "rec": b} for i, b in base_by.items() if i not in now_by]
    lost = []
    for (k, xid), fields in written.items():
        if k != kind:
            continue
        cur = now_by.get(xid)
        for field, (value, row) in fields.items():
            if field in IGNORE:
                continue
            if cur is None or not _same(cur.get(field), value):
                lost.append({"kind": kind, "id": xid, "field": field, "wrote": value,
                             "now": None if cur is None else cur.get(field), "row": row, "gone": cur is None})
    return changes, missing, lost


def check(base_accounts, accounts, base_contacts, contacts, audit_rows):
    written = _written(audit_rows)
    a_changes, a_missing, a_lost = _side("account", "account_id", base_accounts, accounts, written)
    c_changes, c_missing, c_lost = _side("contact", "contact_id", base_contacts or [], contacts or [], written)
    changes = a_changes + c_changes
    return {"changes": changes, "missing": a_missing + c_missing, "lost": a_lost + c_lost,
            "by_app": sum(c["by_app"] for c in changes), "outside": sum(not c["by_app"] for c in changes)}
