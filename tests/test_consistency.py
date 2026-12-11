"""The CRM checked against itself (maplecrest/consistency.py): after the website checks, never against them,
and never in a loop. Offline: an in-memory CRM."""
import copy
import json
from pathlib import Path

import pytest

from maplecrest import apply, classify, consistency, scraper
from maplecrest.fake_crm import FakeCRM
from maplecrest.store import Store

SNAP = Path(__file__).resolve().parent / "data" / "baseline_saved"
DATE = "2026-12-06"
AUTUMN_HILL = "00179S622YQP4LHW3V"


@pytest.fixture(scope="module")
def locations():
    return scraper.load_snapshot(SNAP)


@pytest.fixture
def accounts():
    return json.loads((SNAP / "crm" / "accounts_list.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def contacts():
    return json.loads((SNAP / "crm" / "contacts_list.json").read_text(encoding="utf-8"))


def from_crm_data(ps):
    return [p for p in ps if p["kind"] in ("crm-data", "finding")]


def _acct(i, **kw):
    return {"account_id": i, "name": f"Test {i}", "parent_id": "", "parent_name": "", "billing_street": f"{i[-3:]} Test St",
            "billing_city": "Nowhere", "billing_state": "OH", "billing_zip": "43000", "care_type": "Assisted Living",
            "status": "Active", "phone": "(555) 555-0100", "lifetime_revenue": 0, "outstanding_ar": 0,
            "duplicate_of_account": "", "chow_current_account": "", "note": "", **kw}


def test_saved_crm_findings(locations, accounts, contacts):
    """The saved CRM: 30 proposals from the website's pages and footer, 9 more adding the website's administrator;
    3 from the CRM's own data; 2 findings a person settles: the shared email, and Flo Fenwick still active on Sandusky,
    which changes owner."""
    ps, stats = classify.classify(locations, accounts, DATE, contacts)
    assert (stats["website_proposals"], stats["crm_data_proposals"], stats["findings"]) == (39, 3, 2)
    crm_own = sorted((p["kind"], p["evidence"]["check"]) for p in from_crm_data(ps))
    assert crm_own == [("crm-data", "contact_on_inactive"), ("crm-data", "contact_on_inactive"),
                       ("crm-data", "inactive_with_ar"), ("finding", "contact_on_retired"), ("finding", "contact_shared_email")]
    retired = [p for p in ps if p["evidence"].get("check") == "contact_on_retired"]
    assert [p["key"] for p in retired] == ["finding:retired-contact:0030N27V9KKPR03EGT"]
    assert retired[0]["evidence"]["rules"] == ["retired_contacts"] and "Flo Fenwick" in retired[0]["title"]
    hh = next(p for p in ps if p["key"] == f"crm:{AUTUMN_HILL}:needs-review")
    assert hh["operations"][0]["set"] == {"status": "Needs Review"} and "outstanding accounts receivable" in hh["operations"][0]["note"]
    admins = [p for p in ps if p["kind"] == "contacts"]
    assert len(admins) == 9 and sum(any(o["op"] == "update_contact" for o in p["operations"]) for p in admins) == 4
    embedded = [p for p in ps if p["kind"] in ("create", "chow") and any(o["op"] == "create_contact" for o in p["operations"])]
    assert len(embedded) == 6 and all(o["account_id"] == "$new" for p in embedded for o in p["operations"] if o["op"] == "create_contact")
    owosso = next(p for p in ps if p["key"] == "location:maplecrest-of-owosso")
    tricia = next(c["contact_id"] for c in contacts if c["name"] == "Tia Quill")
    assert any(o["op"] == "update_contact" and o["contact_id"] == tricia for o in owosso["operations"])   # moves with the duplicate


def test_website_wins_crm_data_checks_never_touch_its_accounts(locations, accounts, contacts):
    ps, _ = classify.classify(locations, accounts, DATE, contacts)
    website_ids = classify._website_ids([p for p in ps if not p["kind"] in ("crm-data", "finding")], set())
    for p in from_crm_data(ps):
        if p["kind"] == "crm-data":
            assert not {o["account_id"] for o in p["operations"]} & website_ids


def test_chain_is_pointed_at_its_end_and_settles(accounts):
    accts = accounts + [_acct("001TESTA00000000A1", duplicate_of_account="001TESTB00000000B1", status="Inactive"),
                        _acct("001TESTB00000000B1", duplicate_of_account="001TESTC00000000C1", status="Inactive"),
                        _acct("001TESTC00000000C1")]
    items = consistency.check(accts, None, set(), DATE)
    prop = next(p for p in items if p["key"] == "crm:001TESTA00000000A1:duplicate_of_account:chain")
    assert prop["operations"][0]["set"] == {"duplicate_of_account": "001TESTC00000000C1"}
    crm, store = FakeCRM(accts), Store(":memory:")
    store.upsert_proposals([prop], run_id=1)
    apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    again = consistency.check(list(crm.accounts.values()), None, set(), "2026-12-07")
    assert not [p for p in again if p["key"].endswith("chain") and "001TESTA" in p["key"]]     # settled, nothing new


@pytest.mark.parametrize("links", [
    {"001TESTA00000000A1": "001TESTA00000000A1"},                                               # points at itself
    {"001TESTA00000000A1": "001TESTB00000000B1", "001TESTB00000000B1": "001TESTA00000000A1"},   # two in a circle
])
def test_circle_of_links_is_reported_not_followed(links):
    accts = [_acct(i, duplicate_of_account=t, status="Inactive") for i, t in links.items()]
    items = consistency.check(accts, None, set(), DATE)       # returns: the chain is never followed forever
    assert {p["evidence"]["check"] for p in items} == {"link_cycle"}
    assert all(p["operations"][0]["set"] == {"status": "Needs Review"} for p in items) and len(items) == len(links)


def test_link_to_missing_account_is_a_finding():
    items = consistency.check([_acct("001TESTA00000000A1", chow_current_account="001GONE0000000000X")], None, set(), DATE)
    assert [p["evidence"]["check"] for p in items] == ["link_missing"]
    assert items[0]["key"] == "crm:001TESTA00000000A1:needs-review"


def test_active_duplicate_is_made_inactive_and_settles():
    accts = [_acct("001TESTA00000000A1", duplicate_of_account="001TESTC00000000C1"), _acct("001TESTC00000000C1")]
    items = consistency.check(accts, None, set(), DATE)
    assert [p["operations"][0]["set"] for p in items] == [{"status": "Inactive"}]
    crm, store = FakeCRM(accts), Store(":memory:")
    store.upsert_proposals(items, run_id=1)
    apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    assert consistency.check(list(crm.accounts.values()), None, set(), DATE) == []


def test_an_account_the_sync_already_settled_is_not_judged_again():
    a = _acct("001TESTA00000000A1", status="Inactive", outstanding_ar=500, note="[maplecrest-sync 2026-12-06] Closed: sold")
    assert consistency.check([a], None, set(), DATE) == []
    a["note"] = ""
    assert [p["evidence"]["check"] for p in consistency.check([a], None, set(), DATE)] == ["inactive_with_ar"]


def test_needs_review_lists_every_reason_in_one_proposal_and_settles():
    a = _acct("001TESTA00000000A1", status="Inactive", outstanding_ar=500, billing_state="CO", billing_zip="43000")
    items = consistency.check([a], None, set(), DATE)
    assert len(items) == 1 and sorted(items[0]["evidence"]["checks"]) == ["inactive_with_ar", "zip_state"]
    crm, store = FakeCRM([a]), Store(":memory:")
    store.upsert_proposals(items, run_id=1)
    apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    assert crm.accounts[a["account_id"]]["status"] == "Needs Review"
    assert consistency.check(list(crm.accounts.values()), None, set(), "2026-12-07") == []    # flagged: not again


def test_findings_write_nothing_and_cannot_be_approved():
    cs = [{"contact_id": "003A", "account_id": "001TESTA00000000A1", "name": "Ann", "title": "", "email": "x@y.com", "is_active": True},
          {"contact_id": "003B", "account_id": "001TESTA00000000A1", "name": "Bo", "title": "", "email": "x@y.com", "is_active": True}]
    a = _acct("001TESTA00000000A1")
    items = consistency.check([a], cs, set(), DATE)
    assert [p["kind"] for p in items] == ["finding"]
    store, crm = Store(":memory:"), FakeCRM([a], contacts=copy.deepcopy(cs))
    store.upsert_proposals(items, run_id=1)
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    assert crm.accounts[a["account_id"]] == a


def test_shared_email_choice_becomes_a_proposal_that_settles():
    from maplecrest import resolve
    cs = [{"contact_id": "003A", "account_id": "001TESTA00000000A1", "name": "Ann", "title": "", "email": "x@y.com", "is_active": True},
          {"contact_id": "003B", "account_id": "001TESTA00000000A1", "name": "Bo", "title": "", "email": "X@y.com", "is_active": True}]
    a = _acct("001TESTA00000000A1")
    crm, store = FakeCRM([a], contacts=copy.deepcopy(cs)), Store(":memory:")
    store.upsert_proposals(consistency.check([a], cs, set(), DATE), run_id=1)
    finding = store.list("pending")[0]
    with pytest.raises(resolve.InvalidResolution):
        resolve.keep_email(finding, "003NONE", cs)
    pid, _ = store.add_resolution(resolve.keep_email(finding, "003A", cs))
    assert store.get(finding["id"])["status"] == "superseded"
    new, _ = store.upsert_proposals(consistency.check([a], cs, set(), DATE), run_id=2)     # while the choice is open
    assert new == 0 and store.get(finding["id"])["status"] == "superseded" and store.get(pid)["status"] == "pending"
    apply.apply_proposal(store, crm, pid)
    assert crm.get_contact("003B")["email"] == "" and crm.get_contact("003A")["email"] == "x@y.com"
    assert consistency.check([a], crm.list_contacts(), set(), "2026-12-07") == []


def test_dismissed_finding_does_not_come_back():
    cs = [{"contact_id": "003A", "account_id": "001TESTA00000000A1", "name": "Ann", "title": "", "email": "x@y.com", "is_active": True},
          {"contact_id": "003B", "account_id": "001TESTA00000000A1", "name": "Bo", "title": "", "email": "x@y.com", "is_active": True}]
    a = _acct("001TESTA00000000A1")
    store = Store(":memory:")
    store.upsert_proposals(consistency.check([a], cs, set(), DATE), run_id=1)
    store.set_status(store.list("pending")[0]["id"], "rejected")
    new, _ = store.upsert_proposals(consistency.check([a], cs, set(), "2026-12-07"), run_id=2)
    assert new == 0


def test_formats_are_rewritten_and_zip_checked_against_state():
    a = _acct("001TESTA00000000A1", phone="555.555.0100", billing_zip="43000-1234", billing_state="ohio")
    items = consistency.check([a], None, set(), DATE)
    assert [p["operations"][0]["set"] for p in items] == [{"phone": "(555) 555-0100", "billing_zip": "43000", "billing_state": "OH"}]
    crm, store = FakeCRM([a]), Store(":memory:")
    store.upsert_proposals(items, run_id=1)
    apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    assert consistency.check(list(crm.accounts.values()), None, set(), "2026-12-07") == []


def test_inactive_account_at_a_website_address_is_matched_and_reactivated(locations, accounts):
    accts = copy.deepcopy(accounts)
    target = next(a for a in accts if a["name"] == "Maplecrest of Meadville")
    target["status"] = "Inactive"
    ps, _ = classify.classify(locations, accts, DATE)
    p = next(p for p in ps if p["key"] == "location:maplecrest-of-meadville")
    assert p["kind"] != "create"
    assert any(o["op"] == "update" and o["account_id"] == target["account_id"] and o["set"].get("status") == "Active"
               for o in p["operations"])


def test_every_fix_settles_on_a_messy_crm(locations, accounts, contacts):
    """Website proposals and proposals from the CRM's own data all applied: the next run adds nothing new (no loop between them)."""
    accts = copy.deepcopy(accounts) + [
        _acct("001TESTA00000000A1", duplicate_of_account="001TESTB00000000B1"),
        _acct("001TESTB00000000B1", duplicate_of_account="001TESTC00000000C1", status="Inactive"),
        _acct("001TESTC00000000C1", chow_current_account="001TESTD00000000D1"),
        _acct("001TESTD00000000D1", duplicate_of_account="001TESTE00000000E1", status="Inactive"),
        _acct("001TESTE00000000E1")]
    first, _ = classify.classify(locations, accts, DATE, contacts)
    crm, store = FakeCRM(accts, contacts=copy.deepcopy(contacts)), Store(":memory:")
    store.upsert_proposals(first, run_id=1)
    for p in store.list("pending"):
        if p["kind"] != "finding":
            apply.apply_proposal(store, crm, p["id"])
    assert not store.list("error")
    again, _ = classify.classify(locations, list(crm.accounts.values()), "2026-12-07", crm.list_contacts())
    # only what a person still has to settle is left (the shared email); every write settled its own check
    assert [p["key"] for p in again] == [p["key"] for p in first if p["kind"] == "finding"]
    new, _ = store.upsert_proposals(again, run_id=2)
    assert new == 0


# ---- what the website says beyond each community's page ----
def test_website_statements_are_read():
    assert scraper.load_snapshot(SNAP).facts == {
        "stated_count": 35, "states_served": ["IN", "MI", "OH", "PA"],
        "corporate_office": {"billing_street": "400 Maplecrest Way", "billing_city": "Columbus", "billing_state": "OH"}}


def test_fewer_communities_than_stated_is_a_finding(locations, accounts):
    fewer = scraper.Locations(list(locations)[1:], locations.facts)
    ps, _ = classify.classify(fewer, accounts, DATE)
    assert [p["title"] for p in ps if p["evidence"].get("check") == "site_count"] == ["The website says 35 communities; 34 were found"]
    ps, _ = classify.classify(locations, accounts, DATE)
    assert not [p for p in ps if p["evidence"].get("check") == "site_count"]


def test_community_outside_the_states_served_is_a_finding(locations, accounts):
    moved = scraper.Locations([copy.copy(l) for l in locations], locations.facts)
    moved[0].state = "CO"
    ps, _ = classify.classify(moved, accounts, DATE)
    assert [p["evidence"]["check"] for p in ps if p["key"] == f"finding:site-state:{moved[0].slug}"] == ["site_state"]


def test_parent_address_from_the_footer_is_proposed_then_settles(locations, accounts):
    ps, _ = classify.classify(locations, accounts, DATE)
    p = next(p for p in ps if p["key"].startswith("parent:"))
    assert p["operations"][0]["set"] == {"billing_street": "400 Maplecrest Way", "billing_city": "Columbus", "billing_state": "OH"}
    crm, store = FakeCRM(accounts), Store(":memory:")
    store.upsert_proposals([p], run_id=1)
    apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    again, _ = classify.classify(locations, list(crm.accounts.values()), "2026-12-07")
    assert not [q for q in again if q["key"].startswith("parent:")]


def test_administrator_is_match_evidence_and_a_mismatch_is_proposed(locations, accounts, contacts):
    ps, stats = classify.classify(locations, accounts, DATE, contacts)
    reasons = [r for x in stats["results"] for a in x["accounts"] for r in a["reasons"]]
    assert sum("(website) is a contact on this account" in r for r in reasons) == 20
    lima = next(p for p in ps if p["key"] == "admin:maplecrest-crossings-of-lima")
    assert "Tia Whitlock" in lima["title"] and "Nate Nash" in lima["title"]
    new, old = lima["operations"]
    assert new["op"] == "create_contact" and new["fields"]["name"] == "Tia Whitlock" and new["fields"]["title"] == "Administrator"
    assert old["op"] == "update_contact" and old["set"] == {"is_active": False}


def test_two_findings_on_one_account_are_kept_apart():
    a = _acct("001TESTA00000000A1", status="Inactive", outstanding_ar=500)
    contacts = [{"contact_id": "003A", "account_id": a["account_id"], "name": "Ann", "title": "Administrator", "email": "ann@x.com", "is_active": True},
                {"contact_id": "003B", "account_id": a["account_id"], "name": "Bo", "title": "Administrator", "email": "bad", "is_active": False}]
    items = consistency.check([a], contacts, set(), DATE)
    assert len({p["fingerprint"] for p in items}) == len(items) == 3     # owed money, active contact, bad email


def test_operator_email_on_an_outside_account_is_a_finding(accounts, contacts):
    config_ids = classify.config.use_accounts(accounts)
    outside = next(a for a in accounts if a["name"] == "Autumn Hill Estates")
    c = {"contact_id": "003TEST", "account_id": outside["account_id"], "name": "Pat Doe", "title": "Administrator",
         "email": "pdoe@maplecrestliving.example", "is_active": False}
    items = consistency.check(accounts, contacts + [c], set(), DATE)
    hh = next(p for p in items if p["key"] == f"crm:{outside['account_id']}:needs-review")
    assert "contact_operator_email" in hh["evidence"]["checks"]
    assert config_ids


def _admin_case(locations, accounts, contacts):
    """A community whose website administrator is a contact of its only matched account."""
    _, stats = classify.classify(locations, accounts, DATE, contacts)
    for r in stats["results"]:
        loc = next((l for l in locations if l.slug == r["slug"]), None)
        if loc and loc.administrator and len(r["accounts"]) == 1 and r["outcome"] == "match":
            aid = r["accounts"][0]["account_id"]
            c = next((c for c in contacts if c["account_id"] == aid and classify._same_person(c["name"], loc.administrator)), None)
            if c:
                return loc, aid, c
    raise AssertionError("no clean match with its administrator")


def test_administrator_inactive_or_with_another_title_is_fixed_and_an_extra_one_deactivated(locations, accounts, contacts):
    loc, aid, c = _admin_case(locations, accounts, contacts)
    changed = [dict(x) for x in contacts]
    me = next(x for x in changed if x["contact_id"] == c["contact_id"])
    me.update(is_active=False, title="Director of Nursing")                              # 20t + 20u
    extra = {"contact_id": "003EXTRAADMIN00001", "account_id": aid, "name": "Someone Else", "title": "Administrator",
             "email": "", "phone": "", "is_active": True}                                   # 20s
    ps, _ = classify.classify(locations, accounts, DATE, changed + [extra])
    p = next(p for p in ps if p["key"] == f"admin:{loc.slug}")
    assert [(o["contact_id"], o["set"]) for o in p["operations"]] == [
        (c["contact_id"], {"is_active": True, "title": "Administrator"}), ("003EXTRAADMIN00001", {"is_active": False})]
    assert "reactivate" in p["title"] and "deactivate extra administrator Someone Else" in p["title"]
    ps, _ = classify.classify(locations, accounts, DATE, contacts + [extra])            # only the extra one
    p = next(p for p in ps if p["key"] == f"admin:{loc.slug}")
    assert [(o["contact_id"], o["set"]) for o in p["operations"]] == [("003EXTRAADMIN00001", {"is_active": False})]


def test_administrator_on_one_other_account_is_moved_and_on_several_is_a_finding(locations, accounts, contacts):
    loc, aid, c = _admin_case(locations, accounts, contacts)
    other = next(a for a in accounts if a["account_id"] != aid and a.get("parent_id") and a.get("status") == "Active")
    moved = [dict(x, account_id=other["account_id"]) if x["contact_id"] == c["contact_id"] else x for x in contacts]
    ps, _ = classify.classify(locations, accounts, DATE, moved)
    p = next(p for p in ps if p["key"] == f"admin:{loc.slug}")
    assert p["operations"][0]["op"] == "update_contact" and p["operations"][0]["contact_id"] == c["contact_id"]
    assert p["operations"][0]["set"]["account_id"] == aid and not any(o["op"] == "create_contact" for o in p["operations"])
    twice = moved + [dict(c, contact_id="003SAMENAME0000001", account_id=other["account_id"])]
    twice[-1]["account_id"] = next(a["account_id"] for a in accounts if a["account_id"] not in (aid, other["account_id"]))
    ps, _ = classify.classify(locations, accounts, DATE, twice)
    assert not any(p["key"] == f"admin:{loc.slug}" for p in ps)
    f = next(p for p in ps if p["key"] == f"finding:admin-elsewhere:{loc.slug}")
    assert f["kind"] == "finding" and f["evidence"]["check"] == "admin_elsewhere"


def test_contact_on_a_retired_account_stays_a_finding_after_the_change(locations, accounts, contacts):
    """Once the change of ownership is written, the same finding (same fingerprint) is reported, so a dismissal
    holds; an inactive contact is never reported."""
    before, _ = classify.classify(locations, accounts, DATE, contacts)
    after_accounts = [dict(a, chow_current_account="00136B6RQBHMMGR0JS") if a["account_id"] == "001D1XD4Z4GS3JFT0K" else a
                      for a in accounts]
    after, _ = classify.classify(locations, after_accounts, DATE, contacts)
    key = "finding:retired-contact:0030N27V9KKPR03EGT"
    f1, f2 = (next(p for p in ps if p["key"] == key) for ps in (before, after))
    assert f1["fingerprint"] == f2["fingerprint"] and "changed owner" in f2["summary"][0]
    quiet = [dict(c, is_active=False) if c["contact_id"] == "0030N27V9KKPR03EGT" else c for c in contacts]
    assert not any(p["key"] == key for p in classify.classify(locations, after_accounts, DATE, quiet)[0])


def test_contact_on_the_old_account_of_a_change_of_ownership_to_maplecrest_is_a_finding(locations, accounts, contacts):
    """Tiffin changes owner to Maplecrest: a contact on its old account is not moved; a finding says so."""
    tiffin_old = "001DQCYEC4YZ2VJRFB"
    staff = {"contact_id": "003TIFFINSTAFF0001", "account_id": tiffin_old, "name": "Lee Park", "title": "Director of Nursing",
             "email": "", "phone": "", "is_active": True}
    ps, _ = classify.classify(locations, accounts, DATE, contacts + [staff])
    chow = next(p for p in ps if p["key"] == "location:maplecrest-of-tiffin")
    assert not any(o.get("contact_id") == "003TIFFINSTAFF0001" for o in chow["operations"])      # nothing moves
    f = next(p for p in ps if p["key"] == "finding:retired-contact:003TIFFINSTAFF0001")
    assert "not on the new Maplecrest account" in f["title"] and "change of ownership to Maplecrest" in f["summary"][0]
