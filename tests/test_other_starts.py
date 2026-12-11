"""The sync works from ANY starting state, not only the saved snapshot: other account ids, an empty
CRM, another phone format, a newly captured snapshot. Offline: pages and CRM are served in-process."""
import copy
import glob
import json
import os
import random

import pytest

from maplecrest import apply, classify, config, pipeline, scraper, snapshot
from maplecrest.crm import CRMClient
from maplecrest.fake_crm import FakeCRM
from maplecrest.scraper import parse_detail
from maplecrest.store import Store

SNAP = os.path.join(os.path.dirname(__file__), "data", "baseline_saved")
DATE = "2026-12-06"
LINKS = ("account_id", "parent_id", "chow_current_account", "duplicate_of_account")


@pytest.fixture(scope="module")
def locations():
    return [parse_detail(open(f, encoding="utf-8").read(), os.path.basename(f)[:-5]) for f in sorted(glob.glob(f"{SNAP}/website/communities/*.html"))]


@pytest.fixture
def accounts():
    return json.load(open(f"{SNAP}/crm/accounts_list.json", encoding="utf-8"))


def _remap(accounts, seed=7):
    """Same CRM, every account id different and the order shuffled."""
    rnd = random.Random(seed)
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    new = {a["account_id"]: "001" + "".join(rnd.choice(alphabet) for _ in range(15)) for a in accounts}
    out = []
    for a in copy.deepcopy(accounts):
        for k in LINKS:
            if a.get(k):
                a[k] = new[a[k]]
        out.append(a)
    rnd.shuffle(out)
    return out, new


def _outcomes(proposals):
    """Each proposal without its account ids (orphan keys and those from the CRM's own data carry them)."""
    return sorted((p["key"].split(":")[0] if p["key"].startswith("orphan") else p["title"] if p["kind"] in ("crm-data", "finding")
                   else p["key"], p["kind"], len(p["operations"])) for p in proposals)


def _new_after(first, again):
    """What a re-run proposes that the first run did not: website proposals, and items from the CRM's own data not seen before
    (a finding that is still true keeps its key; a new one would mean the fixes set off other checks)."""
    seen = {p["key"] for p in first if p["kind"] in ("crm-data", "finding")}
    return [p for p in again if not p["kind"] in ("crm-data", "finding") or p["key"] not in seen]


def _apply_all_then_rerun(locations, accts, tmp_path):
    crm, store = FakeCRM(accts), Store(tmp_path / "all.db")
    first = classify.classify(locations, accts, DATE)[0]
    store.upsert_proposals(first, run_id=1)
    for p in store.list("pending"):
        if p["kind"] != "finding":          # a finding writes nothing: a person fixes it by hand
            apply.apply_proposal(store, crm, p["id"])
    return crm, _new_after(first, classify.classify(locations, list(crm.accounts.values()), "2026-12-07")[0])


def test_other_account_ids_give_the_same_proposals(locations, accounts, tmp_path):
    base = classify.classify(locations, accounts, DATE)[0]
    remapped, ids = _remap(accounts)
    other = classify.classify(locations, remapped, DATE)[0]
    assert config.MAPLECREST_PARENT_ID == ids["0011CZ13LUCXWFJPHG"]          # found by name, not a fixed id
    assert config.ACQUIRED_PARENT_IDS == {ids["00173YZGVDH9J5NMZ1"], ids["0017BV0J0LGVUFXCUS"]}
    assert _outcomes(other) == _outcomes(base)
    crm, rerun = _apply_all_then_rerun(locations, remapped, tmp_path)
    assert rerun == [] and len(crm.accounts) == len(remapped) + 6


def test_crm_with_only_parent_companies_gets_every_location_created(locations, accounts, tmp_path):
    parents = {a["parent_id"] for a in accounts if a["parent_id"]}
    only_parents = [a for a in accounts if a["account_id"] in parents]
    proposals = classify.classify(locations, only_parents, DATE)[0]
    assert len(proposals) == len(locations) and {p["kind"] for p in proposals} == {"create"}
    crm, rerun = _apply_all_then_rerun(locations, only_parents, tmp_path)
    assert rerun == [] and len(crm.accounts) == len(only_parents) + len(locations)


def test_crm_without_a_maplecrest_parent_fails_clearly_and_proposes_nothing(locations, accounts, tmp_path):
    no_mc = [a for a in accounts if not a["name"].startswith("Maplecrest Senior Living")]
    store = Store(tmp_path / "nobh.db")
    with pytest.raises(config.ParentNotFound, match="Maplecrest Senior Living"):
        pipeline.run_once(store, locations, no_mc, run_date=DATE)
    assert store.list() == [] and store.db.execute("SELECT status FROM runs").fetchone()[0] == "failed"


@pytest.mark.parametrize("site_phone,written", [("555.123.4567", "(555) 123-4567"), ("+1 555 123 4567", "(555) 123-4567"),
                                                ("+44 20 7946 0958", None), ("", None)])
