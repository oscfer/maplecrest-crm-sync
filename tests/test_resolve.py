"""Step 20e: settling accounts that are no longer on the Maplecrest website (Resolve), offline.
Writes go to an in-memory FakeCRM, or to the local copy of the CRM API inside the app (in-process)."""
import copy
import json
import os

import pytest

from maplecrest import apply, classify, config, resolve, sop
from maplecrest.fake_crm import FakeCRM
from maplecrest.store import Store

SNAP = os.path.join(os.path.dirname(__file__), "data", "baseline_saved")
MC = "0011CZ13LUCXWFJPHG"          # Maplecrest Senior Living (Parent Account) in this snapshot
DATE = "2026-12-06"
ALLIANCE = "0010JMX2VC15Q22TPL"            # Maplecrest child not on the website, 0 / 0, no successor
TIDEWATER = "001FBPQQ4JG5YYUA7F"           # another operator (parent company account)
TIDEWATER_SANDUSKY = "00136B6RQBHMMGR0JS"  # a facility account under Tidewater
VALID_STATUS = {"Active", "Inactive", "Needs Review"}   # the statuses the CRM allows


@pytest.fixture
def accounts():
    return json.load(open(f"{SNAP}/crm/accounts_list.json", encoding="utf-8"))


def _acct(accounts, aid):
    return next(a for a in accounts if a["account_id"] == aid)


def _flagged(accounts, revenue=0, ar=0):
    """Alliance as if its Needs Review flag had been approved, with the given billing figures."""
    accts = copy.deepcopy(accounts)
    a = _acct(accts, ALLIANCE)
    a.update(status="Needs Review", lifetime_revenue=revenue, outstanding_ar=ar)
    return accts


def _apply(accts, proposal, tmp_path):
    crm, store = FakeCRM(accts), Store(tmp_path / "r.db")
    pid, _ = store.add_resolution(proposal)
    apply.apply_proposal(store, crm, pid)
    return crm, store, pid


def _diff(before, after):
    return {k for k in set(before) | set(after) if before.get(k) != after.get(k)} - {"updated_at", "parent_name"}


# ---- what the pipeline proposes for accounts no longer on the website ----
def test_orphan_with_billing_history_is_never_flagged_only_waits_for_a_decision(tmp_path, accounts):
    accts = copy.deepcopy(accounts)
    _acct(accts, ALLIANCE).update(lifetime_revenue=50000, outstanding_ar=1200)
    p = next(p for p in classify.classify([], accts, DATE)[0] if p["key"] == f"orphan:{ALLIANCE}")
    assert p["kind"] == "orphan-decide" and p["operations"] == [{"op": "decide", "account_id": ALLIANCE}]
    store, crm = Store(tmp_path / "s.db"), FakeCRM(accts)
    store.upsert_proposals([p], run_id=1)
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, store.list("pending")[0]["id"])
    assert crm.calls == [] and store.list()[0]["status"] == "pending"     # nothing written, still waiting


def test_every_status_any_proposal_writes_is_one_the_instructions_allow(accounts):
    import glob
    from maplecrest.scraper import parse_detail
    locs = [parse_detail(open(f, encoding="utf-8").read(), os.path.basename(f)[:-5]) for f in sorted(glob.glob(f"{SNAP}/website/communities/*.html"))]
    written = set()
    for p in classify.classify(locs, accounts, DATE)[0]:
        for op in p["operations"]:
            written |= {v for k, v in {**(op.get("set") or {}), **(op.get("fields") or {})}.items() if k == "status"}
    assert written <= VALID_STATUS


# ---- outcomes ----
def test_closed_sets_inactive_with_the_reason_in_the_note(tmp_path, accounts):
    accts = _flagged(accounts)
    p = resolve.build(_acct(accts, ALLIANCE), "closed", accts, DATE, reason="state license lapsed 2026-10")
    crm, _, _ = _apply(accts, p, tmp_path)
    after = crm.accounts[ALLIANCE]
    assert after["status"] == "Inactive" and "state license lapsed" in after["note"]
    assert _diff(_acct(accts, ALLIANCE), after) == {"status", "note"}


def test_still_maplecrest_puts_a_flagged_account_back_to_active(tmp_path, accounts):
    accts = _flagged(accounts)
    p = resolve.build(_acct(accts, ALLIANCE), "active", accts, DATE, reason="called the facility")
    crm, _, _ = _apply(accts, p, tmp_path)
    assert crm.accounts[ALLIANCE]["status"] == "Active" and crm.accounts[ALLIANCE]["parent_id"] == MC


