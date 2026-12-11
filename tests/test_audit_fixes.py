"""Fixes from the independent audit. Offline: the saved copy and an in-memory CRM."""
import json
from pathlib import Path

import pytest

from maplecrest import apply, classify, scraper
from maplecrest.fake_crm import FakeCRM
from maplecrest.store import Store

SNAP = Path(__file__).resolve().parent / "data" / "baseline_saved"
DATE = "2026-12-06"


@pytest.fixture
def setup(tmp_path):
    locations = scraper.load_snapshot(SNAP)
    accounts = json.loads((SNAP / "crm" / "accounts_list.json").read_text(encoding="utf-8"))
    contacts = json.loads((SNAP / "crm" / "contacts_list.json").read_text(encoding="utf-8"))
    store = Store(tmp_path / "s.db")
    store.upsert_proposals(classify.classify(locations, accounts, DATE, contacts)[0], run_id=1)
    return store, accounts, contacts


def test_a_duplicate_that_gained_revenue_and_receivables_is_not_inactivated(setup):
    store, accounts, contacts = setup
    p = next(x for x in store.list("pending") if x["key"] == "location:maplecrest-of-owosso")
    loser = next(o["account_id"] for o in p["operations"] if o["op"] == "update" and "duplicate_of_account" in o["set"])
    crm = FakeCRM(json.loads(json.dumps(accounts)), contacts=json.loads(json.dumps(contacts)))
    crm.accounts[loser].update(lifetime_revenue=1000, outstanding_ar=200)       # billing history since the review
    with pytest.raises(apply.ApplyBlocked, match="SOP outcome"):
        apply.apply_proposal(store, crm, p["id"])
    assert crm.get_account(loser)["status"] != "Inactive"


def test_an_account_created_by_another_proposal_is_not_reused(setup):
    store, accounts, contacts = setup
    p = next(x for x in store.list("pending") if x["key"] == "location:maplecrest-of-batavia")
    fields = dict(next(o for o in p["operations"] if o["op"] == "create")["fields"])
    crm = FakeCRM(json.loads(json.dumps(accounts)), contacts=json.loads(json.dumps(contacts)))
    crm.create_account({**fields, "note": "[maplecrest-sync 2026-11-01] Created by another proposal"})
    assert apply._find_existing_created(crm, fields) is None
    with pytest.raises(apply.ApplyBlocked, match="now exists"):
        apply.apply_proposal(store, crm, p["id"])
    retry = crm.create_account(fields)                     # the same proposal's own earlier attempt is recognised
    assert apply._find_existing_created(crm, fields)["account_id"] == retry["account_id"]


def test_the_app_answers_only_on_this_computer(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from maplecrest import config
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in ("read", "simulate")})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")                                  # isolated (conftest): the saved copy, no network
    assert TestClient(main.app, base_url="http://rebound.example").get("/").status_code == 403
    assert TestClient(main.app, base_url="http://127.0.0.1:8000").get("/").status_code == 200


def test_a_proposal_page_offers_the_next_one(tmp_path, monkeypatch):
    import re
    from fastapi.testclient import TestClient
    from maplecrest import config
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in ("read", "simulate")})
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    monkeypatch.setattr(main, "LOCAL_SESSION", TestClient(main.app))
    main.set_mode("simulate", "http://testserver/")
    ui = TestClient(main.app)
    try:
        assert "mc-list-proposals" in ui.get("/").text                         # the list keeps its order for the pages
        first = main.store.list("pending")[0]
        page = ui.get(f"/p/{first['id']}").text
        assert page.count('class="reviewnav"') == 2
        order = json.loads(re.search(r"all = (\[[^\]]*\])", page).group(1))
        opened = json.loads(re.search(r"open = new Set\((\[[^\]]*\])\)", page).group(1))
        proposals = [p["id"] for p in main.store.list() if p["kind"] != "finding"]
        assert sorted(order) == sorted(proposals) and set(opened) == {p["id"] for p in main.store.list("pending") if p["kind"] != "finding"}
        ui.post(f"/p/{first['id']}/reject", data={"page_mode": "simulate"})
        page = ui.get(f"/p/{first['id']}").text
        assert first["id"] not in json.loads(re.search(r"open = new Set\((\[[^\]]*\])\)", page).group(1))
    finally:
        main.set_mode("read")