def test_website_phones_are_written_in_the_crm_format_or_not_at_all(locations, accounts, site_phone, written):
    loc = copy.deepcopy(next(l for l in locations if l.slug == "maplecrest-of-goshen"))
    loc.phone = site_phone
    p = next((p for p in classify.classify([loc], accounts, DATE)[0] if p["key"] == f"location:{loc.slug}"), None)
    sent = p and next((o["set"].get("phone") for o in p["operations"] if o["op"] == "update"), None)
    assert sent == written


# ---- a new starting snapshot ----
def _serve_saved_site(monkeypatch):
    """Serve the saved website pages as if they were live (the scraper code runs unchanged)."""
    site = config.SITE_URL

    def fetch(session, url):
        path = url[len(site):] or "/"
        if path == "/":
            name = "home.html"
        elif path == "/about":
            name = "about.html"
        elif path.startswith("/communities?page="):
            name = f"communities_page{path.split('=')[1]}.html"
        else:
            name = f"communities/{path.rsplit('/', 1)[1]}.html"
        return open(os.path.join(SNAP, "website", name), encoding="utf-8").read()
    monkeypatch.setattr(scraper, "_fetch", fetch)


def test_the_first_live_pull_becomes_the_starting_copy(tmp_path, monkeypatch, accounts):
    """Nothing ships with the project: the first refresh's pull from the live CRM is kept as the starting copy;
    later pulls never replace it."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from maplecrest import local_api, pipeline
    _serve_saved_site(monkeypatch)
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(accounts), encoding="utf-8")
    monkeypatch.setattr(config, "SIM_CRM_PATH", seed)
    config.sim_seed_path().write_text(os.environ["SNAPSHOT_DIR"], encoding="utf-8")  # the fake live CRM loads from the test data
    monkeypatch.setattr(config, "SNAPSHOTS_DIR", tmp_path / "snapshots")
    monkeypatch.delenv("SNAPSHOT_DIR")
    assert not config.has_copy(config.starting_snapshot())                  # a fresh install: no copy at all
    api = FastAPI()
    api.include_router(local_api.router)
    crm = CRMClient(api_url="http://testserver" + config.LOCAL_API_PREFIX, token=config.LOCAL_API_TOKEN, session=TestClient(api))
    first = pipeline.capture_inputs(crm)
    start = config.starting_snapshot()
    assert start.name.startswith("baseline_") and config.has_copy(start)
    assert json.loads((start / "crm" / "accounts_list.json").read_text()) == json.loads((first / "crm" / "accounts_list.json").read_text())
    import time
    time.sleep(1.1)                                                           # captures are named by the second
    pipeline.capture_inputs(crm)
    assert config.starting_snapshot() == start
    assert [d.name.startswith("baseline_") for d in config.snapshots()].count(True) == 1


def test_capture_a_new_snapshot_and_use_it_as_the_starting_point(tmp_path, monkeypatch, accounts, locations):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from maplecrest import local_api
    _serve_saved_site(monkeypatch)
    remapped, _ = _remap(accounts, seed=3)
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps(remapped), encoding="utf-8")
    monkeypatch.setattr(config, "SIM_CRM_PATH", seed)                    # the CRM to capture: other ids
    api = FastAPI()
    api.include_router(local_api.router)
    crm = CRMClient(api_url="http://testserver" + config.LOCAL_API_PREFIX, token=config.LOCAL_API_TOKEN, session=TestClient(api))

    out = snapshot.capture(tmp_path / "snapshots" / "baseline_2027-01-15", client=crm)
    manifest = json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["counts"] == {"accounts": 121, "contacts": 67, "community_pages": 35}
    assert config.snapshot_date(out) == manifest["captured_at_utc"][:10]
    assert [l.slug for l in scraper.load_snapshot(out)] == [l.slug for l in locations]
    with pytest.raises(FileExistsError):
        snapshot.capture(out, client=crm)
    assert not list((tmp_path / "snapshots").glob("*.partial"))

    # the app starts from it: read mode, refresh, and the simulation seeded from it
    monkeypatch.setenv("SNAPSHOT_DIR", str(out))
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    monkeypatch.setattr(main, "LOCAL_SESSION", TestClient(main.app))
    main.set_mode("read")
    ui = TestClient(main.app)
    try:
        assert f"saved on {manifest['captured_at_utc'][:10]}" in ui.get("/").text
        ui.post("/run")
        # 30 website proposals (29 + the parent's address from the footer); the checks of the CRM's own data also report this test CRM's contacts, which still carry the
        # original account ids (the capture copies contacts unchanged), as contacts on accounts that do not exist
        pending = main.store.list("pending")
        assert sum(p["key"].startswith(("location:", "orphan:", "parent:")) for p in pending) == 30
        assert {p["evidence"]["check"] for p in pending if p["kind"] == "finding"} >= {"contact_no_account"}
        main.set_mode("simulate", "http://testserver/")
        ui.post("/sim/apply-all")
        # every proposal applies (here also the administrators: this test CRM's contacts sit on no account of it)
        assert len(main.store.list("applied")) == sum(p["kind"] != "finding" for p in pending) and not main.store.list("error")
        assert len(main.client.list_accounts()) == 127
        assert {a["account_id"] for a in remapped} <= {a["account_id"] for a in main.client.list_accounts()}
    finally:
        main.set_mode("read")