def test_sold_with_billing_history_and_existing_account_creates_nothing(tmp_path, accounts):
    accts = _flagged(accounts, revenue=90000, ar=3000)
    p = resolve.build(_acct(accts, ALLIANCE), "sold", accts, DATE, new_parent_id=TIDEWATER, existing_id=TIDEWATER_SANDUSKY)
    assert p["kind"] == "resolve-chow" and not any(o["op"] == "create" for o in p["operations"])
    crm, _, _ = _apply(accts, p, tmp_path)
    assert len(crm.accounts) == len(accts)
    assert _diff(_acct(accts, ALLIANCE), crm.accounts[ALLIANCE]) == {"chow_current_account"}   # exactly as it was otherwise
    assert crm.accounts[ALLIANCE]["chow_current_account"] == TIDEWATER_SANDUSKY


def test_sold_with_billing_history_and_no_account_creates_exactly_one_under_the_new_owner(tmp_path, accounts):
    accts = _flagged(accounts, revenue=90000, ar=3000)
    p = resolve.build(_acct(accts, ALLIANCE), "sold", accts, DATE, new_parent_id=TIDEWATER, new_name="Tidewater Care of Alliance")
    crm, store, pid = _apply(accts, p, tmp_path)
    new = [a for a in crm.accounts.values() if a["account_id"] not in {x["account_id"] for x in accts}]
    assert len(new) == 1 and new[0]["parent_id"] == TIDEWATER and new[0]["name"] == "Tidewater Care of Alliance"
    assert new[0]["status"] == "Active" and "lifetime_revenue" not in p["operations"][0]["fields"]
    assert _diff(_acct(accts, ALLIANCE), crm.accounts[ALLIANCE]) == {"chow_current_account"}
    assert crm.accounts[ALLIANCE]["chow_current_account"] == new[0]["account_id"]
    # a retry after a crash between the two writes does not create a second account
    crm.accounts[ALLIANCE]["chow_current_account"] = ""
    store.set_status(pid, "error", "simulated crash")
    store.set_result(pid, {})
    apply.apply_proposal(store, crm, pid)
    assert len(crm.accounts) == len(accts) + 1


def test_sold_without_billing_history_is_re_parented(tmp_path, accounts):
    accts = _flagged(accounts)
    p = resolve.build(_acct(accts, ALLIANCE), "sold", accts, DATE, new_parent_id=TIDEWATER)
    assert p["kind"] == "resolve-reparent"
    crm, _, _ = _apply(accts, p, tmp_path)
    after = crm.accounts[ALLIANCE]
    assert after["parent_id"] == TIDEWATER and after["status"] == "Active" and len(crm.accounts) == len(accts)


def test_sold_without_billing_history_to_an_existing_account_marks_a_duplicate(tmp_path, accounts):
    accts = _flagged(accounts)
    p = resolve.build(_acct(accts, ALLIANCE), "sold", accts, DATE, new_parent_id=TIDEWATER, existing_id=TIDEWATER_SANDUSKY)
    crm, _, _ = _apply(accts, p, tmp_path)
    after = crm.accounts[ALLIANCE]
    assert after["duplicate_of_account"] == TIDEWATER_SANDUSKY and after["status"] == "Inactive"


def test_revenue_appearing_after_review_blocks_a_re_parent(tmp_path, accounts):
    accts = _flagged(accounts)
    p = resolve.build(_acct(accts, ALLIANCE), "sold", accts, DATE, new_parent_id=TIDEWATER)
    crm, store = FakeCRM(accts), Store(tmp_path / "b.db")
    crm.accounts[ALLIANCE].update(lifetime_revenue=10, outstanding_ar=10)     # billing history appears meanwhile
    pid, _ = store.add_resolution(p)
    with pytest.raises(apply.ApplyBlocked):
        apply.apply_proposal(store, crm, pid)
    assert crm.accounts[ALLIANCE]["parent_id"] == MC


# ---- invalid submits ----
@pytest.mark.parametrize("kw,msg", [
    ({"outcome": ""}, "Choose what happened"),
    ({"outcome": "sold"}, "new owner's parent company"),
    ({"outcome": "sold", "new_parent_id": ALLIANCE}, "new owner's parent company"),
    ({"outcome": "sold", "new_parent_id": TIDEWATER, "existing_id": ALLIANCE}, "is not under"),
    ({"outcome": "closed"}, "how you know"),
    ({"outcome": "active"}, "how you know"),
])
def test_a_submit_that_leaves_the_account_undecided_is_refused(accounts, kw, msg):
    accts = _flagged(accounts)
    kw = dict(kw)
    with pytest.raises(resolve.InvalidResolution, match=msg):
        resolve.build(_acct(accts, ALLIANCE), kw.pop("outcome"), accts, DATE, **kw)


