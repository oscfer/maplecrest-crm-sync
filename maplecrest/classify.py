"""Turn website locations + customer relationship management (CRM) accounts into proposals.

One grouped proposal per website location (or per orphan account). A proposal is an ordered list of
operations that is approved or rejected as a whole:
  1. resolve duplicates (losers point at the survivor, Inactive)
  2. re-parent or change of ownership (CHOW) for the survivor, per the change of ownership procedure
  3. field fixes (name, address, care type)
Nothing here talks to the network; it is pure and testable.
"""
import hashlib
import json

from . import config, consistency, rules, schema, sop
from .matcher import facility_pool, match_location, near_misses, same_address
from .normalize import collapse, digits, norm_street, us_phone, zip5


FIELD_LABELS = {"name": "name", "billing_street": "street", "billing_city": "city", "billing_state": "state",
                "billing_zip": "zip", "care_type": "care type", "phone": "phone"}


def note_line(run_date, text):
    return f"[{config.NOTE_TAG} {run_date}] {text}"


def fingerprint(operations):
    """Stable identity of a proposal: what it would write. Notes/dates/evidence are excluded so a
    rejected proposal is not re-proposed tomorrow just because the date in its note changed."""
    core = []
    for op in operations:
        c = {"op": op["op"], "account_id": op.get("account_id"), "set": op.get("set")}
        if op["op"] == "finding":     # what the finding is about, so two findings on one account stay apart
            c.update({k: op.get(k) for k in ("check", "contact_id", "subject")})
        if op["op"] in ("create", "create_contact"):
            c["fields"] = {k: v for k, v in op["fields"].items() if k != "note"}
        if op["op"] == "update_contact":     # two contacts of one account get the same change: keep them apart
            c["contact_id"] = op["contact_id"]
        core.append(c)
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()


def _acct_view(a):
    keys = ("account_id", "name", "parent_id", "parent_name", "billing_street", "billing_city", "billing_state",
            "billing_zip", "care_type", "status", "phone", "lifetime_revenue", "outstanding_ar",
            "chow_current_account", "duplicate_of_account", "note")
    return {k: a.get(k) for k in keys}


def _care_types(loc):
    """The website's offerings as CRM care types; an offering with no CRM equivalent is left out."""
    mapped = [config.CARE_TYPE_MAP.get(o, o) for o in loc.care_offerings]
    return [c for c in mapped if c and c in schema.CARE_TYPES]


def _site_fields(loc):
    care = _care_types(loc)
    return {
        "name": loc.name, "parent_id": config.MAPLECREST_PARENT_ID, "billing_street": loc.street,
        "billing_city": loc.city, "billing_state": loc.state, "billing_zip": loc.zip,
        "care_type": care[0] if care else "", "phone": us_phone(loc.phone), "status": "Active",
    }


def _survivor_rank(a, loc):
    """The account's marks on the survivor ladder (rules.SURVIVOR_STEPS, without the final id tie-break)."""
    has_money = (a.get("lifetime_revenue") or 0) > 0 or (a.get("outstanding_ar") or 0) > 0
    return (
        a.get("parent_id") == config.MAPLECREST_PARENT_ID,          # already under Maplecrest
        has_money,                                                  # billing history
        a.get("parent_id") in config.ACQUIRED_PARENT_IDS,           # brand Maplecrest acquired
        digits(a.get("phone")) == digits(loc.phone) != "",          # phone matches website
        collapse(a.get("billing_street")).lower() == collapse(loc.street).lower(),  # exact address text
    )


def pick_survivor(cands, loc):
    """Returns (survivor, reasons). Ties broken by lowest account_id (deterministic)."""
    ranked = sorted(cands, key=lambda a: a["account_id"])
    ranked = sorted(ranked, key=lambda a: _survivor_rank(a, loc), reverse=True)
    s = ranked[0]
    labels = [label.lower() for label, _ in rules.SURVIVOR_STEPS[:-1]]
    why = [l for l, v in zip(labels, _survivor_rank(s, loc)) if v] or ["lowest account id (tie-break)"]
    return s, why


def _field_fixes(a, loc):
    """Fields on an existing account that truly differ from the website (abbreviations and phone
    formatting never count)."""
    set_, before = {}, {}
    if collapse(a["name"]) != collapse(loc.name):
        set_["name"] = loc.name
    if norm_street(a["billing_street"]) != norm_street(loc.street):
        set_["billing_street"] = loc.street
    if (a.get("billing_city") or "").lower() != loc.city.lower():
        set_["billing_city"] = loc.city
    if (a.get("billing_state") or "").upper() != loc.state.upper():
        set_["billing_state"] = loc.state
    if zip5(a.get("billing_zip")) != zip5(loc.zip):
        set_["billing_zip"] = loc.zip
    mapped = _care_types(loc)
    if mapped and a.get("care_type") not in mapped:
        set_["care_type"] = mapped[0]
    site_phone = us_phone(loc.phone)   # written in the CRM's format; a phone that is not a US number is never written
    if site_phone and digits(a.get("phone")) != digits(site_phone):   # formatting-only differences never count
        set_["phone"] = site_phone
    for k in set_:
        before[k] = a.get(k)
    return set_, before


