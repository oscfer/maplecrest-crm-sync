"""The CRM's own data, checked after everything the website can settle.

Order of priority: the website checks come first and win. These checks never look at an account the website
checks matched or proposed a change for, so the two can never pull an account in opposite directions.

What comes out (kind "crm-data" unless said otherwise):
  * a change the data proves, written only if approved: a duplicate still Active becomes Inactive; a link is
    pointed at the end of its chain; a phone, 9-digit zip or state name is rewritten in the CRM's format; a
    contact on a duplicate moves to the surviving account; an active contact on an Inactive account is
    deactivated;
  * Needs Review, one proposal per account listing every reason in its note, when the data shows a problem but
    not its answer: a broken or circular link, a parent problem, Inactive with money owed, two accounts at one
    address, outside the operator's states, a zip of another state, a format that cannot be rewritten, an
    operator email on an outside account;
  * a finding (kind "finding", writes nothing) only where no write can be built: a contact on an account that
    does not exist, a malformed email, and an email shared by different people (a person picks who keeps it in
    the app; that choice becomes a proposal).

No loops:
  * one pass per run; links are followed with a visited set, so a cycle is reported, never followed forever;
  * every proposal makes its own check pass once applied (the end of a chain is not a link; Inactive is what
    the check wants);
  * a proposal writes only the field its check reads, so it cannot trigger another check;
  * an account already at Needs Review is not flagged again;
  * decided items are never proposed again (fingerprints), so a person's Reject is final.
Pure: nothing here talks to the network.
"""
import re
from collections import defaultdict

from . import config, schema, site, zipstate
from .normalize import norm_street, us_phone, zip5

LINKS = ("duplicate_of_account", "chow_current_account")
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")


def _tagged(a):
    """True when this sync (or a person through it) already wrote to the account."""
    return f"[{config.NOTE_TAG} " in (a.get("note") or "")


def _end_of_chain(start_id, ids):
    """Follow duplicate / change of ownership links from start_id. Returns (end_id, path, problem):
    problem is 'cycle' or 'missing' when the chain cannot be followed to an account with no link."""
    path, seen, cur = [], set(), start_id
    while True:
        if cur in seen:
            return None, path, "cycle"
        seen.add(cur)
        path.append(cur)
        a = ids.get(cur)
        if a is None:
            return None, path, "missing"
        nxt = a.get("duplicate_of_account") or a.get("chow_current_account")
        if not nxt:
            return cur, path, None
        cur = nxt


def _view(a):
    keys = ("account_id", "name", "parent_name", "billing_street", "billing_city", "billing_state", "billing_zip",
            "status", "lifetime_revenue", "outstanding_ar", "duplicate_of_account", "chow_current_account", "note")
    return {k: a.get(k) for k in keys}


def _item(key, kind, title, ops, summary, evidence, check, rules_used):
    """rules_used: the keys of maplecrest/rules.py RULES that decided this item, recorded here where they apply."""
    from .classify import fingerprint
    return {"key": key, "kind": kind, "title": title, "operations": ops, "summary": summary, "warnings": [],
            "evidence": {**evidence, "check": check, "rules": list(rules_used)}, "fingerprint": fingerprint(ops)}


def _finding(key, account_id, check, title, summary, evidence, contact_id=None, subject=None, source="crm"):
    """source: "crm" (the CRM's own data) or "website" (what the website says)."""
    op = {"op": "finding", "account_id": account_id, "check": check}
    if contact_id:
        op["contact_id"] = contact_id
    if subject:
        op["subject"] = subject
    rules_used = ["site_statements"] if source == "website" else ["crm_after_website", "finding"]
    return _item(key, "finding", title, [op], summary, {**evidence, "source": source}, check, rules_used)