def test_still_maplecrest_is_refused_for_an_account_that_is_not_flagged(accounts):
    with pytest.raises(resolve.InvalidResolution, match="only for an account flagged"):
        resolve.build(_acct(accounts, ALLIANCE), "active", accounts, DATE, reason="x")


# ---- refreshes and the review queue ----
def test_refresh_keeps_a_resolution_and_hides_the_item_it_settles(tmp_path, accounts):
    accts = copy.deepcopy(accounts)
    _acct(accts, ALLIANCE).update(lifetime_revenue=50000, outstanding_ar=1200)
    store = Store(tmp_path / "q.db")
    store.upsert_proposals(classify.classify([], accts, DATE)[0], run_id=1)
    item = next(p for p in store.list() if p["key"] == f"orphan:{ALLIANCE}")
    pid, _ = store.add_resolution(resolve.build(_acct(accts, ALLIANCE), "closed", accts, DATE, reason="closed in October"))
    assert store.get(item["id"])["status"] == "superseded"
    store.upsert_proposals(classify.classify([], accts, DATE)[0], run_id=2)          # daily refresh
    assert store.get(pid)["status"] == "pending" and store.get(item["id"])["status"] == "superseded"
    store.set_status(pid, "rejected")                                                # the person changes their mind
    store.upsert_proposals(classify.classify([], accts, DATE)[0], run_id=3)
    assert store.get(item["id"])["status"] == "pending"                              # the item is back


def test_review_app_reject_with_note_and_resolve_flow(tmp_path, monkeypatch):
    """In simulate mode, through the app: reject Coldwater with a note; approve Alliance's flag, try an empty
    Resolve (refused), resolve it as closed, approve: Inactive. Everything through the local API copy."""
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    monkeypatch.setattr(main, "LOCAL_SESSION", TestClient(main.app))
    main.set_mode("simulate", "http://testserver/")
    ui = TestClient(main.app)
    try:
        by_key = {p["key"]: p for p in main.store.list("pending")}
        coldwater = by_key["orphan:0011VZTD9ANMBFV04U"]
        r = ui.post(f"/p/{coldwater['id']}/reject", data={"reason": "called them: still Maplecrest", "note_on_account": "1", "page_mode": main.MODE})
        assert "added as a note" in r.text
        assert "still Maplecrest" in main.client.get_account("0011VZTD9ANMBFV04U")["note"]
        assert main.client.get_account("0011VZTD9ANMBFV04U")["status"] == "Active"

        flag = by_key[f"orphan:{ALLIANCE}"]
        ui.post(f"/p/{flag['id']}/approve", data={"page_mode": main.MODE})
        assert main.client.get_account(ALLIANCE)["status"] == "Needs Review"
        assert "waiting for a person" in ui.get("/").text
        form = ui.get(f"/resolve/{ALLIANCE}").text
        assert "What happened?" in form and 'value="sold"' in form and 'value="active"' in form
        assert "Resolve this account" in ui.get(f"/p/{flag['id']}").text
        assert "Nothing to resolve" in ui.get("/resolve/00136B6RQBHMMGR0JS").text   # not a Maplecrest account
        r = ui.post(f"/resolve/{ALLIANCE}", data={"outcome": "", "page_mode": main.MODE})
        assert "Not saved: Choose what happened" in r.text
        r = ui.post(f"/resolve/{ALLIANCE}", data={"outcome": "closed", "reason": "closed per state license", "page_mode": main.MODE}, follow_redirects=False)
        pid = int(r.headers["location"].split("/p/")[1].split("?")[0])
        assert main.client.get_account(ALLIANCE)["status"] == "Needs Review"     # nothing written before approval
        ui.post(f"/p/{pid}/approve", data={"page_mode": main.MODE})
        assert main.client.get_account(ALLIANCE)["status"] == "Inactive"
        assert "waiting for a person" not in ui.get("/").text
        # the full-simulation report lists each proposal by location, with change tags and sortable columns
        ui.post("/sim/apply-all")
        rep = ui.get("/sim/report").text
        assert 'class="sortable rep"' in rep and 'class="tfilter"' in rep and '<span class="tag">Re-parent</span>' in rep
        assert ">Maplecrest of Kettering</a>" in rep
        # a second Simulate ALL has nothing to apply, but the report still shows the whole simulation
        again = ui.post("/sim/apply-all").text
        assert "nothing was pending" in again and ">Maplecrest of Kettering</a>" in again
        assert again.count('<tr>\n <td data-v=') == rep.count('<tr>\n <td data-v=') > 25
    finally:
        main.set_mode("read")