def _describe(set_, before):
    return "; ".join(f"{k}: '{before.get(k) or ''}' -> '{v}'" for k, v in set_.items())


def contacts_follow(p, contacts):
    """A duplicate's contacts move to the surviving account, in the same proposal."""
    on = {}
    for c in contacts or []:
        on.setdefault(c.get("account_id"), []).append(c)
    moves = []
    for op in p["operations"]:
        target = (op.get("set") or {}).get("duplicate_of_account")
        for c in on.get(op.get("account_id"), []) if target else []:
            moves.append({"op": "update_contact", "contact_id": c["contact_id"], "account_id": op["account_id"],
                          "set": {"account_id": target}, "before": {"account_id": op["account_id"]}})
            p["summary"].append(f"Contact {c['name']} ({c.get('title') or 'no title'}) moves from the duplicate "
                                f"{op['account_id']} to {'the new Maplecrest account' if target.startswith('$') else target}.")
    if moves:
        p["operations"] += moves
        p["title"] += " + move contacts"
        p["fingerprint"] = fingerprint(p["operations"])
        used(p, "contacts_follow")


def classify_location(loc, pool, all_accounts, run_date, force=None):
    """force (a person's alternative, maplecrest/alternative.py): {"accounts": [...]} the accounts that are this
    community, {"survivor": id} which one survives, {"fields": {field: value or None}} field fixes to write instead (None: leave that field as it is)."""
    force = force or {}
    matches = ([(a, ["chosen by a person"]) for a in force["accounts"]] if force.get("accounts")
               else match_location(loc, pool))
    ops, summary, warnings = [], [], []
    evidence = {
        "website": loc.to_dict(),
        "matches": [{"account": _acct_view(a), "reasons": r} for a, r in matches],
    }

    if not matches:
        fields = _site_fields(loc)
        fields["note"] = note_line(run_date, f"Created from Maplecrest website listing {loc.url}")
        ops.append({"op": "create", "ref": "new", "fields": fields})
        summary.append("No account in the CRM matches this website location by address (or by name with the same state and zip/street number).")
        evidence["near_misses"] = [_acct_view(a) for a in near_misses(loc, all_accounts)]
        if evidence["near_misses"]:
            summary.append("Similar-looking accounts were checked and rejected (different address); see near misses.")
        return _proposal(f"location:{loc.slug}", "create", f"{loc.name}: create new account under Maplecrest", ops, summary, warnings, evidence,
                         ["match_address", "create_new"])

    rules_used = ["match_address"]
    cands = [a for a, _ in matches]
    for a, r in matches:
        if r and r[0].startswith("name match"):
            warnings.append(f"{a['account_id']} '{a['name']}' matches by name only (same state and zip or street number), not by "
                            f"address: CRM '{a['billing_street']}, {a['billing_city']}' vs website '{loc.street}, {loc.city}'. "
                            "Check it is the same community before approving.")
    survivor, why = pick_survivor(cands, loc)
    if force.get("survivor"):
        survivor = next(a for a in cands if a["account_id"] == force["survivor"])
        why = ["chosen by a person"]
    if len(cands) > 1:
        rules_used += ["duplicates", "survivor_order"]
    evidence["survivor"] = {"account_id": survivor["account_id"], "why": why}
    if len(cands) > 1:   # every candidate on the ladder, and where each one lost
        evidence["survivor"]["ladder"] = rules.survivor_ladder(
            cands, {a["account_id"]: _survivor_rank(a, loc) for a in cands}, survivor["account_id"])
    losers = [a for a in cands if a is not survivor]

    # 1. duplicates
    for l in losers:
        if sop.decide(l.get("lifetime_revenue"), l.get("outstanding_ar")) == sop.CHOW:
            if l.get("parent_id") != survivor.get("parent_id"):
                rules_used += ["duplicate_money", "chow_rule"]
                # Another owner's account with billing history at this address: per the change of ownership procedure it stays
                # untouched and only points at the current account (as after a change of ownership).
                ops.append({"op": "update", "account_id": l["account_id"], "set": {"chow_current_account": survivor["account_id"]},
                            "before": {"chow_current_account": l.get("chow_current_account") or ""},
                            "note": None, "sop_expect": sop.CHOW})
                summary.append(f"Second account {l['account_id']} '{l['name']}' ({l.get('parent_name') or 'no parent'}) has revenue "
                               f"${l['lifetime_revenue']:,} and outstanding accounts receivable ${l['outstanding_ar']:,}: per the change of ownership procedure it is not inactivated; "
                               f"chow_current_account -> {survivor['account_id']}.")
            else:
                rules_used += ["duplicate_money"]
                warnings.append(f"Duplicate {l['account_id']} has revenue and outstanding accounts receivable under the same parent; "
                                "left unchanged. Resolve it by hand.")
            continue
        if (l.get("lifetime_revenue") or 0) > 0 or (l.get("outstanding_ar") or 0) > 0:
            warnings.append(f"Duplicate {l['account_id']} has revenue or accounts receivable history; check before inactivating.")
        set_ = {"duplicate_of_account": survivor["account_id"], "status": "Inactive"}
        ops.append({"op": "update", "account_id": l["account_id"], "set": set_,
                    "before": {k: l.get(k) for k in set_},
                    "note": note_line(run_date, f"Duplicate of {survivor['account_id']} ({loc.name}, {loc.street}); marked Inactive"),
                    # checked again at approval: a copy that has since gained revenue and receivables is not inactivated
                    "sop_expect": sop.REPARENT})
        summary.append(f"Duplicate: {l['account_id']} '{l['name']}' ({l.get('parent_name') or 'no parent'}) -> duplicate of {survivor['account_id']}, Inactive.")

    kind = "duplicate" if losers else "update"
    fixes, before = _field_fixes(survivor, loc)
    if survivor.get("status") == "Inactive":   # the website lists it: it operates
        fixes["status"], before["status"] = "Active", "Inactive"
        rules_used.append("reactivate")
        summary.append(f"{survivor['account_id']} is Inactive, but the website lists this community: reactivate it "
                       "(Active) instead of creating a second account.")

    # 2. parent
    if survivor.get("parent_id") != config.MAPLECREST_PARENT_ID:
        decision = sop.decide(survivor.get("lifetime_revenue"), survivor.get("outstanding_ar"))   # a must: never overruled
        rules_used.append("chow_rule")
        evidence["sop"] = {"lifetime_revenue": survivor.get("lifetime_revenue"),
                           "outstanding_ar": survivor.get("outstanding_ar"), "decision": decision}
        old_parent = survivor.get("parent_name") or "no parent"
        if decision == sop.CHOW:
            fields = _site_fields(loc)
            fields["note"] = note_line(run_date, f"Change of ownership (CHOW): replaces {survivor['account_id']} "
                                                 f"(formerly under {old_parent}); history stays on the old account")
            # The other copies at this address point at the NEW account (the current one), not at the old one that
            # this change of ownership retires: so the account is created first.
            for op in ops:
                for k in ("duplicate_of_account", "chow_current_account"):
                    if (op.get("set") or {}).get(k) == survivor["account_id"]:
                        op["set"][k] = "$new"
                        if op.get("note"):
                            op["note"] = op["note"].replace(f"Duplicate of {survivor['account_id']}", "Duplicate of the new Maplecrest account")
            summary[:] = [line.replace(f"duplicate of {survivor['account_id']}", "duplicate of the new Maplecrest account")
                          .replace(f"chow_current_account -> {survivor['account_id']}", "chow_current_account -> the new Maplecrest account")
                          for line in summary]
            ops.insert(0, {"op": "create", "ref": "new", "fields": fields})
            ops.append({"op": "update", "account_id": survivor["account_id"], "set": {"chow_current_account": "$new"},
                        "before": {"chow_current_account": survivor.get("chow_current_account") or ""},
                        "note": None, "sop_expect": sop.CHOW})
            summary.append(f"Wrong parent ({old_parent}) and revenue ${survivor['lifetime_revenue']:,} with outstanding accounts receivable "
                           f"${survivor['outstanding_ar']:,}: per the change of ownership procedure, leave {survivor['account_id']} untouched, create a new "
                           f"account under Maplecrest, and set chow_current_account on the old account.")
            return _proposal(f"location:{loc.slug}", "chow", f"{loc.name}: change of ownership (CHOW) to a new Maplecrest account",
                             ops, summary, warnings, evidence, rules_used)
        fixes = {"parent_id": config.MAPLECREST_PARENT_ID, **fixes}
        before = {"parent_id": survivor.get("parent_id") or "", **before}
        kind = "reparent"
        summary.append(f"Wrong parent ({old_parent}); revenue ${survivor.get('lifetime_revenue') or 0:,}, outstanding accounts receivable "
                       f"${survivor.get('outstanding_ar') or 0:,} -> not both > 0, so re-parent directly to Maplecrest.")

    for k, v in (force.get("fields") or {}).items():
        if k in ("parent_id", "status"):
            continue                     # decided by the steps above, not by the field form
        if v is None:
            fixes.pop(k, None)
            before.pop(k, None)
        elif (survivor.get(k) or "") != v:
            fixes[k], before[k] = v, survivor.get(k)
        else:
            fixes.pop(k, None)
            before.pop(k, None)

    # 3. field fixes
    if set(fixes) & {"name", "billing_street", "billing_city", "billing_state", "billing_zip"}:
        rules_used.append("website_wins")
    if "phone" in fixes:
        rules_used.append("phone")
    if "care_type" in fixes:
        rules_used.append("care_type")
    if fixes:
        ops.append({"op": "update", "account_id": survivor["account_id"], "set": fixes, "before": before,
                    "note": note_line(run_date, "Updated from Maplecrest website: " + _describe(fixes, before)),
                    "sop_expect": sop.REPARENT if "parent_id" in fixes else None})
        other = {k: v for k, v in fixes.items() if k not in ("parent_id", "status")}
        if other:
            summary.append("Field fixes on " + survivor["account_id"] + ": " + _describe(other, before))

    if not ops:
        return None
    # The title names every kind of write in the proposal, so nothing is hidden behind one label.
    parts = []
    if any(op["account_id"] != survivor["account_id"] for op in ops):
        parts.append("resolve duplicates")
    if "parent_id" in fixes:
        parts.append("re-parent to Maplecrest")
    if fixes.get("status") == "Active":
        parts.append("reactivate")
    fields = [FIELD_LABELS.get(k, k) for k in fixes if k not in ("parent_id", "status")]
    if fields:
        parts.append("update " + ", ".join(fields))
    return _proposal(f"location:{loc.slug}", kind, f"{loc.name}: {' + '.join(parts)}", ops, summary, warnings, evidence, rules_used)


