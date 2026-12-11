"""Offline regression tests over the baseline snapshot. No network, no real CRM (customer relationship
management) calls: writes go to an in-memory FakeCRM or to the local copy of the CRM API, in-process."""
import copy
import glob
import json
import os

import pytest

from maplecrest import apply, classify, config, sop
from maplecrest import store as store_mod
from maplecrest.crm import CRMClient, LiveAccessBlocked, WritesDisabled
REFUSED = (WritesDisabled, LiveAccessBlocked)
from maplecrest.fake_crm import FakeCRM
from maplecrest.scraper import find_slugs, parse_detail
from maplecrest.store import Store

SNAP = os.path.join(os.path.dirname(__file__), "data", "baseline_saved")
MC = "0011CZ13LUCXWFJPHG"          # Maplecrest Senior Living (Parent Account) in this snapshot
DATE = "2026-12-06"


@pytest.fixture(scope="module")
def locations():
    return [parse_detail(open(f, encoding="utf-8").read(), os.path.basename(f)[:-5]) for f in sorted(glob.glob(f"{SNAP}/website/communities/*.html"))]


@pytest.fixture(scope="module")
def accounts():
    return json.load(open(f"{SNAP}/crm/accounts_list.json", encoding="utf-8"))


@pytest.fixture(scope="module")
def proposals(locations, accounts):
    ps, _ = classify.classify(locations, accounts, DATE)
    return {p["key"]: p for p in ps}


def ops_for(p, account_id):
    return [o for o in p["operations"] if o.get("account_id") == account_id]


# ---- standard operating procedure (SOP) decision table ----
@pytest.mark.parametrize("rev,ar,expected", [(0, 0, sop.REPARENT), (100, 0, sop.REPARENT), (0, 50, sop.REPARENT), (100, 50, sop.CHOW)])
def test_sop_table(rev, ar, expected):
    assert sop.decide(rev, ar) == expected


# ---- scraping ----
def test_findlay_only_on_homepage_is_discovered(locations):
    home = open(f"{SNAP}/website/home.html", encoding="utf-8").read()
    assert "maplecrest-meadows-of-findlay" in find_slugs(home)
    assert len(locations) == 35


# ---- matching / classification ----
@pytest.mark.parametrize("slug,old_id", [("maplecrest-of-tiffin", "001DQCYEC4YZ2VJRFB"), ("maplecrest-of-marietta", "0014HSA6TAFHCQ0M11")])
def test_chow_leaves_old_account_untouched(proposals, slug, old_id):
    p = proposals[f"location:{slug}"]
    assert p["kind"] == "chow"
    create = [o for o in p["operations"] if o["op"] == "create"]
    assert len(create) == 1 and create[0]["fields"]["parent_id"] == MC
    assert "lifetime_revenue" not in create[0]["fields"] and "outstanding_ar" not in create[0]["fields"]
    old_ops = ops_for(p, old_id)
    assert len(old_ops) == 1 and old_ops[0]["set"] == {"chow_current_account": "$new"} and not old_ops[0]["note"]


@pytest.mark.parametrize("slug,acct", [("maplecrest-crossings-of-lima", "0019LQAK3SJLXLTKEW"),
                                       ("maplecrest-meadows-of-findlay", "001E4AEDT0KJJ3J7E9"),
                                       ("maplecrest-of-zanesville", "001870KNGDTA0YAA33")])
def test_reparent_directly(proposals, slug, acct):
    p = proposals[f"location:{slug}"]
    assert p["kind"] == "reparent"
    assert ops_for(p, acct)[-1]["set"]["parent_id"] == MC
    assert not any(o["op"] == "create" for o in p["operations"])


def test_kettering_survivor_is_larkspur_copy(proposals):
    p = proposals["location:maplecrest-of-kettering"]
    survivor = "001F2CG8MXYCNFW0F6"
    assert p["evidence"]["survivor"]["account_id"] == survivor
    for loser in ("0011HXQ5FL8L8Q8J1S", "0014UTCZBH9A52CP1E"):
        assert ops_for(p, loser)[0]["set"] == {"duplicate_of_account": survivor, "status": "Inactive"}
    assert ops_for(p, survivor)[0]["set"] == {"parent_id": MC, "name": "Maplecrest of Kettering", "phone": "(231) 555-0130"}


@pytest.mark.parametrize("slug,survivor,losers", [
    ("maplecrest-of-owosso", "0016SMPBL9P7EVVWHC", ["001BTJCQLVLBN6B9VS"]),
    ("maplecrest-of-port-clinton", "001DZM4ZE7FAWDTPGC", ["0018P9H1RGF3Y73X0U"]),
    ("maplecrest-shores-of-erie", "0015P1HTL82RHRN4VF", ["0014Y9EM0F64LT8F5X"]),
    ("maplecrest-gardens-of-monroe", "001DHGSA3DTAG0JGAC", ["0010JS3QSTTF52ZMJW", "00118PEXGUMJA4REG4"]),
])
def test_duplicate_survivors(proposals, slug, survivor, losers):
    p = proposals[f"location:{slug}"]
    assert p["evidence"]["survivor"]["account_id"] == survivor
    dup_ops = [o for o in p["operations"] if "duplicate_of_account" in o["set"]]
    assert sorted(o["account_id"] for o in dup_ops) == sorted(losers)
    # anything else is a field fix on the survivor only (e.g. phone)
    assert all(o["account_id"] == survivor for o in p["operations"] if o not in dup_ops)


