"""Step 20f: the local copy of the CRM API behaves like the live one, as far as the evidence shows
(API specification, baseline snapshot = the live CRM's own records, live responses seen while exploring).
Offline: everything runs in-process."""
import copy
import glob
import json
import os
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from maplecrest import apply, classify, config, local_api, resolve, schema
from maplecrest.fake_crm import FakeCRM
from maplecrest.scraper import parse_detail
from maplecrest.store import Store

SNAP = os.path.join(os.path.dirname(__file__), "data", "baseline_saved")
P = config.LOCAL_API_PREFIX
AUTH = {"Authorization": f"Bearer {config.LOCAL_API_TOKEN}"}
ALLIANCE, TIDEWATER, TIDEWATER_SANDUSKY = "0010JMX2VC15Q22TPL", "001FBPQQ4JG5YYUA7F", "00136B6RQBHMMGR0JS"


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    app = FastAPI()
    app.include_router(local_api.router)
    return TestClient(app)


@pytest.fixture(scope="module")
def baseline():
    return json.load(open(f"{SNAP}/crm/accounts_list.json", encoding="utf-8"))


def _types(rec):
    return {k: type(v).__name__ for k, v in rec.items()}


# ---- responses ----
def test_list_envelope_defaults_and_order_match_the_live_api(api, baseline):
    r = api.get(P + "/accounts", headers=AUTH).json()
    assert list(r) == ["data", "page", "page_size", "total"]           # live key order
    assert r["page"] == 1 and r["page_size"] == 50 and r["total"] == 121  # specification default 50
    assert [a["account_id"] for a in r["data"]] == [a["account_id"] for a in baseline[:50]]   # live order: by name
    assert api.get(P + "/contacts", headers=AUTH).json()["page_size"] == 50


def test_records_have_the_live_fields_types_and_formats(api, baseline):
    live = {a["account_id"]: a for a in baseline}
    for a in api.get(P + "/accounts", params={"page_size": 100}, headers=AUTH).json()["data"]:
        assert a == live[a["account_id"]]                               # untouched records are identical
    receipt = api.post(P + "/accounts", headers=AUTH, json={"name": "Test Facility", "parent_id": TIDEWATER, "status": "Active"}).json()
    assert list(receipt) == ["account_id", "message"] and receipt["message"] == "created"   # as live
    new = api.get(f"{P}/accounts/{receipt['account_id']}", headers=AUTH).json()
    assert new["created_by_candidate"] is True and new["lifetime_revenue"] == 0 and new["chow_current_account"] == ""
    assert list(new) == list(baseline[0]) and _types(new) == _types(baseline[0])   # same fields, order and types
    assert schema.ID_RE.match(new["account_id"]) and re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ$", new["updated_at"])
    # an update answers with a receipt, as the live CRM did on the first live write
    upd = api.patch(f"{P}/accounts/{ALLIANCE}", headers=AUTH, json={"status": "Needs Review", "note": "x"}).json()
    assert upd == {"account_id": ALLIANCE, "message": "updated", "fields": ["note", "status"]}
    after = api.get(f"{P}/accounts/{ALLIANCE}", headers=AUTH).json()
    assert list(after) == list(baseline[0]) and re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\dZ$", after["updated_at"])


def test_filters_and_contacts(api, baseline):
    assert api.get(P + "/accounts", params={"parent_id": TIDEWATER}, headers=AUTH).json()["total"] == \
        sum(a["parent_id"] == TIDEWATER for a in baseline)
    assert api.get(P + "/accounts", params={"state": "oh", "page_size": 100}, headers=AUTH).json()["total"] == \
        sum(a["billing_state"] == "OH" for a in baseline)
    assert api.get(P + "/contacts", params={"account_id": "001D1XD4Z4GS3JFT0K"}, headers=AUTH).json()["total"] == 1   # seen live
    c = api.get(P + "/contacts", params={"page_size": 1}, headers=AUTH).json()["data"][0]
    assert api.get(f"{P}/contacts/{c['contact_id']}", headers=AUTH).json() == c
    assert api.get(P + "/contacts", params={"q": c["name"][:5]}, headers=AUTH).json()["total"] >= 1