def classify_orphan(a, all_accounts, run_date):
    """A Maplecrest child account not listed on the website."""
    successors = [b for b in facility_pool(all_accounts)
                  if b["account_id"] != a["account_id"] and b.get("status") != "Inactive" and b.get("parent_id") != config.MAPLECREST_PARENT_ID
                  and same_address(b, a["billing_street"], a["billing_city"], a["billing_state"], a["billing_zip"])]
    evidence = {"account": _acct_view(a), "successors": [_acct_view(b) for b in successors]}
    summary = [f"'{a['name']}' ({a['billing_street']}, {a['billing_city']}) is under Maplecrest in the CRM but is not on the Maplecrest website."]
    key = f"orphan:{a['account_id']}"
    if len(successors) == 1:
        succ = successors[0]
        decision = sop.decide(a.get("lifetime_revenue"), a.get("outstanding_ar"))
        evidence["sop"] = {"lifetime_revenue": a.get("lifetime_revenue"), "outstanding_ar": a.get("outstanding_ar"), "decision": decision}
        summary.append(f"Another account at the same address belongs to a different owner: {succ['account_id']} '{succ['name']}' ({succ.get('parent_name')}).")
        if decision == sop.CHOW:
            summary.append(f"Revenue ${a['lifetime_revenue']:,} and outstanding accounts receivable ${a['outstanding_ar']:,}: per the change of ownership procedure, keep this account "
                           f"exactly as is and point chow_current_account at the existing {succ['account_id']} (creating another would duplicate it).")
            ops = [{"op": "update", "account_id": a["account_id"], "set": {"chow_current_account": succ["account_id"]},
                    "before": {"chow_current_account": a.get("chow_current_account") or ""}, "note": None, "sop_expect": sop.CHOW}]
            return _proposal(key, "orphan-chow", f"{a['name']}: change of ownership (CHOW) to {succ['name']}", ops, summary, [], evidence,
                             ["orphan_successor", "chow_rule"])
        summary.append("No revenue plus accounts receivable blocker: this account duplicates the new owner's account, so mark it a duplicate of it and Inactive.")
        set_ = {"duplicate_of_account": succ["account_id"], "status": "Inactive"}
        ops = [{"op": "update", "account_id": a["account_id"], "set": set_, "before": {k: a.get(k) for k in set_},
                "note": note_line(run_date, f"Not on Maplecrest website; facility now under {succ.get('parent_name')} as {succ['account_id']}"),
                "sop_expect": sop.REPARENT}]          # checked again at approval
        return _proposal(key, "orphan-duplicate", f"{a['name']}: duplicate of {succ['name']}", ops, summary, [], evidence,
                         ["orphan_successor", "chow_rule"])

    if a.get("status") == "Needs Review":
        return None   # already flagged: a person settles it with Resolve in the review app
    if sop.decide(a.get("lifetime_revenue"), a.get("outstanding_ar")) == sop.CHOW:
        # Billing needs this account preserved exactly as it is, so not even the Needs Review flag is written.
        # The item waits in the review app until a person resolves it (closed or sold) or rejects it.
        summary.append(f"No other account at this address. Revenue ${a['lifetime_revenue']:,} and outstanding accounts receivable "
                       f"${a['outstanding_ar']:,}: billing needs this account kept exactly as it is, so nothing is written to it "
                       "until a person decides what happened (Resolve: closed or sold; Reject if Maplecrest still runs it).")
        evidence["sop"] = {"lifetime_revenue": a.get("lifetime_revenue"), "outstanding_ar": a.get("outstanding_ar"), "decision": sop.CHOW}
        ops = [{"op": "decide", "account_id": a["account_id"]}]
        return _proposal(key, "orphan-decide", f"{a['name']}: not on website, needs a decision", ops, summary, [], evidence,
                         ["chow_rule", "orphan_decide"])
    summary.append("No other account at this address, so there is no evidence of who owns it now or whether it closed. "
                   "Flag it for a human (Needs Review) rather than claim it is Inactive; then settle it with Resolve.")
    ops = [{"op": "update", "account_id": a["account_id"], "set": {"status": "Needs Review"},
            "before": {"status": a.get("status")},
            "note": note_line(run_date, "Not listed on the Maplecrest website; no successor account found at this address. Needs Review.")}]
    warnings = ["Multiple possible successors; review manually."] if len(successors) > 1 else []
    return _proposal(key, "orphan-review", f"{a['name']}: not on website -> Needs Review", ops, summary, warnings, evidence,
                     ["orphan_needs_review"])