def test_sandusky_chow_points_to_existing_tidewater(proposals):
    p = proposals["orphan:001D1XD4Z4GS3JFT0K"]
    assert p["kind"] == "orphan-chow"
    assert p["operations"] == [{"op": "update", "account_id": "001D1XD4Z4GS3JFT0K", "set": {"chow_current_account": "00136B6RQBHMMGR0JS"},
                                "before": {"chow_current_account": ""}, "note": None, "sop_expect": sop.CHOW}]


@pytest.mark.parametrize("acct", ["0010JMX2VC15Q22TPL", "0011VZTD9ANMBFV04U"])
def test_orphans_without_successor_need_review(proposals, acct):
    p = proposals[f"orphan:{acct}"]
    assert p["operations"][0]["set"] == {"status": "Needs Review"}


@pytest.mark.parametrize("slug", ["calloway-manor", "maplecrest-at-union-square", "maplecrest-of-batavia", "maplecrest-of-carlisle"])
def test_creates_and_decoys_are_not_matched(proposals, slug):
    p = proposals[f"location:{slug}"]
    assert p["kind"] == "create" and p["evidence"]["matches"] == []


def test_maplewood_matches_maplecrest_not_eastgate_decoy(locations, accounts, proposals):
    assert "location:maplecrest-of-maplewood" not in proposals  # clean match, nothing to do
    assert "location:maplecrest-of-new-carlisle" not in proposals


def test_ashtabula_po_box_and_portsmouth_zip(proposals):
    assert proposals["location:maplecrest-of-ashtabula"]["operations"][0]["set"] == {"billing_street": "2621 W Hickory Rd"}
    assert proposals["location:maplecrest-of-portsmouth"]["operations"][0]["set"] == {"billing_zip": "45662"}


def test_abbreviations_and_care_type_cause_no_writes(proposals):
    # Goshen and Marion differ only by street abbreviation and phone: the proposal fixes the phone only.
    for slug in ("maplecrest-of-goshen", "maplecrest-of-marion"):
        assert [o["set"].keys() for o in proposals[f"location:{slug}"]["operations"]] == [{"phone": 0}.keys()]
    assert "location:maplecrest-woods-of-toledo" not in proposals
    for p in proposals.values():
        for o in p["operations"]:
            assert "care_type" not in (o.get("set") or {})
            assert "billing_street" not in (o.get("set") or {}) or p["key"] == "location:maplecrest-of-ashtabula"


def test_phone_fixed_on_survivor_only_and_never_on_untouched_accounts(proposals):
    """Website phone wins on the surviving account. Duplicates and old CHOW accounts keep theirs."""
    for p in proposals.values():
        for o in p["operations"]:
            if "phone" in (o.get("set") or {}):
                assert "duplicate_of_account" not in o["set"] and "chow_current_account" not in o["set"]
    chow_old = ops_for(proposals["location:maplecrest-of-tiffin"], "001DQCYEC4YZ2VJRFB")
    assert [o["set"] for o in chow_old] == [{"chow_current_account": "$new"}]


def test_phone_formatting_alone_is_not_a_change():
    from maplecrest.scraper import Location
    loc = Location(slug="x", url="u", name="A", street="1 Main St", city="C", state="OH", zip="44000",
                   care_offerings=[], phone="(330) 555-0100", administrator="")
    acct = {"name": "A", "billing_street": "1 Main Street", "billing_city": "C", "billing_state": "OH",
            "billing_zip": "44000", "care_type": "", "phone": "330.555.0100"}
    assert classify._field_fixes(acct, loc) == ({}, {})


def test_fingerprint_ignores_note_dates(locations, accounts):
    a, _ = classify.classify(locations, accounts, "2026-12-06")
    b, _ = classify.classify(locations, accounts, "2026-12-07")
    assert [p["fingerprint"] for p in a] == [p["fingerprint"] for p in b]


