"""Settle an account that is no longer on the Maplecrest website, once a person knows what happened.

The person picks an outcome; this module turns it into a normal proposal (shown before writing, checked
again just before writing, audited). The change of ownership procedure decides how a sale is written,
never the person:
  closed  -> status Inactive + note
  active  -> status back to Active + note (only for an account flagged Needs Review: Maplecrest still runs it)
  sold    -> revenue AND accounts receivable > 0:
               the new owner already has an account for the facility -> only chow_current_account = it
               otherwise -> create the facility under the new owner's parent, then chow_current_account = new id
             else:
               the new owner already has an account for the facility -> duplicate_of_account + Inactive
               otherwise -> re-parent to the new owner (status back to Active if it was Needs Review)
Nothing here talks to the network.
"""
from . import classify, config, sop
from .classify import _acct_view, _proposal, note_line

OUTCOMES = ("closed", "sold", "active")
NEEDS_REVIEW = "Needs Review"


class InvalidResolution(ValueError):
    """The submitted choice would leave the account undecided, or does not fit the data."""


def parent_companies(accounts):
    """Accounts that are parents of other accounts (candidate new owners), Maplecrest excluded."""
    config.use_accounts(accounts)
    ids = {a.get("parent_id") for a in accounts if a.get("parent_id")}
    return sorted((a for a in accounts if a["account_id"] in ids and a["account_id"] != config.MAPLECREST_PARENT_ID),
                  key=lambda a: a["name"].lower())


def build(account, outcome, accounts, run_date, reason="", new_parent_id="", existing_id="", new_name=""):
    """Return a proposal dict for the chosen outcome. Raises InvalidResolution for an invalid submit."""
    config.use_accounts(accounts)
    a, reason = account, (reason or "").strip()
    by_id = {x["account_id"]: x for x in accounts}
    status = a.get("status")
    if outcome not in OUTCOMES:
        raise InvalidResolution("Choose what happened: closed or sold" + (" (or still Maplecrest)" if status == NEEDS_REVIEW else "") + ".")
    if a.get("parent_id") != config.MAPLECREST_PARENT_ID:
        raise InvalidResolution(f"{a['account_id']} is no longer under Maplecrest; nothing to resolve.")
    if a.get("chow_current_account") or a.get("duplicate_of_account") or status == "Inactive":
        raise InvalidResolution(f"{a['account_id']} is already resolved (Inactive, a duplicate, or a change of ownership).")
    key, aid = f"resolve:{a['account_id']}", a["account_id"]
    decision = sop.decide(a.get("lifetime_revenue"), a.get("outstanding_ar"))
    evidence = {"account": _acct_view(a), "sop": {"lifetime_revenue": a.get("lifetime_revenue"),
                                                 "outstanding_ar": a.get("outstanding_ar"), "decision": decision},
                "resolution": {"outcome": outcome, "reason": reason, "new_parent_id": new_parent_id, "existing_id": existing_id}}
    who = f" Reason given: {reason}" if reason else ""

    if outcome == "closed":
        if not reason:
            raise InvalidResolution("Say how you know it closed (the reason goes into the account's note).")
        ops = [{"op": "update", "account_id": aid, "set": {"status": "Inactive"}, "before": {"status": status},
                "note": note_line(run_date, f"Resolved: facility closed. {reason}")}]
        summary = [f"A person confirmed the facility closed.{who}", "Status becomes Inactive; nothing else changes."]
        return _proposal(key, "resolve-closed", f"{a['name']}: closed -> Inactive", ops, summary, [], evidence, ["resolution"])

    if outcome == "active":
        if status != NEEDS_REVIEW:
            raise InvalidResolution("Still Maplecrest is only for an account flagged Needs Review. Otherwise reject the item.")
        if not reason:
            raise InvalidResolution("Say how you know Maplecrest still runs it (the reason goes into the account's note).")
        ops = [{"op": "update", "account_id": aid, "set": {"status": "Active"}, "before": {"status": status},
                "note": note_line(run_date, f"Resolved: still operated by Maplecrest (missing from its website). {reason}")}]
        summary = [f"A person confirmed Maplecrest still runs this facility; the website is missing it.{who}",
                   "Status goes back to Active."]
        return _proposal(key, "resolve-active", f"{a['name']}: still Maplecrest -> Active", ops, summary, [], evidence, ["resolution"])

    # sold
    parent = by_id.get(new_parent_id)
    if not parent or parent["account_id"] not in {p["account_id"] for p in parent_companies(accounts)}:
        raise InvalidResolution("Sold: choose the new owner's parent company account.")
    succ = None
    if existing_id:
        succ = by_id.get(existing_id)
        if not succ or succ.get("parent_id") != parent["account_id"]:
            raise InvalidResolution(f"The facility account {existing_id} is not under {parent['name']}.")
        if succ.get("status") == "Inactive" or succ.get("duplicate_of_account") or succ.get("chow_current_account"):
            raise InvalidResolution(f"{existing_id} is itself resolved (Inactive, duplicate or change of ownership); pick the current account.")
    evidence["new_owner"] = _acct_view(parent)
    if succ:
        evidence["successors"] = [_acct_view(succ)]
    money = (f"revenue ${a.get('lifetime_revenue') or 0:,}, outstanding accounts receivable ${a.get('outstanding_ar') or 0:,}")
    summary = [f"A person confirmed the facility was sold to {parent['name']}.{who}"]

    if decision == sop.CHOW:
        summary.append(f"{money}: per the change of ownership procedure the old account is kept exactly as it is "
                       "(status included) and only chow_current_account is set.")
        if succ:
            summary.append(f"{parent['name']} already has an account for it ({succ['account_id']}), so no new account is created.")
            ops = [{"op": "update", "account_id": aid, "set": {"chow_current_account": succ["account_id"]},
                    "before": {"chow_current_account": a.get("chow_current_account") or ""}, "note": None, "sop_expect": sop.CHOW}]
            return _proposal(key, "resolve-chow", f"{a['name']}: sold, change of ownership to {succ['name']}", ops, summary, [], evidence, ["resolution", "chow_rule"])
        fields = {"name": (new_name or "").strip() or a["name"], "parent_id": parent["account_id"],
                  "billing_street": a.get("billing_street"), "billing_city": a.get("billing_city"),
                  "billing_state": a.get("billing_state"), "billing_zip": a.get("billing_zip"),
                  "care_type": a.get("care_type") or "", "phone": a.get("phone") or "", "status": "Active",
                  "note": note_line(run_date, f"Change of ownership: replaces {aid} (formerly under Maplecrest); history stays on the old account")}
        summary.append(f"{parent['name']} has no account for it yet, so one is created under {parent['name']}.")
        ops = [{"op": "create", "ref": "new", "fields": fields},
               {"op": "update", "account_id": aid, "set": {"chow_current_account": "$new"},
                "before": {"chow_current_account": a.get("chow_current_account") or ""}, "note": None, "sop_expect": sop.CHOW}]
        return _proposal(key, "resolve-chow", f"{a['name']}: sold, change of ownership to a new {parent['name']} account",
                         ops, summary, [], evidence, ["resolution", "chow_rule"])

    summary.append(f"{money}: no billing history to preserve, so the existing account is moved (change of ownership procedure).")
    if succ:
        summary.append(f"{parent['name']} already has an account for it ({succ['account_id']}): this one becomes its duplicate and Inactive.")
        set_ = {"duplicate_of_account": succ["account_id"], "status": "Inactive"}
        ops = [{"op": "update", "account_id": aid, "set": set_, "before": {k: a.get(k) for k in set_},
                "note": note_line(run_date, f"Resolved: sold to {parent['name']}; duplicate of {succ['account_id']}.{who}"), "sop_expect": sop.REPARENT}]
        return _proposal(key, "resolve-duplicate", f"{a['name']}: sold, duplicate of {succ['name']}", ops, summary, [], evidence, ["resolution", "chow_rule"])
    set_ = {"parent_id": parent["account_id"]}
    if status == NEEDS_REVIEW:
        set_["status"] = "Active"
    ops = [{"op": "update", "account_id": aid, "set": set_, "before": {k: a.get(k) for k in set_},
            "note": note_line(run_date, f"Resolved: sold to {parent['name']}; re-parented.{who}"), "sop_expect": sop.REPARENT}]
    return _proposal(key, "resolve-reparent", f"{a['name']}: sold, re-parent to {parent['name']}", ops, summary, [], evidence, ["resolution", "chow_rule"])