def _proposal(key, kind, title, ops, summary, warnings, evidence, rules_used=()):
    """rules_used: the keys of maplecrest/rules.py RULES that decided this proposal, recorded by the code that
    applied them (shown under "How this was decided"; never reconstructed afterwards)."""
    evidence = {**evidence, "rules": list(dict.fromkeys(rules_used))}
    return {"key": key, "kind": kind, "title": title, "operations": ops, "summary": summary,
            "warnings": warnings, "evidence": evidence, "fingerprint": fingerprint(ops)}


def used(p, *keys):
    """Record that a rule changed proposal p after it was built."""
    p["evidence"]["rules"] = list(dict.fromkeys(p["evidence"].get("rules", []) + list(keys)))


def _same_person(a, b):
    return collapse(a or "").lower() == collapse(b or "").lower() != ""


def _facility_accounts(ids_here, accounts):
    """The accounts of one facility: those matched to it, plus those whose duplicate or change of ownership link
    points at them (their contacts belong to the same facility, before and after a proposal is approved)."""
    out = set(ids_here)
    out |= {a["account_id"] for a in accounts
            if a.get("duplicate_of_account") in ids_here or a.get("chow_current_account") in ids_here}
    return out


def website_statements(locations, accounts, contacts, results, proposals, run_date):
    """What the website says beyond each community's own fields, checked against the CRM:
    the number of communities (homepage), the states served (About page), the corporate office (footer), and
    each community's administrator (its page) against the CRM's contacts. Website checks: they come before the
    CRM's own data. Returns the new proposals and findings; also adds the administrator to match evidence."""
    from .consistency import _finding, _view
    facts = getattr(locations, "facts", None) or {}
    ids = {a["account_id"]: a for a in accounts}
    out = []

    n, stated = len(locations), facts.get("stated_count")
    if stated and n < stated:
        out.append(_finding("finding:site:count", None, "site_count", f"The website says {stated} communities; {n} were found",
                            [f"The homepage says the operator serves {stated} communities, but its pages link to {n}. "
                             "A community may be missing from every page, or the text is out of date."],
                            {"stated": stated, "found": n}, subject=f"{stated}/{n}", source="website"))

    served = facts.get("states_served")
    if served:
        for loc in locations:
            if loc.state not in served:
                out.append(_finding(f"finding:site-state:{loc.slug}", None, "site_state", f"{loc.name}: in {loc.state}, a state the operator does not list",
                                    [f"The About page lists {', '.join(served)}; this community's page says {loc.state}."],
                                    {"website": loc.to_dict()}, subject=loc.slug, source="website"))
        for a in accounts:
            if (a.get("parent_id") == config.MAPLECREST_PARENT_ID and a.get("billing_state") and a["billing_state"] not in served
                    and a.get("status") != "Inactive"):
                out.append(_finding(f"finding:account-state:{a['account_id']}", a["account_id"], "account_state",
                                    f"{a['name']}: under the operator, in {a['billing_state']}",
                                    [f"The About page lists {', '.join(served)}; this account is in {a['billing_state']}."],
                                    {"account": _view(a)}, source="website"))

    office, parent = facts.get("corporate_office"), ids.get(config.MAPLECREST_PARENT_ID)
    if office and parent:
        set_ = {k: v for k, v in office.items()
                if (norm_street(parent.get(k)) != norm_street(v) if k == "billing_street"
                    else (parent.get(k) or "").lower() != v.lower())}
        if set_:
            before = {k: parent.get(k) or "" for k in set_}
            out.append(_proposal(f"parent:{parent['account_id']}", "update", f"{parent['name']}: address from the website",
                                 [{"op": "update", "account_id": parent["account_id"], "set": set_, "before": before,
                                   "note": note_line(run_date, "Corporate office from the website footer: " + _describe(set_, before))}],
                                 [f"The website footer gives the corporate office: {office['billing_street']}, {office['billing_city']}, "
                                  f"{office['billing_state']}. The parent account has: '{parent.get('billing_street') or ''}', "
                                  f"'{parent.get('billing_city') or ''}', '{parent.get('billing_state') or ''}'. The zip is not on the "
                                  "website, so it is left as it is."],
                                 [], {"account": _acct_view(parent), "corporate_office": office}, ["site_statements", "website_wins"]))

    if contacts is None:
        return out
    by_account = {}
    for c in contacts:
        by_account.setdefault(c.get("account_id"), []).append(c)
    loc_by_slug = {l.slug: l for l in locations}
    by_key = {p["key"]: p for p in proposals}
    named = {}            # how many communities name each administrator (a person named twice is ambiguous)
    for l in locations:
        if l.administrator:
            k = collapse(l.administrator).lower()
            named[k] = named.get(k, 0) + 1
    is_admin = lambda c: (c.get("title") or "").lower() == "administrator"
    contact_view = lambda c: {k: c.get(k) for k in ("contact_id", "name", "title", "email", "phone", "is_active", "account_id")}
    for r in results:
        loc = loc_by_slug.get(r["slug"])
        if not loc or not loc.administrator:
            continue
        here = _facility_accounts({x["account_id"] for x in r["accounts"]}, accounts)
        cs = [c for i in sorted(here) for c in by_account.get(i, [])]
        for x in r["accounts"]:   # match evidence: the website's administrator is a contact on this account
            if any(_same_person(c["name"], loc.administrator) for c in by_account.get(x["account_id"], [])):
                x["reasons"] = x["reasons"] + [f"administrator {loc.administrator} (website) is a contact on this account"]
        present = [c for c in cs if _same_person(c["name"], loc.administrator)]
        if present:
            # The administrator is a contact here: make sure they are active and titled Administrator,
            # and that no other active contact of the facility still carries that title.
            keep = next((c for c in present if c.get("is_active")), present[0])
            set_ = {}
            if not keep.get("is_active"):
                set_["is_active"] = True
            if not is_admin(keep):
                set_["title"] = "Administrator"
            others = [c for c in cs if c not in present and is_admin(c) and c.get("is_active")]
            ops, why = [], []
            if set_:
                ops.append({"op": "update_contact", "contact_id": keep["contact_id"], "account_id": keep["account_id"],
                            "set": set_, "before": {k: keep.get(k) for k in set_}})
                if "is_active" in set_:
                    why.append(f"The community's page names {loc.administrator} as administrator; the CRM has them as an inactive "
                               "contact: set active again.")
                if "title" in set_:
                    why.append(f"The community's page names {loc.administrator} as administrator; the CRM's title for them is "
                               f"'{keep.get('title') or ''}': set to Administrator. Reject if the website is out of date.")
            for c in others:
                ops.append({"op": "update_contact", "contact_id": c["contact_id"], "account_id": c["account_id"],
                            "set": {"is_active": False}, "before": {"is_active": True}})
                why.append(f"{c['name']} is also an active Administrator contact of this facility, but the website names "
                           f"{loc.administrator}: deactivated (never deleted). Reject if {c['name']} only changed role.")
            if ops:
                parts = (["reactivate " + loc.administrator] if "is_active" in set_ else []) + \
                        (["title Administrator for " + loc.administrator] if "title" in set_ else []) + \
                        (["deactivate extra administrator " + ", ".join(c["name"] for c in others)] if others else [])
                out.append(_proposal(f"admin:{loc.slug}", "contacts", f"{loc.name}: " + "; ".join(parts), ops, why, [],
                                     {"website": loc.to_dict(), "contacts": [contact_view(c) for c in [keep] + others],
                                      "administrator": loc.administrator}, ["administrator"]))
            continue
        admins = [c for c in cs if is_admin(c) and c.get("is_active")]
        elsewhere = [c for c in contacts if _same_person(c["name"], loc.administrator) and c.get("account_id") not in here]
        if elsewhere and (len(elsewhere) > 1 or named.get(collapse(loc.administrator).lower(), 0) > 1):
            # Unclear case: the same name on several accounts, or several communities name this person
            out.append(_finding(f"finding:admin-elsewhere:{loc.slug}", (r["accounts"] or [{}])[0].get("account_id"),
                                "admin_elsewhere", f"{loc.name}: administrator {loc.administrator} is a contact elsewhere",
                                [f"The community's page names {loc.administrator}; the CRM has that name on " +
                                 ", ".join(f"{ids.get(c['account_id'], {}).get('name', c['account_id'])} ({c.get('title') or 'no title'})"
                                           for c in elsewhere) +
                                 ". It is unclear which account is right, so nothing is added or moved: decide by hand."],
                                {"website": loc.to_dict(), "contacts": [contact_view(c) for c in elsewhere]},
                                subject=loc.slug, source="website"))
            continue
        move = elsewhere[0] if elsewhere else None
        also = ""
        prop = by_key.get(f"location:{loc.slug}")
        new_account = prop and any(o["op"] == "create" for o in prop["operations"])
        if new_account:
            target = "$new"
        elif prop and prop["evidence"].get("survivor"):
            target = prop["evidence"]["survivor"]["account_id"]
        elif r["accounts"]:
            target = sorted(x["account_id"] for x in r["accounts"])[0]
        else:
            continue
        if move:    # the person is a contact on one other account: move that contact here instead of adding a second
            mset = {"account_id": target, "title": "Administrator", "is_active": True}
            mset = {k: v for k, v in mset.items() if move.get(k) != v}
            ops = [{"op": "update_contact", "contact_id": move["contact_id"], "account_id": move["account_id"],
                    "set": mset, "before": {k: move.get(k) for k in mset}}]
            also = (f" {loc.administrator} is already a contact on {ids.get(move['account_id'], {}).get('name', move['account_id'])} "
                    f"({move.get('title') or 'no title'}): that contact moves here (one person, one contact).")
        else:
            ops = [{"op": "create_contact", "ref": "admin", "account_id": target,
                    "fields": {"account_id": target, "name": loc.administrator, "title": "Administrator", "is_active": True}}]
        ops += [{"op": "update_contact", "contact_id": c["contact_id"], "account_id": c["account_id"],
                 "set": {"is_active": False}, "before": {"is_active": True}} for c in admins]
        verb = "moved here" if move else "added"
        why = (f"The community's page names {loc.administrator} as administrator. "
               + (f"The CRM's Administrator contact is {', '.join(c['name'] for c in admins)}: deactivated, and "
                  f"{loc.administrator} {verb}. Reject if the old contact only changed role." if admins
                  else f"No contact of this facility has that name or the Administrator title: {loc.administrator} is {verb}"
                       + ("." if move else " (no email or phone: the website gives none for the person).")) + also)
        if new_account:   # the contact belongs to the account the proposal creates
            prop["operations"] += ops
            prop["title"] += " + move administrator contact here" if move else " + add administrator contact"
            prop["summary"].append(why)
            prop["fingerprint"] = fingerprint(prop["operations"])
            used(prop, "administrator")
            continue
        out.append(_proposal(f"admin:{loc.slug}", "contacts",
                             f"{loc.name}: administrator {loc.administrator}" + (" (moved from another account)" if move else "")
                             + (" replaces " + ", ".join(c["name"] for c in admins) if admins else ""),
                             ops, [why], [], {"website": loc.to_dict(), "contacts": [
                                 {k: c.get(k) for k in ("contact_id", "name", "title", "email", "phone", "is_active", "account_id")}
                                 for c in admins + elsewhere], "administrator": loc.administrator}, ["administrator"]))
    # the same administrator evidence on the proposals' matched accounts
    for p in proposals:
        loc = loc_by_slug.get(p["key"].partition(":")[2]) if p["key"].startswith("location:") else None
        for m in (p["evidence"].get("matches") or []) if loc and loc.administrator else []:
            if any(_same_person(c["name"], loc.administrator) for c in by_account.get(m["account"]["account_id"], [])):
                m["reasons"] = m["reasons"] + [f"administrator {loc.administrator} (website) is a contact on this account"]
    return out