# ---- apply + re-run safety (fake CRM only) ----
def test_full_apply_then_rerun_proposes_nothing(locations, accounts, tmp_path):
    crm = FakeCRM(accounts)
    store = Store(tmp_path / "s.db")
    ps, _ = classify.classify(locations, accounts, DATE)
    store.upsert_proposals(ps, run_id=1)
    for p in store.list("pending"):
        if p["kind"] != "finding":
            apply.apply_proposal(store, crm, p["id"])
    # CHOW old accounts changed only in chow_current_account
    for old in ("001DQCYEC4YZ2VJRFB", "0014HSA6TAFHCQ0M11", "001D1XD4Z4GS3JFT0K"):
        before = next(a for a in accounts if a["account_id"] == old)
        after = crm.accounts[old]
        assert {k for k in after if after[k] != before.get(k)} - {"updated_at"} == {"chow_current_account"}
    assert crm.accounts["001DQCYEC4YZ2VJRFB"]["chow_current_account"].startswith("001SIM")
    # notes are appended, not overwritten
    assert crm.accounts["0011VZTD9ANMBFV04U"]["note"].startswith("[maplecrest-sync")
    # second run: nothing new to propose
    ps2, _ = classify.classify(locations, list(crm.accounts.values()), "2026-12-07")
    assert [p["key"] for p in ps2] == [p["key"] for p in ps if p["kind"] == "finding"]   # only the findings stay


def test_rerun_does_not_repropose_rejected(locations, accounts, tmp_path):
    store = Store(tmp_path / "s.db")
    ps, _ = classify.classify(locations, accounts, DATE)
    store.upsert_proposals(ps, run_id=1)
    first = store.list("pending")[0]
    store.set_status(first["id"], "rejected")
    new, _ = store.upsert_proposals(classify.classify(locations, accounts, "2026-12-07")[0], run_id=2)
    assert new == 0
    assert store.get(first["id"])["status"] == "rejected"


def test_apply_blocks_when_live_value_changed(locations, accounts, tmp_path):
    crm = FakeCRM(accounts)
    store = Store(tmp_path / "s.db")
    ps, _ = classify.classify(locations, accounts, DATE)
    store.upsert_proposals(ps, run_id=1)
    p = next(x for x in store.list("pending") if x["key"] == "location:maplecrest-crossings-of-lima")
    crm.accounts["0019LQAK3SJLXLTKEW"]["outstanding_ar"] = 500  # SOP outcome flips to CHOW
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, p["id"])
    assert store.get(p["id"])["status"] == "error"
    assert crm.calls == []


def test_retry_after_partial_chow_does_not_create_twice(locations, accounts, tmp_path):
    crm = FakeCRM(accounts)
    store = Store(tmp_path / "s.db")
    store.upsert_proposals(classify.classify(locations, accounts, DATE)[0], run_id=1)
    p = next(x for x in store.list("pending") if x["key"] == "location:maplecrest-of-tiffin")
    real_update = crm.update_account
    crm.update_account = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network down"))
    with pytest.raises(RuntimeError):
        apply.apply_proposal(store, crm, p["id"])
    crm.update_account = real_update
    apply.apply_proposal(store, crm, p["id"])
    assert sum(1 for c in crm.calls if c[0] == "POST") == 1
    assert store.get(p["id"])["status"] == "applied"


def test_real_client_refuses_writes_without_flag():
    c = CRMClient(api_url="http://invalid.example", token="x", writes_enabled=False)
    with pytest.raises(REFUSED):
        c.update_account("x", {"note": "y"})
    with pytest.raises(REFUSED):
        c.create_account({"name": "y"})


def test_code_cannot_switch_real_writes_on():
    c = CRMClient(api_url="http://invalid.example", token="x", writes_enabled=True)
    assert c.writes_enabled is False
    with pytest.raises(REFUSED):
        c.update_account("x", {"note": "y"})


def test_write_mode_cannot_start_while_writes_are_off():
    """CRM_MODE=write is refused while writes are off: for a CRM other than the bundled mock they are off unless
    MAPLECREST_WRITES_ENABLED=1; for the bundled mock they are on unless MAPLECREST_WRITES_ENABLED=0."""
    import subprocess, sys
    root = os.path.join(os.path.dirname(__file__), "..")
    run = lambda mode, flag="", api="https://crm.example.invalid/api/v1": subprocess.run(
        [sys.executable, "-c", "import maplecrest.config"], capture_output=True, text=True, cwd=root,
        env={**os.environ, "CRM_MODE": mode, "MAPLECREST_WRITES_ENABLED": flag, "CRM_API_URL": api}).returncode
    assert run("simulate") == 0 and run("write") != 0 and run("live") != 0       # another server: off by default
    assert run("write", flag="1") == 0                                           # ... until turned on
    assert run("write", api="http://127.0.0.1:8001/api/v1") == 0                 # the bundled mock: on by default
    assert run("write", flag="0", api="http://127.0.0.1:8001/api/v1") != 0       # ... unless turned off


