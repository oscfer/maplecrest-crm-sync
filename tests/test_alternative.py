"""Reject with an alternative: the person's choice becomes a new proposal that writes what they
chose and goes through the same checks. Offline: the saved copy and an in-memory CRM, or the local API copy."""
import json
from pathlib import Path

import pytest

from maplecrest import alternative, apply, classify, config, scraper, sop
from maplecrest.fake_crm import FakeCRM
from maplecrest.store import Store

SNAP = Path(__file__).resolve().parent / "data" / "baseline_saved"
DATE = "2026-12-06"


@pytest.fixture(scope="module")
def data():
    locations = scraper.load_snapshot(SNAP)
    accounts = json.loads((SNAP / "crm" / "accounts_list.json").read_text(encoding="utf-8"))
    contacts = json.loads((SNAP / "crm" / "contacts_list.json").read_text(encoding="utf-8"))
    return locations, accounts, contacts


@pytest.fixture
def store(tmp_path, data):
    locations, accounts, contacts = data
    s = Store(tmp_path / "a.db")
    s.upsert_proposals(classify.classify(locations, accounts, DATE, contacts)[0], run_id=1)
    return s


def _p(store, key):
    return next(p for p in store.list("pending") if p["key"] == key)


def _writes(p):
    return [(o["op"], o.get("account_id"), o.get("set") or o.get("fields")) for o in p["operations"]]


def test_a_reason_is_required_and_a_choice_must_change_something(store, data):
    p = _p(store, "location:maplecrest-of-defiance")
    with pytest.raises(alternative.InvalidAlternative, match="why"):
        alternative.build(p, {}, data[1], DATE, "")
    with pytest.raises(alternative.InvalidAlternative, match="same as the proposal"):
        alternative.build(p, {}, data[1], DATE, "looks fine")
    only = {("001C4919CNJ5LMBPHL", "phone"): None}                       # untick the only field: nothing to write
    with pytest.raises(alternative.InvalidAlternative, match="writes nothing"):
        alternative.build(p, {"fields": only}, data[1], DATE, "keep the old phone")
    with pytest.raises(alternative.InvalidAlternative, match="phone"):
        alternative.build(p, {"fields": {("001C4919CNJ5LMBPHL", "phone"): "555"}}, data[1], DATE, "typo")


def test_another_value_for_a_field(store, data):
    p = _p(store, "location:maplecrest-of-defiance")
    new = alternative.build(p, {"fields": {("001C4919CNJ5LMBPHL", "phone"): "(419) 555-0100"}}, data[1], DATE, "called them")
    assert new["key"] == "resolve:alt:location:maplecrest-of-defiance" and new["title"].startswith("Alternative: ")
    assert _writes(new) == [("update", "001C4919CNJ5LMBPHL", {"phone": "(419) 555-0100"})]
    assert new["evidence"]["alternative_to"] == p["id"] and "alternative" in new["evidence"]["rules"]
    assert "called them" in new["summary"][0]


def test_another_survivor_for_duplicates(store, data):
    p = _p(store, "location:maplecrest-of-owosso")
    proposed = p["evidence"]["survivor"]["account_id"]
    other = next(m["account"]["account_id"] for m in p["evidence"]["matches"] if m["account"]["account_id"] != proposed)
    new = alternative.build(p, {"survivor": other}, data[1], DATE, "the other one is the billing record")
    dup = [o for o in new["operations"] if o["op"] == "update" and "duplicate_of_account" in o["set"]]
    assert [(o["account_id"], o["set"]["duplicate_of_account"]) for o in dup] == [(proposed, other)]


def test_an_existing_account_instead_of_a_new_one(store, data):
    p = _p(store, "location:maplecrest-of-batavia")
    opts = alternative.options(p, data[1])
    assert opts["existing"] and all(a["billing_state"] == p["evidence"]["website"]["state"] for a in opts["existing"][-3:])
    target = opts["existing"][0]["account_id"]
    new = alternative.build(p, {"existing": target}, data[1], DATE, "it is this account, under its old name")
    assert not any(o["op"] == "create" for o in new["operations"])
    assert {o["account_id"] for o in new["operations"]} == {target}


