"""Reject with an alternative: the reviewer rejects a proposal and chooses another fix, which
becomes a new proposal, checked and approved like any other. Nothing here talks to the network.

For a website community (key location:<slug>), the person can choose
  - which of the accounts at the address survives (duplicates),
  - that an existing account is the community, instead of creating one (new account),
  (a wrong parent is always fixed the way the change of ownership procedure says, for whichever account survives:
  the procedure is a must, so a person cannot choose the other way),
  - other field values, or to leave a field as it is.
For any other proposal, the person can change the values it writes, or leave a field as it is.
"""
import json

from . import classify, config, schema
from .classify import _proposal, fingerprint, used
from .matcher import facility_pool
from .scraper import Location

PREFIX = "resolve:alt:"          # resolve:* proposals are a person's; a run never supersedes them


class InvalidAlternative(ValueError):
    pass


def key_for(p):
    return PREFIX + p["key"]


def options(p, accounts):
    """What the alternative form offers for proposal p."""
    ev = p.get("evidence") or {}
    by_id = {a["account_id"]: a for a in accounts}
    out = {"location": p["key"].startswith("location:"), "survivors": [], "existing": [], "sop": None, "fields": []}
    if out["location"]:
        out["survivors"] = [by_id[m["account"]["account_id"]] for m in ev.get("matches", []) if m["account"]["account_id"] in by_id]
        if p["kind"] == "create":
            loc = Location(**ev["website"])
            near = [a["account_id"] for a in ev.get("near_misses", [])]
            same_state = [a for a in facility_pool(accounts) if a.get("billing_state") == loc.state]
            out["existing"] = [by_id[i] for i in near if i in by_id] + \
                sorted((a for a in same_state if a["account_id"] not in near), key=lambda a: a["name"].lower())
        if ev.get("sop"):
            out["sop"] = ev["sop"]["decision"]
    survivor = (ev.get("survivor") or {}).get("account_id")
    for i, op in enumerate(p["operations"]):
        cid = _contact_ref(op, i)
        if cid:                                   # contact changes: their values can be edited too
            for k, v in _body(op).items():
                if k != "account_id":
                    out["fields"].append({"account_id": cid, "field": k, "value": v, "before": (op.get("before") or {}).get(k)})
            continue
        if op["op"] == "update" and (not out["location"] or op["account_id"] == survivor):
            for k, v in op["set"].items():
                if out["location"] and k in ("parent_id", "status"):
                    continue                     # decided by the choices above
                if not str(v).startswith("$") and k not in ("duplicate_of_account", "chow_current_account"):
                    out["fields"].append({"account_id": op["account_id"], "field": k, "value": v,
                                          "before": (op.get("before") or {}).get(k)})
    return out


def build(p, choice, accounts, run_date, reason, contacts=None):
    """choice: {"survivor": id, "existing": id, "fields": {(account_id, field): value or None}}.
    Returns the new proposal. Raises InvalidAlternative."""
    reason = (reason or "").strip()
    if not reason:
        raise InvalidAlternative("Say why (it is recorded with the rejection and on the new proposal).")
    if p["status"] not in ("pending", "error"):
        raise InvalidAlternative("Only an open proposal can be replaced.")
    config.use_accounts(accounts)
    by_id = {a["account_id"]: a for a in accounts}
    fields = choice.get("fields") or {}
    for (aid, k), v in fields.items():
        if v is not None:
            if aid.startswith(("003", "new-contact-")):
                if k == "is_active":
                    v = fields[(aid, k)] = v.strip().lower() in ("true", "1", "yes")
                errs = schema.contact_errors({k: v}, set(by_id))
            else:
                errs = schema.account_errors({k: v}, set(by_id), account_id=aid)
            if errs:
                raise InvalidAlternative(f"{k}: {errs[0][1]}")
    ev = p.get("evidence") or {}
    if p["key"].startswith("location:"):
        new = _location(p, choice, accounts, by_id, run_date, fields)
        _carry_contacts(p, new, contacts)
    else:
        new = _edited(p, fields, run_date)
    if new is None or not new["operations"]:
        raise InvalidAlternative("This choice writes nothing. To change nothing, use Reject instead.")
    if fingerprint(new["operations"]) == p["fingerprint"]:
        raise InvalidAlternative("This is the same as the proposal. Approve it instead, or change something.")
    new["key"] = key_for(p)
    new["title"] = "Alternative: " + new["title"]
    new["summary"] = [f"A person rejected proposal #{p['id']} and chose this instead. Reason: {reason}"] + new["summary"]
    new["evidence"] = {**new["evidence"], "alternative_to": p["id"], "reason": reason,
                       "account": ev.get("account") or new["evidence"].get("account")}
    used(new, "alternative")
    new["fingerprint"] = fingerprint(new["operations"])
    return new


