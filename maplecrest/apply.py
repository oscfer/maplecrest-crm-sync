"""Execute one approved proposal against the customer relationship management (CRM) system.

Safety:
- Only reached from the review app's Approve action. The real client refuses every write to the live CRM
  unless the app is in write mode and config.WRITES_ENABLED is True (hard-coded False); simulate mode
  writes to the local copy of the CRM API.
- Pre-flight: BEFORE the first write, re-reads every account the proposal touches and refuses if a
  field we are about to change no longer holds the value the reviewer saw ("before"), if the standard
  operating procedure (SOP) outcome changed, or if an account now exists where we would create one.
  So a blocked proposal writes nothing (no stray account in a CRM that has no delete).
- Idempotent: a created account id is stored immediately; a retry reuses it instead of creating
  another. Operations already in their target state are skipped.
- Notes are appended (read current note, add a line), never overwritten.
"""
from . import config, schema, sop
from .matcher import is_linked, same_address
from .normalize import norm_street, zip5


class ApplyBlocked(RuntimeError):
    pass


def _resolve(value, refs):
    return refs.get(value[1:], value) if isinstance(value, str) and value.startswith("$") else value


def _find_existing_created(client, fields):
    """A previous attempt OF THIS PROPOSAL may have created the account and crashed before we recorded the id.
    It is recognised by its creation note (which carries this proposal's date and source), or by its name when
    there is no note, so an account another proposal created at the same address is never taken for it: that one
    is a clash, refused in the pre-flight."""
    mark = (fields.get("note") or "").strip()
    for a in client.list_accounts(zip=fields["billing_zip"], parent_id=fields["parent_id"]):
        if a.get("created_by_candidate") and norm_street(a["billing_street"]) == norm_street(fields["billing_street"]) \
                and zip5(a["billing_zip"]) == zip5(fields["billing_zip"]) \
                and (mark in (a.get("note") or "") if mark else a.get("name") == fields.get("name")):
            return a
    return None


def _check_live(op, live):
    for k, v in op.get("before", {}).items():
        if (live.get(k) or "") != (v or ""):
            raise ApplyBlocked(f"{op['account_id']}.{k} changed since review: expected '{v}', live '{live.get(k)}'. Re-run the pipeline.")
    expect = op.get("sop_expect")
    if expect:
        now_decision = sop.decide(live.get("lifetime_revenue"), live.get("outstanding_ar"))
        if now_decision != expect:
            raise ApplyBlocked(f"SOP outcome for {op['account_id']} changed ({expect} -> {now_decision}); sent back to review.")


def _already_done(op, live, refs):
    target = {k: _resolve(v, refs) for k, v in op["set"].items()}
    return all((live.get(k) or "") == (v or "") for k, v in target.items())


def _preflight(client, ops, refs):
    """Every check, before any write. Raises ApplyBlocked; returns nothing."""
    touched = {op["account_id"] for op in ops if op["op"] == "update"}
    for op in ops:
        if op["op"] == "update_contact":
            live = client.get_contact(op["contact_id"])
            if not _contact_done(op, live):
                _check_contact(op, live)
            continue
        if op["op"] == "create_contact":
            continue      # its account is checked (or created) by the account operations; a repeat is found by name
        if op["op"] == "update":
            live = client.get_account(op["account_id"])
            if not _already_done(op, live, refs):
                _check_live(op, live)
        elif op["ref"] not in refs and not _find_existing_created(client, op["fields"]):
            f = op["fields"]
            clash = [a for a in client.list_accounts(state=f["billing_state"])
                     if a["account_id"] not in touched and not is_linked(a)
                     and same_address(a, f["billing_street"], f["billing_city"], f["billing_state"], f["billing_zip"])]
            if clash:
                raise ApplyBlocked(f"An account now exists at {f['billing_street']}, {f['billing_city']} "
                                   f"({clash[0]['account_id']} '{clash[0]['name']}'). Nothing was written. Re-run the pipeline.")


def _find_existing_contact(client, fields, refs):
    """The same person already on that account (created by an earlier attempt, or by hand)."""
    acct = _resolve(fields["account_id"], refs)
    if not acct or acct.startswith("$"):
        return None
    name = " ".join(fields["name"].split()).lower()
    return next((c for c in client.list_contacts(account_id=acct) if " ".join((c.get("name") or "").split()).lower() == name), None)


def _contact_done(op, live):
    return all(live.get(k) == v for k, v in op["set"].items())