def test_the_change_of_ownership_procedure_cannot_be_overruled(store, data):
    p = _p(store, "location:maplecrest-of-tiffin")
    assert p["kind"] == "chow"
    with pytest.raises(alternative.InvalidAlternative, match="cannot be overruled"):
        alternative.build(p, {"sop": "reparent"}, data[1], DATE, "same legal entity, no sale")
    lima = next(x for x in store.list("pending") if x["kind"] == "reparent" and x["key"].startswith("location:"))
    with pytest.raises(alternative.InvalidAlternative, match="cannot be overruled"):
        alternative.build(lima, {"sop": "chow"}, data[1], DATE, "keep the history")


def test_another_value_on_a_crm_data_proposal(store, data):
    p = next(p for p in store.list("pending") if p["key"].endswith(":needs-review"))
    aid = p["operations"][0]["account_id"]
    new = alternative.build(p, {"fields": {(aid, "status"): "Inactive"}}, data[1], DATE, "it closed")
    assert _writes(new)[0] == ("update", aid, {"status": "Inactive"})
    assert "Chosen by a person" in new["operations"][0]["note"]


def test_another_value_on_a_contact_change(store, data):
    p = next(p for p in store.list("pending") if p["kind"] == "contacts"
             and any(o["op"] == "create_contact" for o in p["operations"]))
    i, op = next((i, o) for i, o in enumerate(p["operations"]) if o["op"] == "create_contact")
    new = alternative.build(p, {"fields": {(f"new-contact-{i}", "name"): "Pat Example"}}, data[1], DATE, "the website is out of date")
    assert new["operations"][i]["fields"]["name"] == "Pat Example"
    assert new["operations"][i]["fields"]["account_id"] == op["fields"]["account_id"]


def test_saved_alternative_replaces_the_proposal_and_survives_a_refresh(store, data):
    locations, accounts, contacts = data
    p = _p(store, "location:maplecrest-of-defiance")
    new = alternative.build(p, {"fields": {("001C4919CNJ5LMBPHL", "phone"): "(419) 555-0100"}}, accounts, DATE, "called them")
    nid, _ = store.add_resolution(new)
    store.reject(p["id"], f"Replaced by #{nid}")
    store.upsert_proposals(classify.classify(locations, accounts, DATE, contacts)[0], run_id=2)
    assert store.get(nid)["status"] == "pending" and store.get(p["id"])["status"] == "rejected"
    assert [x["id"] for x in store.list("pending") if x["key"].endswith("maplecrest-of-defiance")] == [nid]
    crm = FakeCRM(json.loads(json.dumps(accounts)))
    apply.apply_proposal(store, crm, nid)
    assert crm.get_account("001C4919CNJ5LMBPHL")["phone"] == "(419) 555-0100"


