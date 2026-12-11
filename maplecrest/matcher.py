"""Link website locations to customer relationship management (CRM) accounts.

Address beats name: a name-based match only counts when the state and the zip or street number agree.
"""
from . import config
from .normalize import name_similarity, norm_street, street_number, zip5


def is_parent_account(a, parent_ids):
    return a["account_id"] in parent_ids or a["name"].endswith("(Parent Account)")


def is_resolved(a):
    """Already handled: a duplicate loser, a change of ownership (CHOW) old account, or Inactive."""
    return bool(a.get("duplicate_of_account")) or bool(a.get("chow_current_account")) or a.get("status") == "Inactive"


def is_linked(a):
    """Settled by a link: a duplicate loser or a change of ownership (CHOW) old account."""
    return bool(a.get("duplicate_of_account")) or bool(a.get("chow_current_account"))


def facility_pool(accounts):
    """Facilities that can match a website community. An Inactive account without a link is included: if the
    website lists its address, it is reactivated rather than duplicated by a new account."""
    parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")}
    return [a for a in accounts if not is_parent_account(a, parent_ids) and not is_linked(a)]


def same_address(a, street, city, state, zip_):
    num = street_number(street)
    if not num or num != street_number(a["billing_street"]):
        return False
    if norm_street(a["billing_street"]) != norm_street(street):
        return False
    if (a.get("billing_state") or "").upper() != state.upper():
        return False
    return zip5(a["billing_zip"]) == zip5(zip_) or (a.get("billing_city") or "").lower() == city.lower()


def match_reasons(loc, a):
    """Return a list of human-readable reasons if `a` matches location `loc`, else []."""
    reasons = []
    if same_address(a, loc.street, loc.city, loc.state, loc.zip):
        reasons.append(f"address match: '{a['billing_street']}, {a['billing_city']} {a['billing_zip']}' = '{loc.street}, {loc.city} {loc.zip}'")
        if zip5(a["billing_zip"]) != zip5(loc.zip):
            reasons.append(f"zip differs (CRM {a['billing_zip']} vs website {loc.zip}); street, city and state agree")
    sim = name_similarity(a["name"], loc.name)
    if not reasons:
        state_ok = (a.get("billing_state") or "").upper() == loc.state.upper()
        anchor = zip5(a["billing_zip"]) == zip5(loc.zip) or (
            street_number(a["billing_street"]) and street_number(a["billing_street"]) == street_number(loc.street))
        if sim >= config.NAME_MATCH_THRESHOLD and state_ok and anchor:
            reasons.append(f"name match ({sim:.0%}) with same state and zip/street number; CRM street '{a['billing_street']}'")
    elif sim >= config.NAME_MATCH_THRESHOLD:
        reasons.append(f"name similarity {sim:.0%}")
    return reasons


def match_location(loc, pool):
    out = []
    for a in pool:
        r = match_reasons(loc, a)
        if r:
            out.append((a, r))
    return out


def near_misses(loc, accounts, limit=3):
    """Accounts that look similar but were NOT matched (shown to the reviewer as evidence)."""
    scored = []
    for a in accounts:
        if a.get("billing_street") and not match_reasons(loc, a):
            sim = name_similarity(a["name"], loc.name)
            same_city = (a.get("billing_city") or "").lower() == loc.city.lower()
            if sim >= 0.6 or same_city:
                scored.append((sim + (0.2 if same_city else 0), a))
    scored.sort(key=lambda x: -x[0])
    return [a for _, a in scored[:limit]]