def _check_contact(op, live):
    for k, v in op.get("before", {}).items():
        if live.get(k) != v:
            raise ApplyBlocked(f"contact {op['contact_id']}.{k} changed since review: expected '{v}', live '{live.get(k)}'. Re-run the pipeline.")


def _contact_body(fields, creating=False):
    probe = {k: ("001" + "0" * 15 if isinstance(v, str) and v.startswith("$") else v) for k, v in fields.items()}
    errs = schema.contact_errors(probe, None, creating=creating)
    if errs:
        raise ApplyBlocked("Refusing to send a contact value the CRM may not accept: " + "; ".join(f"{k} {m}" for k, m in errs))


def _check_body(fields, account_id=None, creating=False):
    errs = schema.account_errors(fields, None, account_id=account_id, creating=creating)
    if errs:
        raise ApplyBlocked("Refusing to send a value the CRM may not accept: " + "; ".join(f"{k} {m}" for k, m in errs))


def apply_proposal(store, client, pid):
    p = store.get(pid)
    if p is None:
        raise ValueError("no such proposal")
    if any(op["op"] == "finding" for op in p["operations"]):
        raise ApplyBlocked("This finding writes nothing: fix it in the CRM by hand, then dismiss it with Reject.")
    if any(op["op"] == "decide" for op in p["operations"]):
        raise ApplyBlocked("This item writes nothing by itself: choose what happened with Resolve (closed or sold), "
                           "or Reject it if Maplecrest still runs the location.")
    if not store.claim_for_apply(pid):
        raise ApplyBlocked(f"proposal {pid} is '{p['status']}', not pending")
    refs = dict(p.get("result") or {})
    try:
        for op in p["operations"]:   # every body is checked before the first write
            if op["op"] == "create":
                _check_body(op["fields"], creating=True)
            elif op["op"] == "create_contact":
                _contact_body(op["fields"], creating=True)
            elif op["op"] == "update_contact":
                _contact_body(op["set"])
            else:
                _check_body({k: ("001" + "0" * 15 if isinstance(v, str) and v.startswith("$") else v) for k, v in op["set"].items()},
                            account_id=op["account_id"])
        _preflight(client, p["operations"], refs)
        for op in p["operations"]:
            if op["op"] == "create_contact":
                ref = op["ref"]
                if ref in refs:
                    continue
                fields = {k: _resolve(v, refs) for k, v in op["fields"].items()}
                existing = _find_existing_contact(client, fields, refs)
                if existing:
                    refs[ref] = existing["contact_id"]
                    store.set_result(pid, refs)
                    store.audit(pid, "contact-create-reused", existing["contact_id"], None, existing, {"note": "this person is already a contact of the account"})
                    continue
                created = client.create_contact(fields)
                refs[ref] = created["contact_id"]
                store.set_result(pid, refs)
                store.audit(pid, "contact-create", created["contact_id"], None, fields, created)
                continue
            if op["op"] == "update_contact":
                live = client.get_contact(op["contact_id"])
                if _contact_done(op, live):
                    continue
                _check_contact(op, live)
                body = {k: _resolve(v, refs) for k, v in op["set"].items()}
                resp = client.update_contact(op["contact_id"], body)
                store.audit(pid, "contact-update", op["contact_id"], {k: live.get(k) for k in body}, body, resp)
                continue
            if op["op"] == "create":
                ref = op["ref"]
                if ref in refs:
                    continue  # created on an earlier attempt
                existing = _find_existing_created(client, op["fields"])
                if existing:
                    refs[ref] = existing["account_id"]
                    store.set_result(pid, refs)
                    store.audit(pid, "create-reused", existing["account_id"], None, existing, {"note": "found account created by an earlier attempt"})
                    continue
                created = client.create_account(op["fields"])
                refs[ref] = created["account_id"]
                store.set_result(pid, refs)  # persist immediately
                store.audit(pid, "create", created["account_id"], None, op["fields"], created)
            else:
                acct_id = op["account_id"]
                target = {k: _resolve(v, refs) for k, v in op["set"].items()}
                live = client.get_account(acct_id)
                if _already_done(op, live, refs):
                    continue  # already applied (retry after partial failure)
                _check_live(op, live)  # again, in case it changed during this apply
                body = dict(target)
                if op.get("note"):
                    body["note"] = (live.get("note") + "\n" if live.get("note") else "") + op["note"]
                resp = client.update_account(acct_id, body)
                store.audit(pid, "update", acct_id, {k: live.get(k) for k in body}, body, resp)
        store.set_status(pid, "applied")
    except Exception as e:
        store.set_status(pid, "error", f"{type(e).__name__}: {e}")
        raise
    return refs