def test_through_the_app_in_simulate_mode(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in ("read", "simulate")})
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    monkeypatch.setattr(main, "LOCAL_SESSION", TestClient(main.app))
    main.set_mode("simulate", "http://testserver/")
    ui = TestClient(main.app)
    try:
        p = next(x for x in main.store.list("pending") if x["key"] == "location:maplecrest-of-tiffin")
        assert "Reject with an alternative" in ui.get(f"/p/{p['id']}").text
        page = ui.get(f"/p/{p['id']}/alternative").text
        assert "cannot be overruled" in page and "re-parent to Maplecrest instead" not in page
        r = ui.post(f"/p/{p['id']}/alternative", data={"sop": "reparent", "reason": "no sale happened", "page_mode": "simulate"})
        assert "Not saved" in r.text and main.store.get(p["id"])["status"] == "pending"
        d = next(x for x in main.store.list("pending") if x["key"] == "location:maplecrest-of-defiance")
        form = {"v|001C4919CNJ5LMBPHL|phone": "(419) 555-0100", "w|001C4919CNJ5LMBPHL|phone": "1", "reason": "called them"}
        r = ui.post(f"/p/{d['id']}/alternative", data={**form, "page_mode": "read"})     # a page from another mode
        assert "Not done" in r.text and main.store.get(d["id"])["status"] == "pending"
        r = ui.post(f"/p/{d['id']}/alternative", data={**form, "page_mode": "simulate"})
        new = next(x for x in main.store.list("pending") if x["key"] == "resolve:alt:location:maplecrest-of-defiance")
        assert f"proposal #{new['id']}" in r.text and main.store.get(d["id"])["status"] == "rejected"
        assert "called them" in main.store.get(d["id"])["reason"]
        ui.post(f"/p/{new['id']}/approve", data={"page_mode": "simulate"})
        assert main.store.get(new["id"])["status"] == "applied"
        assert main.client.get_account("001C4919CNJ5LMBPHL")["phone"] == "(419) 555-0100"
        ui.post("/sim/run")
        assert not [x for x in main.store.list("pending") if x["key"].endswith("location:maplecrest-of-defiance")]
    finally:
        main.set_mode("read")


def test_contact_changes_go_with_the_alternative(store, data):
    accounts, contacts = data[1], data[2]
    p = _p(store, "location:maplecrest-of-batavia")
    admin = [o for o in p["operations"] if o["op"] == "create_contact"]
    assert admin and admin[0]["fields"]["account_id"] == "$new"
    target = alternative.options(p, accounts)["existing"][0]["account_id"]
    new = alternative.build(p, {"existing": target}, accounts, DATE, "it is this account", contacts=contacts)
    assert [o["fields"]["account_id"] for o in new["operations"] if o["op"] == "create_contact"] == [target]
    # duplicates: the contacts of the copy that is now retired move to the chosen survivor
    p = _p(store, "location:maplecrest-of-owosso")
    proposed = p["evidence"]["survivor"]["account_id"]
    other = next(m["account"]["account_id"] for m in p["evidence"]["matches"] if m["account"]["account_id"] != proposed)
    new = alternative.build(p, {"survivor": other}, accounts, DATE, "the other one is the billing record", contacts=contacts)
    moves = [o for o in new["operations"] if o["op"] == "update_contact" and o["set"].get("account_id")]
    on_proposed = {c["contact_id"] for c in contacts if c.get("account_id") == proposed}
    assert {o["contact_id"] for o in moves} >= on_proposed and all(o["set"]["account_id"] == other for o in moves)


def test_change_of_ownership_duplicates_point_at_the_new_account():
    from maplecrest.scraper import Location
    loc = Location(name="Maplecrest of Testville", street="1 Main St", city="Testville", state="OH", zip="43000",
                   care_offerings=["Assisted Living"], phone="", url="https://example.invalid/communities/testville", slug="testville")
    old = {"account_id": "001AAAAAAAAAAAAAAA", "name": "Testville Care", "parent_id": "001OTHERPARENT0000", "parent_name": "Other",
           "billing_street": "1 Main St", "billing_city": "Testville", "billing_state": "OH", "billing_zip": "43000",
           "lifetime_revenue": 100, "outstanding_ar": 50, "status": "Active", "phone": "", "care_type": "Assisted Living"}
    dup = {**old, "account_id": "001BBBBBBBBBBBBBBB", "name": "Testville Care (copy)", "lifetime_revenue": 0, "outstanding_ar": 0}
    p = classify.classify_location(loc, [old, dup], [old, dup], DATE)
    assert p["kind"] == "chow" and p["operations"][0]["op"] == "create"
    d = next(o for o in p["operations"] if o.get("account_id") == dup["account_id"])
    assert d["set"]["duplicate_of_account"] == "$new" and d["sop_expect"] == sop.REPARENT