def _needs_review(a, reasons, run_date):
    """One proposal per account: Needs Review, with every reason in the note (the standard way to mark doubt).
    One per account, so two flags never fight over the same status."""
    from .classify import note_line
    i = a["account_id"]
    checks = [c for c, _ in reasons]
    text = "; ".join(t for _, t in reasons)
    return _item(f"crm:{i}:needs-review", "crm-data", f"{a['name']}: Needs Review ({len(reasons)} problem{'s' if len(reasons) > 1 else ''})",
                 [{"op": "update", "account_id": i, "set": {"status": "Needs Review"}, "before": {"status": a.get("status")},
                   "note": note_line(run_date, "Needs Review: " + text)}],
                 [t for _, t in reasons] + ["The right correction is not in the data, so the account is flagged for a person "
                                            "(Needs Review, the standard way to mark doubt) and the reasons go in its note."],
                 {"account": _view(a), "checks": checks}, checks[0], ["crm_after_website", "crm_needs_review"])


def _format_fixes(a):
    """Values in a format the CRM's own records do not use, rewritten when the right form is certain.
    Returns (set, before, problems that cannot be rewritten)."""
    set_, problems = {}, []
    ph = a.get("phone") or ""
    if ph and not schema.PHONE_RE.match(ph):
        fixed = us_phone(ph)
        if fixed:
            set_["phone"] = fixed
        else:
            problems.append(f"phone '{ph}' is not a 10-digit number")
    z = a.get("billing_zip") or ""
    if z and not schema.ZIP_RE.match(z):
        if re.fullmatch(r"\d{5}-?\d{4}", z):
            set_["billing_zip"] = z[:5]
        else:
            problems.append(f"zip '{z}' is not 5 digits")
    st = a.get("billing_state") or ""
    if st and not schema.STATE_RE.match(st):
        code = st.upper() if re.fullmatch(r"[A-Za-z]{2}", st.strip()) else site.STATE_CODES.get(st.strip().title())
        if code:
            set_["billing_state"] = code
        else:
            problems.append(f"state '{st}' is not a state")
    return set_, {k: a.get(k) for k in set_}, problems