def retired_contacts(proposals, accounts, contacts, matched_ids):
    """(An operator decision: a finding, never a write.) Active contacts on an account taken out of use:
    by a change of ownership (chow_current_account), either to Maplecrest (the new Maplecrest account gets only the
    website's administrator) or away from it, or because it left the website (Needs Review). The old account is
    left untouched (billing), and nothing says where the person works now, so a person checks."""
    from .consistency import _finding
    if not contacts:
        return []
    ids = {a["account_id"]: a for a in accounts}
    why = {}    # account id -> (reason, the facility is now Maplecrest's)
    for p in proposals:                               # proposed now (pending)
        for o in p["operations"]:
            s = o.get("set") or {}
            if o.get("op") != "update":
                continue
            if s.get("chow_current_account"):
                to_maplecrest = p["key"].startswith("location:")          # a website community: Maplecrest runs it now
                why.setdefault(o["account_id"], ("a change of ownership to Maplecrest is proposed for it" if to_maplecrest
                                                  else "a change of ownership away from Maplecrest is proposed for it", to_maplecrest))
            elif s.get("status") == "Needs Review" and p["kind"].startswith("orphan"):
                why.setdefault(o["account_id"], ("it is no longer on the website and is proposed for Needs Review", False))
    for a in accounts:                                # already in the CRM
        if a.get("chow_current_account"):
            cur = ids.get(a["chow_current_account"]) or {}
            to_maplecrest = cur.get("parent_id") == config.MAPLECREST_PARENT_ID
            why.setdefault(a["account_id"], (f"it changed owner{' to Maplecrest' if to_maplecrest else ''} (current account "
                                             f"{a['chow_current_account']})", to_maplecrest))
        elif (a.get("status") == "Needs Review" and a.get("parent_id") == config.MAPLECREST_PARENT_ID
              and a["account_id"] not in matched_ids and not a.get("duplicate_of_account")):
            why.setdefault(a["account_id"], ("it is no longer on the website and is set to Needs Review", False))
    out = []
    for c in sorted(contacts, key=lambda c: c["contact_id"]):
        a = ids.get(c.get("account_id"))
        if not a or not c.get("is_active") or a["account_id"] not in why:
            continue
        reason, to_maplecrest = why[a["account_id"]]
        who = f"{c['name']} ({c.get('title') or 'no title'}) is an active contact on {a['account_id']} '{a['name']}': {reason}."
        if to_maplecrest:
            title = f"{c['name']}: still on the old account of {a['name']}, not on the new Maplecrest account"
            text = (who + " The old account is left as it is (billing history), and the new Maplecrest account gets only "
                    "the website's administrator. If the person still works there, move the contact to the new account "
                    "by hand; otherwise deactivate it. Then dismiss this.")
        else:
            title = f"{c['name']}: still active on {a['name']}, which Maplecrest no longer runs"
            text = (who + " That account is left as it is (billing history), and nothing says where the person works "
                    "now. Move or deactivate the contact by hand if needed, then dismiss this.")
        out.append(_finding(f"finding:retired-contact:{c['contact_id']}", a["account_id"], "contact_on_retired", title, [text],
                            {"contact": {k: c.get(k) for k in ("contact_id", "name", "title", "email", "phone", "is_active", "account_id")},
                             "account": _acct_view(a)}, c["contact_id"]))
        out[-1]["evidence"]["rules"] = ["retired_contacts"]
    return out