def test_live_crm_cannot_be_written_from_any_address_but_the_local_copy():
    from maplecrest.crm import is_local_api
    for url in (config.API_URL, "https://crm.example.invalid/local-crm/api/v1",
                "http://127.0.0.1.evil.example/local-crm/api/v1", "http://127.0.0.1:8000/api/v1"):
        c = CRMClient(api_url=url, token="x", writes_enabled=True)
        assert not is_local_api(url) and c.writes_enabled is False
        with pytest.raises(REFUSED):
            c.create_account({"name": "y"})
        with pytest.raises(REFUSED):
            c.create_contact({"name": "y", "account_id": "001X"})
        with pytest.raises(REFUSED):
            c.update_contact("003X", {"is_active": False})
    assert is_local_api("http://127.0.0.1:8000" + config.LOCAL_API_PREFIX)


def _local_api(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from maplecrest import local_api
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    api = FastAPI()
    api.include_router(local_api.router)
    return TestClient(api)


def test_local_api_copy_requires_the_bearer_token(tmp_path, monkeypatch):
    tc = _local_api(tmp_path, monkeypatch)
    assert tc.get(config.LOCAL_API_PREFIX + "/accounts").status_code == 401
    r = tc.get(config.LOCAL_API_PREFIX + "/accounts", headers={"Authorization": f"Bearer {config.LOCAL_API_TOKEN}"})
    assert r.status_code == 200 and r.json()["total"] == 121


def test_simulate_end_to_end_through_http(locations, accounts, tmp_path, monkeypatch):
    """Simulate mode: the real CRM client sends real POST/PATCH requests to the local API copy.
    Apply everything, then a re-run proposes nothing; CHOW old accounts change only chow_current_account."""
    tc = _local_api(tmp_path, monkeypatch)
    crm = CRMClient(api_url="http://testserver" + config.LOCAL_API_PREFIX, token=config.LOCAL_API_TOKEN, session=tc)
    assert crm.writes_enabled and crm.is_local
    listed = crm.list_accounts()                         # paginated reads through the API
    assert len(listed) == 121
    store = Store(tmp_path / "w.db")
    contacts = crm.list_contacts()
    first = classify.classify(locations, listed, DATE, contacts)[0]
    store.upsert_proposals(first, run_id=1)
    for p in store.list("pending"):
        if p["kind"] != "finding":
            apply.apply_proposal(store, crm, p["id"])
    assert len(store.list("applied")) == 41 and not store.list("error")
    added = [c for c in crm.list_contacts() if c["contact_id"].startswith("003SIM")]
    assert len(added) == 15 and all(c["title"] == "Administrator" and c["is_active"] for c in added)
    after = {a["account_id"]: a for a in crm.list_accounts()}
    assert len(after) == 127 and sum(i.startswith("001SIM") for i in after) == 6
    for old in ("001DQCYEC4YZ2VJRFB", "0014HSA6TAFHCQ0M11", "001D1XD4Z4GS3JFT0K"):
        before = next(a for a in accounts if a["account_id"] == old)
        assert {k for k in after[old] if after[old][k] != before.get(k)} - {"updated_at"} == {"chow_current_account"}
    again = classify.classify(locations, list(after.values()), "2026-12-07", crm.list_contacts())[0]
    assert [p["key"] for p in again] == [p["key"] for p in first if p["kind"] == "finding"]   # the shared email: a person's choice


def test_posts_from_other_sites_are_refused():
    from types import SimpleNamespace
    from app.security import same_origin
    req = lambda **h: SimpleNamespace(headers={"host": "127.0.0.1:8000", **h})
    assert same_origin(req(origin="http://127.0.0.1:8000"))
    assert same_origin(req())                                   # no browser headers: script or test
    assert not same_origin(req(origin="https://evil.example"))
    assert not same_origin(req(referer="https://evil.example/page"))


def test_launcher_does_not_run_the_pipeline():
    """Opening the review app only shows stored proposals; running the pipeline is an explicit step."""
    with open(os.path.join(os.path.dirname(__file__), "..", "run-app.sh"), encoding="utf-8") as f:
        script = f.read()
    assert "maplecrest.pipeline" not in script


def test_review_list_shows_each_change_as_a_tag_and_can_filter_sort_group(tmp_path, monkeypatch):
    """The list page renders with real proposals: location name as the link, one tag per change,
    a filter button per change with its count, and every sort / group option works."""
    import re
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    ui.post("/run")
    page = ui.get("/").text
    kettering = next(r for r in re.findall(r"<tr data-id.*?</tr>", page, re.S) if "Kettering" in r)
    tags = re.findall(r'<span class="tag[^"]*">([^<]+)</span>', kettering)
    assert tags == ["Resolve duplicates", "Re-parent", "Update name", "Update phone"]
    assert ">Maplecrest of Kettering</a>" in kettering
    counts = dict(re.findall(r'data-change="([^"]+)"[^>]*>[^<]*<span class="muted">(\d+)', page))
    assert counts["New account"] == "6" and counts["Change of ownership"] == "3" and counts["Update phone"] == "15"
    for group in main.GROUPS:
        for sort in main.SORT_KEYS:
            assert ui.get(f"/?group={group}&sort={sort}&dir=desc&has=Re-parent").status_code == 200
    grouped = ui.get("/?group=change").text
    assert re.findall(r"<summary><b>([^<]+)</b>", grouped)[:2] == ["New account", "Change of ownership"]
    main.set_mode("read")


def test_every_location_is_classified_and_confident_matches_are_shown(tmp_path, monkeypatch, locations, accounts):
    """Each refresh records how every website location (and every Maplecrest account not on the website) was
    classified, confident matches included; the All locations page shows them with the matched account."""
    import re
    from fastapi.testclient import TestClient
    store = Store(tmp_path / "loc.db")
    from maplecrest import pipeline
    stats = pipeline.run_once(store, locations, accounts, run_date=DATE)
    run, rows = store.latest_results()
    assert run["id"] == stats["run"] and "results" not in stats
    site = [r for r in rows if r["slug"]]
    assert len(site) == 35 and {r["slug"] for r in site} == {l.slug for l in locations}
    matches = [r for r in site if r["outcome"] == "match"]
    assert len(matches) == stats["clean_matches"] == 35 - sum(1 for r in site if r["proposal_key"])
    assert all(len(r["accounts"]) == 1 and r["accounts"][0]["reasons"] for r in matches)
    assert {r["name"] for r in rows if not r["slug"]} >= {"Maplecrest Care Center of Alliance", "Maplecrest of Coldwater"}
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    assert "No refresh yet" in ui.get("/locations").text
    ui.post("/run")
    page = ui.get("/locations").text
    # grouped by the four outcomes, each with its count
    counts = {"Confident match": len(matches),
              "Match that needs a fix": sum(1 for r in site if r["outcome"] not in ("match", "create")),
              "No CRM account yet": sum(1 for r in site if r["outcome"] == "create"),
              "No longer on the website": sum(1 for r in rows if not r["slug"])}
    assert counts["Match that needs a fix"] and counts["No CRM account yet"] == 4
    for title, n in counts.items():
        assert re.search(rf"<b>{title}</b> <span class=\"muted\">\({n}\)", page), title
    assert "none needed" in page and "(CRM only)" in page
    listing = ui.get("/").text   # the proposals page shows the same four counts
    for title, n in counts.items():
        assert f"<b>{n}</b> {title[0].lower() + title[1:]}" in listing, title
    assert "Can it be undone" not in listing and "baseline" not in listing.lower()
    main.set_mode("read")


def test_runs_record_what_started_them(tmp_path):
    store = Store(tmp_path / "state.db")
    run_id = store.start_run("app: Run pipeline button")
    assert store.db.execute("SELECT trigger FROM runs WHERE id=?", (run_id,)).fetchone()[0] == "app: Run pipeline button"
    assert store.db.execute("SELECT trigger FROM runs WHERE id=?", (store.start_run(),)).fetchone()[0] == "schedule / command line"


# ---- reviewer fixes: checks before any write, unfinished proposals, recovery ----
def _store_with(locations, accts, tmp_path):
    store = Store(tmp_path / "s.db")
    store.upsert_proposals(classify.classify(locations, accts, DATE)[0], run_id=1)
    return store


def _pending(store, key):
    return next(x for x in store.list("pending") if x["key"] == key)


def test_chow_blocked_before_creating_anything(locations, accounts, tmp_path):
    """SOP outcome flips after review: the new account must NOT be created (no delete in the CRM)."""
    crm, store = FakeCRM(accounts), _store_with(locations, accounts, tmp_path)
    p = _pending(store, "location:maplecrest-of-tiffin")
    crm.accounts["001DQCYEC4YZ2VJRFB"]["outstanding_ar"] = 0
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, p["id"])
    assert crm.calls == []
    assert store.get(p["id"])["status"] == "error"