def check(accounts, contacts, website_ids, run_date):
    """Proposals (and the few findings no proposal can settle) for every account the website checks left alone
    (website_ids: accounts they matched, flagged or proposed to change). contacts may be None (not read):
    contact checks are then skipped."""
    from .classify import note_line
    ids = {a["account_id"]: a for a in accounts}
    out = []
    flags = defaultdict(list)      # account id -> [(check, reason)] -> one Needs Review proposal each

    def flag(a, check_name, reason):
        if a["account_id"] not in website_ids and a.get("status") != "Needs Review":
            flags[a["account_id"]].append((check_name, reason))

    for a in sorted(accounts, key=lambda a: a["account_id"]):
        i, name = a["account_id"], a["name"]
        if i in website_ids:
            continue
        ev = {"account": _view(a)}

        # 1. links: each one must lead, through its chain, to an account that exists and is not itself linked
        for k in LINKS:
            target = a.get(k)
            if not target:
                continue
            end, path, problem = _end_of_chain(target, ids)
            label = "duplicate" if k == "duplicate_of_account" else "change of ownership"
            chain = " -> ".join([i] + path)
            if problem == "missing":
                flag(a, "link_missing", f"{k} points to {path[-1]}, which does not exist (chain {chain})")
            elif problem == "cycle":
                flag(a, "link_cycle", f"{label} links go round in a circle ({chain} -> ...)")
            elif end != target and end != i:
                ev2 = {**ev, "chain": [_view(ids[x]) for x in path]}
                out.append(_item(f"crm:{i}:{k}:chain", "crm-data", f"{name}: point the {label} link at the end of its chain",
                                 [{"op": "update", "account_id": i, "set": {k: end}, "before": {k: target},
                                   "note": note_line(run_date, f"{k} {target} -> {end}: {target} itself points further (chain {chain})")}],
                                 [f"{k} points at {target}, which itself points further: {chain}. Pointing straight at the end "
                                  f"({end}, '{ids[end]['name']}') is what the link means, and the chain cannot grow."],
                                 ev2, "link_chain", ["crm_after_website", "crm_data_proposal"]))
            elif ids.get(end, {}).get("status") == "Inactive" and k == "chow_current_account":
                flag(a, "link_inactive", f"the current owner's account {end} '{ids[end]['name']}' is Inactive")

        # 2. a duplicate must be Inactive (the standard operating procedure: duplicate_of_account on the losing copy, marked Inactive)
        if a.get("duplicate_of_account") and a.get("status") != "Inactive" and a["duplicate_of_account"] in ids:
            out.append(_item(f"crm:{i}:duplicate-active", "crm-data", f"{name}: duplicate still {a.get('status')}, mark Inactive",
                             [{"op": "update", "account_id": i, "set": {"status": "Inactive"}, "before": {"status": a.get("status")},
                               "note": note_line(run_date, f"Duplicate of {a['duplicate_of_account']} but still {a.get('status')}; marked Inactive")}],
                             [f"duplicate_of_account = {a['duplicate_of_account']}, status {a.get('status')}. The CRM's convention: "
                              "the losing copy is Inactive."], ev, "duplicate_active", ["crm_after_website", "crm_data_proposal"]))

        # 3. parent: must exist, not be Inactive, and not have a parent of its own
        p = a.get("parent_id")
        if p and p not in ids:
            flag(a, "parent_missing", f"parent_id {p} does not exist")
        elif p and ids[p].get("status") == "Inactive" and a.get("status") != "Inactive":
            flag(a, "parent_inactive", f"parent {p} '{ids[p]['name']}' is Inactive")
        elif p and ids[p].get("parent_id"):
            flag(a, "parent_nested", f"parent {p} '{ids[p]['name']}' is itself under {ids[p]['parent_id']}")

        # 4. closed but money still owed: Inactive with receivables and no link explaining where it went
        if (a.get("status") == "Inactive" and (a.get("outstanding_ar") or 0) > 0 and not any(a.get(k) for k in LINKS)
                and not _tagged(a)):
            flag(a, "inactive_with_ar", f"Inactive with ${a['outstanding_ar']:,} outstanding accounts receivable and no "
                                        "link saying where the facility went")

        # 5. formats the CRM's own records do not use: rewritten when certain, flagged when not
        set_, before, problems = _format_fixes(a)
        if set_:
            out.append(_item(f"crm:{i}:format", "crm-data", f"{name}: write " + ", ".join(set_) + " in the CRM's format",
                             [{"op": "update", "account_id": i, "set": set_, "before": before,
                               "note": note_line(run_date, "Format: " + "; ".join(f"{k} '{before[k]}' -> '{v}'" for k, v in set_.items()))}],
                             [f"{k}: '{before[k]}' becomes '{v}' (same value, the format every other record uses)." for k, v in set_.items()],
                             ev, "format", ["crm_after_website", "crm_data_proposal"]))
        for pr in problems:
            flag(a, "format_unfixable", pr)

        # 6. zip against state (standard zip prefix ranges)
        z, st = zip5(a.get("billing_zip")), (set_.get("billing_state") or a.get("billing_state") or "")
        if z and st and not zipstate.plausible(z, st):
            flag(a, "zip_state", f"zip {z} belongs to {zipstate.state_of_zip(z)}, but the state is {st}")

    # 7. several active accounts at one address that the website did not settle (may be one campus, or duplicates)
    groups = defaultdict(list)
    for a in accounts:
        if (a.get("billing_street") and a.get("status") not in ("Inactive", "Needs Review") and not any(a.get(k) for k in LINKS)
                and a["account_id"] not in website_ids):
            groups[(norm_street(a["billing_street"]), zip5(a.get("billing_zip")))].append(a)
    for (street, z), grp in sorted(groups.items()):
        if len(grp) > 1:
            names = "; ".join(f"{a['account_id']} '{a['name']}'" for a in grp)
            for a in grp:
                flag(a, "same_address", f"{len(grp)} active accounts at this address ({names}): one campus, or a duplicate")

    if contacts is not None:
        out += _contact_items(accounts, contacts, ids, website_ids, flag)
    for i, reasons in sorted(flags.items()):
        out.append(_needs_review(ids[i], reasons, run_date))
    return out


def _move_or_deactivate(c, a, ids, check_name, set_, title, why, rules_used):
    cv = {k: c.get(k) for k in ("contact_id", "name", "title", "email", "phone", "is_active", "account_id")}
    return _item(f"crm:contact:{c['contact_id']}:{check_name}", "crm-data", title,
                 [{"op": "update_contact", "contact_id": c["contact_id"], "account_id": a["account_id"], "set": set_,
                   "before": {k: c.get(k) for k in set_}}],
                 [why], {"contact": cv, "account": _view(a)}, check_name, rules_used)