def _location(p, choice, accounts, by_id, run_date, fields):
    ev = p["evidence"]
    loc = Location(**ev["website"])
    force = {}
    if choice.get("existing"):
        a = by_id.get(choice["existing"])
        if not a:
            raise InvalidAlternative(f"No account {choice['existing']} in the CRM.")
        force["accounts"] = [a]
    elif choice.get("survivor"):
        ids = [m["account"]["account_id"] for m in ev.get("matches", [])]
        if choice["survivor"] not in ids:
            raise InvalidAlternative("Choose one of the accounts at this address.")
        force["accounts"] = [by_id[i] for i in ids if i in by_id]
        force["survivor"] = choice["survivor"]
    if choice.get("sop"):
        raise InvalidAlternative("The change of ownership procedure decides between re-parent and change of ownership; "
                                 "it cannot be overruled.")
    survivor_id = force.get("survivor") or (force["accounts"][0]["account_id"] if force.get("accounts") else None)
    mine = {k: v for (aid, k), v in fields.items() if survivor_id is None or aid == survivor_id}
    if mine:
        force["fields"] = mine
    new = classify.classify_location(loc, facility_pool(accounts), accounts, run_date, force=force)
    return new


def _target(p):
    """Where a location proposal puts the community: the new account ("$new") or the surviving account."""
    if any(op["op"] == "create" for op in p["operations"]):
        return "$new"
    return ((p.get("evidence") or {}).get("survivor") or {}).get("account_id")


def _carry_contacts(p, new, contacts):
    """The contact changes of the rejected proposal go with the alternative (the administrator, for example),
    re-pointed at the account the alternative keeps. A duplicate's contacts follow the alternative's duplicates."""
    if new is None:
        return
    old_to, new_to = _target(p), _target(new)
    losers = {op["account_id"] for op in p["operations"] if op["op"] == "update" and "duplicate_of_account" in op["set"]}
    carried = []
    for op in p["operations"]:
        if op["op"] not in ("create_contact", "update_contact"):
            continue
        if op["op"] == "update_contact" and op.get("account_id") in losers and set(op["set"]) == {"account_id"}:
            continue                                   # a duplicate's contact moving: rebuilt below
        op = json.loads(json.dumps(op))
        values = op["fields"] if op["op"] == "create_contact" else op["set"]
        if old_to and op.get("account_id") == old_to:
            op["account_id"] = new_to
        for k, v in list(values.items()):
            if v == old_to and old_to:
                values[k] = new_to
        if op["op"] == "update_contact" and values.get("account_id") and values["account_id"] == (op.get("before") or {}).get("account_id"):
            values.pop("account_id")                   # already on that account
            (op.get("before") or {}).pop("account_id", None)
        if values:
            carried.append(op)
    new["operations"] += carried
    if contacts:
        classify.contacts_follow(new, contacts)


def _contact_ref(op, i):
    if op["op"] == "update_contact":
        return op["contact_id"]
    if op["op"] == "create_contact":
        return f"new-contact-{i}"
    return None


def _body(op):
    return op.get("set") if op["op"] == "update_contact" else op.get("fields") or {}


def _edited(p, fields, run_date):
    ops = []
    for i, op in enumerate(p["operations"]):
        cid = _contact_ref(op, i)
        if cid:
            key = "set" if op["op"] == "update_contact" else "fields"
            body = dict(op[key])
            for k in list(body):
                if (cid, k) in fields:
                    if fields[(cid, k)] is None:
                        if op["op"] == "create_contact" and k == "name":
                            raise InvalidAlternative("A new contact needs a name; untick nothing but optional fields.")
                        body.pop(k)
                    else:
                        body[k] = fields[(cid, k)]
            if [k for k in body if k != "account_id"]:
                ops.append({**op, key: body})
            continue
        if op["op"] != "update":
            ops.append(op)
            continue
        op = {**op, "set": dict(op["set"]), "before": dict(op.get("before") or {})}
        for k in list(op["set"]):
            if (op["account_id"], k) in fields:
                v = fields[(op["account_id"], k)]
                if v is None:
                    op["set"].pop(k)
                    op["before"].pop(k, None)
                else:
                    op["set"][k] = v
        if op["set"]:
            if op.get("note"):
                op["note"] = classify.note_line(run_date, "Chosen by a person instead of the sync's proposal: " +
                                                ", ".join(f"{k} -> '{v}'" for k, v in op["set"].items()))
            ops.append(op)
    return _proposal(p["key"], p["kind"], p["title"], ops, list(p["summary"]), list(p["warnings"]),
                     {k: v for k, v in (p.get("evidence") or {}).items() if k != "rules"}, (p.get("evidence") or {}).get("rules", []))