def test_duplicate_proposal_blocked_before_any_write(locations, accounts, tmp_path):
    """Kettering: the survivor changed after review, so the losers must not be inactivated either."""
    crm, store = FakeCRM(accounts), _store_with(locations, accounts, tmp_path)
    p = _pending(store, "location:maplecrest-of-kettering")
    crm.accounts["001F2CG8MXYCNFW0F6"]["name"] = "Someone renamed it"
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, p["id"])
    assert crm.calls == []


def test_create_blocked_when_account_now_exists_at_address(locations, accounts, tmp_path):
    crm, store = FakeCRM(accounts), _store_with(locations, accounts, tmp_path)
    p = _pending(store, "location:maplecrest-of-batavia")
    f = p["operations"][0]["fields"]
    crm.accounts["001MANUAL000000001"] = {"account_id": "001MANUAL000000001", "name": "Added by hand", "parent_id": MC,
                                         "billing_street": f["billing_street"], "billing_city": f["billing_city"],
                                         "billing_state": f["billing_state"], "billing_zip": f["billing_zip"], "status": "Active"}
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, p["id"])
    assert crm.calls == []


def test_half_finished_chow_is_finished_not_turned_into_a_duplicate(locations, accounts, tmp_path):
    """Create succeeds, PATCH fails. The next run must not propose inactivating the old account
    (revenue and AR) as a duplicate of the new one; the retry finishes the change of ownership."""
    from maplecrest import pipeline
    crm, store = FakeCRM(accounts), _store_with(locations, accounts, tmp_path)
    p = _pending(store, "location:maplecrest-of-tiffin")
    real_update = crm.update_account
    crm.update_account = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("network down"))
    with pytest.raises(RuntimeError):
        apply.apply_proposal(store, crm, p["id"])
    crm.update_account = real_update
    stats = pipeline.run_once(store, locations, list(crm.accounts.values()), "2026-12-07")
    assert stats["held"] >= 1
    old = "001DQCYEC4YZ2VJRFB"
    assert not any(o.get("account_id") == old for q in store.list("pending") for o in q["operations"])
    apply.apply_proposal(store, crm, p["id"])
    after, before = crm.accounts[old], next(a for a in accounts if a["account_id"] == old)
    assert {k for k in after if after[k] != before.get(k)} - {"updated_at"} == {"chow_current_account"}
    assert sum(1 for c in crm.calls if c[0] == "POST") == 1