def _contact_items(accounts, contacts, ids, website_ids, flag):
    out = []
    operator = {config.MAPLECREST_PARENT_ID} | set(config.ACQUIRED_PARENT_IDS)
    for c in sorted(contacts, key=lambda c: c["contact_id"]):
        a = ids.get(c.get("account_id"))
        cv = {k: c.get(k) for k in ("contact_id", "name", "title", "email", "phone", "is_active", "account_id")}
        if a is None:
            out.append(_finding(f"finding:contact:{c['contact_id']}:no-account", c.get("account_id"), "contact_no_account",
                                f"Contact {c['name']}: account does not exist",
                                [f"account_id {c.get('account_id')} does not exist, and nothing says which account is right."],
                                {"contact": cv}, c["contact_id"]))
            continue
        if a["account_id"] in website_ids and not a.get("duplicate_of_account"):
            continue
        if a.get("duplicate_of_account") and c.get("is_active"):
            end, _, problem = _end_of_chain(a["duplicate_of_account"], ids)
            if end:
                out.append(_move_or_deactivate(c, a, ids, "contact_on_duplicate", {"account_id": end},
                                               f"Move contact {c['name']} to the surviving account",
                                               f"{c['name']} ({c.get('title') or 'no title'}) is on {a['account_id']} '{a['name']}', a duplicate "
                                               f"of {a['duplicate_of_account']}. The surviving account is {end} '{ids[end]['name']}'.",
                                               ["crm_after_website", "contacts_follow"]))
        elif a.get("status") == "Inactive" and c.get("is_active"):
            out.append(_move_or_deactivate(c, a, ids, "contact_on_inactive", {"is_active": False},
                                           f"Deactivate contact {c['name']} (account is Inactive)",
                                           f"{c['name']} ({c.get('title') or 'no title'}) is active on {a['account_id']} '{a['name']}', "
                                           "which is Inactive. Reject if the person moved to another facility, and move them by hand.",
                                           ["crm_after_website", "contacts_follow"]))
        ph = c.get("phone") or ""
        if ph and not schema.PHONE_RE.match(ph) and us_phone(ph):
            out.append(_move_or_deactivate(c, a, ids, "contact_format", {"phone": us_phone(ph)},
                                           f"Contact {c['name']}: write the phone in the CRM's format",
                                           f"'{ph}' becomes '{us_phone(ph)}' (same number).", ["crm_after_website", "crm_data_proposal"]))
        if c.get("email") and not EMAIL.fullmatch(c["email"]):
            out.append(_finding(f"finding:contact:{c['contact_id']}:email", a["account_id"], "contact_bad_email",
                                f"Contact {c['name']}: email is not valid",
                                [f"'{c['email']}' is not an email address, and nothing says what it should be."],
                                {"contact": cv}, c["contact_id"]))
        if ((c.get("email") or "").lower().endswith("@" + site.EMAIL_DOMAIN) and a["account_id"] not in operator
                and a.get("parent_id") not in operator and not any(a.get(k) for k in LINKS)):
            flag(a, "contact_operator_email", f"contact {c['name']} has a {site.EMAIL_DOMAIN} email, but the account is not "
                                              "under the operator and matches no community on its website")
    by_email = defaultdict(list)
    for c in contacts:
        if c.get("email"):
            by_email[c["email"].strip().lower()].append(c)
    for email, cs in sorted(by_email.items()):
        if len({c["name"].strip().lower() for c in cs}) > 1:
            cs = sorted(cs, key=lambda c: c["contact_id"])
            who = "; ".join(f"{c['name']} ({c.get('title') or 'no title'}, {ids.get(c['account_id'], {}).get('name', c['account_id'])})" for c in cs)
            out.append(_finding(f"finding:email:{email}", cs[0]["account_id"], "contact_shared_email",
                                f"{len(cs)} different people share {email}",
                                [f"{who}. One email belongs to one person. Choose who keeps it on this page; the "
                                 "others' email is cleared, as a proposal to approve."],
                                {"contacts": [{k: c.get(k) for k in ("contact_id", "name", "title", "email", "account_id")} for c in cs]},
                                cs[0]["contact_id"], subject=email))
    return out