def keep_email(finding, keep_contact_id, contacts):
    """A person's choice on a shared-email finding: the chosen contact keeps the email, the others' is cleared.
    Uses the contacts as they are now. Raises InvalidResolution if the choice no longer fits."""
    email = next((o.get("subject") for o in finding["operations"] if o["op"] == "finding"), None)
    if not email:
        raise InvalidResolution("this item is not a shared email")
    sharing = sorted((c for c in contacts if (c.get("email") or "").strip().lower() == email),
                     key=lambda c: c["contact_id"])
    keep = next((c for c in sharing if c["contact_id"] == keep_contact_id), None)
    if keep is None:
        raise InvalidResolution(f"contact {keep_contact_id} no longer has {email}")
    others = [c for c in sharing if c is not keep]
    if not others:
        raise InvalidResolution(f"nobody else has {email} any more: nothing to clear")
    ops = [{"op": "update_contact", "contact_id": c["contact_id"], "account_id": c["account_id"],
            "set": {"email": ""}, "before": {"email": c["email"]}} for c in others]
    p = {"key": f"resolve:email:{email}", "kind": "resolve-email",
         "title": f"{keep['name']} keeps {email}; cleared for {', '.join(c['name'] for c in others)}",
         "operations": ops,
         "summary": [f"A person chose {keep['name']} ({keep.get('title') or 'no title'}) as the owner of {email}.",
                     *(f"{c['name']} ({c.get('title') or 'no title'}): email cleared; nothing else changes." for c in others)],
         "warnings": [],
         "evidence": {"contacts": [{k: c.get(k) for k in ("contact_id", "name", "title", "email", "account_id")} for c in sharing],
                      "kept": keep["contact_id"], "finding_id": finding.get("id"),
                      "rules": ["shared_email", "resolution"]}}
    p["fingerprint"] = classify.fingerprint(ops)
    return p