def test_second_account_with_revenue_and_ar_is_not_inactivated(locations, accounts):
    accts = copy.deepcopy(accounts)
    loser = next(a for a in accts if a["account_id"] == "001BTJCQLVLBN6B9VS")   # Owosso duplicate
    loser.update(lifetime_revenue=1000, outstanding_ar=10, parent_id="00173YZGVDH9J5NMZ1")
    ps = {p["key"]: p for p in classify.classify(locations, accts, DATE)[0]}
    ops = ops_for(ps["location:maplecrest-of-owosso"], "001BTJCQLVLBN6B9VS")
    assert [o["set"] for o in ops] == [{"chow_current_account": "0016SMPBL9P7EVVWHC"}]
    loser["parent_id"] = MC   # same parent as the survivor: never inactivated (left for a human)
    ps = {p["key"]: p for p in classify.classify(locations, accts, DATE)[0]}
    assert not any("status" in o["set"] or "duplicate_of_account" in o["set"]
                   for o in ops_for(ps.get("location:maplecrest-of-owosso", {"operations": []}), "001BTJCQLVLBN6B9VS"))


def test_interrupted_apply_becomes_retryable(locations, accounts, tmp_path):
    store = _store_with(locations, accounts, tmp_path)
    p = store.list("pending")[0]
    assert store.claim_for_apply(p["id"])            # status 'applying', then the app dies
    assert store.recover_interrupted() == [p["id"]]
    assert store.get(p["id"])["status"] == "error"
    assert store.claim_for_apply(p["id"])            # retry possible


def test_error_proposal_gets_fresh_before_values(locations, accounts, tmp_path):
    store = _store_with(locations, accounts, tmp_path)
    p = _pending(store, "location:maplecrest-crossings-of-lima")
    store.set_status(p["id"], "error", "blocked")
    accts = copy.deepcopy(accounts)
    next(a for a in accts if a["account_id"] == "0019LQAK3SJLXLTKEW")["parent_id"] = "0017BV0J0LGVUFXCUS"
    store.upsert_proposals(classify.classify(locations, accts, "2026-12-07")[0], run_id=2)
    q = store.get(p["id"])
    assert q["status"] == "error"
    assert q["operations"][0]["before"]["parent_id"] == "0017BV0J0LGVUFXCUS"


def test_title_names_every_kind_of_write(proposals):
    assert proposals["location:maplecrest-of-kettering"]["title"].endswith("resolve duplicates + re-parent to Maplecrest + update name, phone")
    assert proposals["location:maplecrest-of-zanesville"]["title"].endswith("re-parent to Maplecrest + update name, phone")
    assert proposals["location:maplecrest-of-goshen"]["title"].endswith("update phone")
    assert proposals["location:maplecrest-of-portsmouth"]["title"].endswith("update zip")


def test_cron_line_creates_log_folder():
    with open(os.path.join(os.path.dirname(__file__), "..", "schedule", "crontab.example"), encoding="utf-8") as f:
        line = [l for l in f if l.strip() and not l.startswith("#")][0]
    assert "mkdir -p data/logs &&" in line.split(".venv/bin/python")[0]


def test_isolation_is_lifted_for_reads_only_and_can_be_turned_back_on():
    """By default read mode reads the live CRM and website; writes stay off for a CRM other than the bundled mock
    unless turned on (test_write_mode); MAPLECREST_ISOLATED=1 restores full isolation. Fresh process, no request made."""
    import subprocess
    import sys
    code = "from maplecrest import config; print(config.ISOLATED, config.WRITES_ENABLED)"
    env = {**os.environ, "MAPLECREST_ISOLATED": "", "MAPLECREST_WRITES_ENABLED": "",   # set (empty): a folder's .env cannot change the defaults
           "CRM_API_URL": "https://crm.example.invalid/api/v1"}
    run = lambda e: subprocess.run([sys.executable, "-c", code], env=e, capture_output=True, text=True,
                                   cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))).stdout.split()
    assert run(env) == ["False", "False"]
    assert run({**env, "MAPLECREST_ISOLATED": "1"}) == ["True", "False"]