def _website_ids(proposals, matched_ids):
    """Every account the website checks matched, flagged or proposed to change: the checks of the CRM's own data leave them alone."""
    ids = set(matched_ids)
    for p in proposals:
        for op in p["operations"]:
            if op.get("account_id"):
                ids.add(op["account_id"])
            ids.update(v for v in (op.get("set") or {}).values() if isinstance(v, str) and v.startswith("001"))
        acct = (p["evidence"].get("account") or {}).get("account_id")
        if acct:
            ids.add(acct)
    return ids


def classify(locations, accounts, run_date, contacts=None):
    """Returns (proposals, stats). Website checks first; then the CRM's internal consistency
    (maplecrest/consistency.py) on every account the website checks left alone. contacts: the CRM's contacts,
    or None when they were not read (contact checks are then skipped). Findings come back in the same list, kind
    "finding": they write nothing and the app shows them apart from the proposals."""
    config.use_accounts(accounts)     # Maplecrest and its acquired brands, found by name in this CRM
    pool = facility_pool(accounts)
    proposals, matched_ids, clean, results = [], set(), 0, []
    for loc in locations:
        matches = match_location(loc, pool)
        for a, _ in matches:
            matched_ids.add(a["account_id"])
        p = classify_location(loc, pool, accounts, run_date)
        if p:
            proposals.append(p)
        else:
            clean += 1
        # How every location was classified, including confident matches that need no change.
        results.append({"slug": loc.slug, "name": loc.name, "city": loc.city, "state": loc.state, "url": loc.url,
                        "outcome": p["kind"] if p else "match", "proposal_key": p["key"] if p else None,
                        "accounts": [{"account_id": a["account_id"], "name": a["name"], "reasons": r} for a, r in matches]})
    for a in pool:
        if (a.get("parent_id") == config.MAPLECREST_PARENT_ID and a["account_id"] not in matched_ids
                and a.get("status") != "Inactive"):     # Inactive and not on the website: consistent, nothing to do
            p = classify_orphan(a, accounts, run_date)
            if p:
                proposals.append(p)
            results.append({"slug": None, "name": a["name"], "city": a.get("billing_city"), "state": a.get("billing_state"),
                            "url": None, "outcome": p["kind"] if p else "orphan-flagged", "proposal_key": p["key"] if p else None,
                            "accounts": [{"account_id": a["account_id"], "name": a["name"], "reasons": ["under Maplecrest in the CRM, not on the website"]}]})
    for p in proposals if contacts else []:
        contacts_follow(p, contacts)
    proposals += website_statements(locations, accounts, contacts, results, proposals, run_date)
    proposals += retired_contacts(proposals, accounts, contacts, matched_ids)
    proposals += consistency.check(accounts, contacts, _website_ids(proposals, matched_ids), run_date)
    return proposals, {"locations": len(locations), "accounts": len(accounts), "clean_matches": clean,
                       "proposals": sum(p["kind"] != "finding" for p in proposals),
                       "website_proposals": sum(p["kind"] not in ("finding", "crm-data") for p in proposals),
                       "crm_data_proposals": sum(p["kind"] == "crm-data" for p in proposals),
                       "findings": sum(p["kind"] == "finding" for p in proposals), "results": results}