# ---- strict: what the live CRM may refuse, the copy refuses ----
@pytest.mark.parametrize("body,field", [
    ({"status": "Closed"}, "status"),
    ({"care_type": "Rehab"}, "care_type"),
    ({"phone": "555-1234"}, "phone"),
    ({"billing_zip": "4566"}, "billing_zip"),
    ({"billing_state": "Ohio"}, "billing_state"),
    ({"parent_id": "001AAAAAAAAAAAAAAA"}, "parent_id"),
    ({"chow_current_account": ALLIANCE}, "chow_current_account"),       # itself
    ({"duplicate_of_account": "nope"}, "duplicate_of_account"),
    ({"lifetime_revenue": 0}, "lifetime_revenue"),
    ({"updated_at": "2026-01-01 00:00:00Z"}, "updated_at"),
    ({"website": "x"}, "website"),
    ({"name": 5}, "name"),
])
def test_copy_refuses_bodies_outside_the_known_rules(api, body, field):
    r = api.patch(f"{P}/accounts/{ALLIANCE}", headers=AUTH, json=body)
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail and all(set(d) == {"loc", "msg", "type"} for d in detail)        # HTTPValidationError shape
    assert ["body", field] in [d["loc"] for d in detail]
    assert api.get(f"{P}/accounts/{ALLIANCE}", headers=AUTH).json()["status"] == "Active"   # nothing written


def test_create_requires_a_name_and_errors_have_the_documented_shape(api):
    r = api.post(P + "/accounts", headers=AUTH, json={"status": "Active"})
    assert r.status_code == 422 and r.json()["detail"][0]["loc"] == ["body", "name"]
    assert api.get(P + "/accounts/001DOESNOTEXIST000", headers=AUTH).status_code == 404
    assert api.get(P + "/accounts", headers={"Authorization": "Bearer wrong"}).status_code == 401


# ---- every value the sync can send passes the rules ----
def _every_proposal(baseline):
    locs = [parse_detail(open(f, encoding="utf-8").read(), os.path.basename(f)[:-5]) for f in sorted(glob.glob(f"{SNAP}/website/communities/*.html"))]
    out = list(classify.classify(locs, baseline, "2026-12-06")[0])
    for rev, ar in ((0, 0), (5000, 100)):
        accts = copy.deepcopy(baseline)
        a = next(x for x in accts if x["account_id"] == ALLIANCE)
        a.update(status="Needs Review", lifetime_revenue=rev, outstanding_ar=ar)
        out.append(resolve.build(a, "closed", accts, "2026-12-06", reason="r"))
        out.append(resolve.build(a, "active", accts, "2026-12-06", reason="r"))
        out.append(resolve.build(a, "sold", accts, "2026-12-06", new_parent_id=TIDEWATER))
        out.append(resolve.build(a, "sold", accts, "2026-12-06", new_parent_id=TIDEWATER, existing_id=TIDEWATER_SANDUSKY))
    return out


def test_every_field_and_value_any_proposal_sends_is_allowed(baseline):
    ids = {a["account_id"] for a in baseline}
    seen = {}
    for p in _every_proposal(baseline):
        for op in p["operations"]:
            if op["op"] == "create":
                body = op["fields"]
                assert schema.account_errors(body, ids, creating=True) == [], (p["title"], body)
            elif op["op"] == "update":
                body = {k: (TIDEWATER_SANDUSKY if v == "$new" else v) for k, v in op["set"].items()}
                if op.get("note"):
                    body["note"] = op["note"]
                assert schema.account_errors(body, ids, account_id=op["account_id"]) == [], (p["title"], body)
            else:
                continue
            for k, v in body.items():
                seen.setdefault(k, set()).add(v if k in ("status", "care_type") else "…")
    assert seen["status"] <= set(schema.STATUSES) and seen["care_type"] <= set(schema.CARE_TYPES)
    assert set(seen) <= schema.WRITABLE


def test_apply_refuses_an_invalid_value_before_any_write(tmp_path, baseline):
    crm, store = FakeCRM(baseline), Store(tmp_path / "x.db")
    bad = classify._proposal("location:test", "update", "t", [{"op": "update", "account_id": ALLIANCE,
                             "set": {"status": "Closed"}, "before": {"status": "Active"}, "note": None}], [], [], {})
    store.upsert_proposals([bad], run_id=1)
    with pytest.raises(apply.ApplyBlocked, match="status must be one of"):
        apply.apply_proposal(store, crm, store.list()[0]["id"])
    assert crm.calls == []