def test_isolated_no_request_reaches_the_live_crm_or_website():
    from maplecrest import pipeline, scraper
    assert config.ISOLATED is True
    with pytest.raises(LiveAccessBlocked):
        CRMClient(api_url=config.API_URL, token="x").list_accounts()
    with pytest.raises(LiveAccessBlocked):
        scraper.scrape()
    locs, accts = pipeline.fetch_inputs("read")          # read mode = baseline snapshot, offline
    assert len(locs) == 35 and len(accts) == 121


def test_read_mode_baseline_copy_is_read_only():
    from maplecrest import pipeline
    with pytest.raises(WritesDisabled):
        pipeline.baseline_client().update_account("0019LQAK3SJLXLTKEW", {"note": "x"})


def test_tables_sort_and_filter(tmp_path, monkeypatch):
    """The CRM account list sorts on the server (it is paged); the long tables in the app are sortable and filterable."""
    from fastapi.testclient import TestClient
    import re
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    states = lambda html: re.findall(r"<td>[^<]*</td>\s*<td>([A-Z]{2})</td>", html)
    page = ui.get("/crm/accounts?sort=state&dir=desc").text
    assert states(page) and states(page) == sorted(states(page), reverse=True)
    assert "sort=state&amp;dir=desc&page=2" in page                          # paging keeps the order
    ui.post("/run")
    loc = ui.get("/locations").text
    assert loc.count('class="fixed sortable loc"') == 4 and 'data-for="table.loc"' in loc
    assert 'table.sortable' in loc and 'input.tfilter' in loc               # the shared script is on every page
    main.set_mode("read")


def test_crm_pages_work_like_the_real_crm(tmp_path, monkeypatch):
    """What the real CRM's pages show (read once): a parent lists every child account (any status) by
    name as written; sections without rows are left out; filters say "matching your filters"; out-of-range pages
    show the last one; outstanding receivables above zero are marked."""
    from fastapi.testclient import TestClient
    import re
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    names = lambda html: re.findall(r'<td><a href="/crm/accounts/[^"]+">([^<]+)</a>', html)
    mc_page = ui.get("/crm/accounts/0011CZ13LUCXWFJPHG").text
    kids = names(mc_page.split("Child accounts (29)")[1])
    assert len(kids) == 29 and kids == sorted(kids) and kids.index("Maplecrest Woods of Toledo") < kids.index("Maplecrest of Ashtabula")
    assert "<h2>Contacts" not in mc_page
    saffron = ui.get("/crm/accounts/001614C3WQMVX4AC7K").text
    assert "Child accounts (30)" in saffron and "Autumn Hill Estates" in saffron and 'class="status Inactive"' in saffron
    owosso = ui.get("/crm/accounts/0016SMPBL9P7EVVWHC").text
    assert "Child accounts" not in owosso and "Contacts (1)" in owosso and "Glen Brandt" in owosso
    assert 'class="owed"' in ui.get("/crm/accounts/00179S622YQP4LHW3V").text and 'class="owed"' not in owosso
    found = ui.get("/crm/accounts?q=OF&city=owo&state=mi").text
    assert "2 records matching your filters" in found and ">clear</a>" in found
    assert "0 records matching your filters" in ui.get("/crm/accounts?state=o").text     # the state must match whole
    last = ui.get("/crm/accounts?page=9").text
    assert "Page 4 of 4" in last and "Previous</a>" in last and names(last) == ["Union Square Senior Living"]
    assert "121 records</p>" in ui.get("/crm/accounts").text


def test_a_rejection_is_recorded_with_its_reason_and_in_the_audit_log(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import re
    import sqlite3
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    ui.post("/run")
    p = next(x for x in main.store.list("pending") if x["key"] == "location:maplecrest-of-portsmouth")
    ui.post(f"/p/{p['id']}/reject", data={"reason": "zip checked by phone", "page_mode": main.MODE})
    row = main.store.get(p["id"])
    assert row["status"] == "rejected" and row["reason"] == "zip checked by phone" and row["error"] is None
    page = ui.get(f"/p/{p['id']}").text
    assert "Rejected on" in page and "zip checked by phone" in page and "Last attempt" not in page
    log = main.store.audit_rows(p["id"])
    assert [(r["op"], r["before"], r["after"]) for r in log] == [("reject", "null", "null")]
    assert log[0]["account_id"] == p["operations"][0]["account_id"]
    audit = ui.get("/audit").text
    assert "nothing written" in audit and "Reason: zip checked by phone" in audit
    finding = main.store.list("pending")
    f = next(x for x in finding if x["kind"] == "finding")
    ui.post(f"/p/{f['id']}/reject", data={"page_mode": main.MODE})
    assert main.store.audit_rows(f["id"])[0]["op"] == "dismiss" and "Dismissed on" in ui.get(f"/p/{f['id']}").text
    # a database from before: the reason was kept in the error column; it moves to its own column
    old = tmp_path / "old.db"
    db = sqlite3.connect(old)
    db.execute("CREATE TABLE proposals (id INTEGER PRIMARY KEY, key TEXT, fingerprint TEXT UNIQUE, kind TEXT, title TEXT, operations TEXT,"
               " summary TEXT, warnings TEXT, evidence TEXT, status TEXT, created_run INTEGER, last_seen_run INTEGER,"
               " created_at TEXT, decided_at TEXT, applied_at TEXT, error TEXT, result TEXT)")
    db.execute("INSERT INTO proposals(fingerprint, status, error, operations, summary, warnings, evidence) VALUES ('x', 'rejected', 'old reason', '[]', '[]', '[]', '{}')")
    db.commit(); db.close()
    moved = store_mod.Store(old).list("rejected")[0]
    assert moved["reason"] == "old reason" and moved["error"] is None


class _Pages:
    """A fake HTTP session answering list requests with fixed pages (no network)."""
    def __init__(self, total, rows_per_page):
        self.total, self.rows, self.asked, self.headers = total, rows_per_page, [], {}

    def get(self, url, params=None, timeout=None):
        from types import SimpleNamespace
        self.asked.append(params)
        data = self.rows.get(params["page"], [])
        return SimpleNamespace(status_code=200, json=lambda: {"data": data, "page": params["page"],
                                                              "page_size": params["page_size"], "total": self.total},
                               raise_for_status=lambda: None)


def test_a_read_the_api_says_has_rows_but_sends_none_is_an_error(monkeypatch):
    """The first live read came back with 0 contacts: an empty page while rows remain is never "no rows"."""
    monkeypatch.setattr(config, "ISOLATED", False)
    s = _Pages(67, {})
    with pytest.raises(RuntimeError, match="reports 67 rows but page 1 came back empty"):
        CRMClient(api_url=config.API_URL, token="x", session=s).list_contacts()
    assert s.asked[0]["page_size"] == 50                                        # the documented default
    ok = _Pages(3, {1: [{"contact_id": "a"}, {"contact_id": "b"}], 2: [{"contact_id": "c"}]})
    assert len(CRMClient(api_url=config.API_URL, token="x", session=ok).list_contacts()) == 3
    assert CRMClient(api_url=config.API_URL, token="x", session=_Pages(0, {})).list_contacts() == []


def test_a_live_read_that_drops_sharply_is_refused(tmp_path):
    from maplecrest import pipeline

    def snap(name, n_accounts, n_contacts, prefix="001A"):
        d = tmp_path / name / "crm"
        d.mkdir(parents=True)
        (d / "accounts_list.json").write_text(json.dumps([{"account_id": f"{prefix}{i}"} for i in range(n_accounts)]))
        (d / "contacts_list.json").write_text(json.dumps([{"contact_id": f"003{i}"} for i in range(n_contacts)]))
        return d.parent

    base = snap("baseline", 121, 67)
    with pytest.raises(RuntimeError, match="returned 0 contacts, but baseline had 67"):
        pipeline.check_drop(snap("empty", 121, 0), [base])
    with pytest.raises(RuntimeError, match="accounts"):
        pipeline.check_drop(snap("few", 60, 67), [base])
    pipeline.check_drop(snap("normal", 120, 66), [base])                       # small changes pass
    pipeline.check_drop(snap("other", 10, 0, prefix="001Z"), [base])            # another CRM is never compared
    bad = snap("bad_capture", 121, 0)                                           # an earlier read with no contacts
    with pytest.raises(RuntimeError, match="but baseline had 67"):
        pipeline.check_drop(snap("again", 121, 0), [base, bad])                 # does not lower the bar


def test_read_mode_reads_the_live_crm_once_isolation_is_lifted(tmp_path, monkeypatch):
    """The first live refresh read the website live but the CRM from the saved copy (0 contacts): read mode must
    use the live CRM client when not isolated, and that client can never write. No request is sent here."""
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    assert not isinstance(main.client, CRMClient)                   # isolated: the saved copy
    monkeypatch.setattr(config, "ISOLATED", False)
    try:
        main.set_mode("read")
        assert isinstance(main.client, CRMClient) and not main.client.is_local and not main.client.writes_enabled
        with pytest.raises(WritesDisabled):
            main.client.update_account("001X", {"note": "x"})
    finally:
        monkeypatch.setattr(config, "ISOLATED", True)
        main.set_mode("read")
