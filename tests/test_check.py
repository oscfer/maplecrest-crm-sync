"""Check the CRM: each difference from the starting copy is the app's write or someone else's."""
import json

from maplecrest import check


def _row(pid, op, rid, after):
    return {"proposal_id": pid, "op": op, "account_id": rid, "after": json.dumps(after), "at": "2026-12-07T20:00:00Z"}


def test_differences_are_marked_by_who_made_them():
    base = [{"account_id": "001A", "name": "A", "phone": "1", "status": "Active", "updated_at": "x"},
            {"account_id": "001B", "name": "B", "phone": "2", "status": "Active", "updated_at": "x"},
            {"account_id": "001C", "name": "C", "phone": "3", "status": "Active", "updated_at": "x"}]
    now = [{"account_id": "001A", "name": "A", "phone": "9", "status": "Active", "updated_at": "y"},   # the app's write
           {"account_id": "001B", "name": "B", "phone": "2", "status": "Inactive", "updated_at": "y"},  # someone else
           {"account_id": "001C", "name": "C", "phone": "3", "status": "Active", "updated_at": "x"},    # the app's write, undone
           {"account_id": "001N", "name": "N", "phone": "", "status": "Active", "updated_at": "y"}]     # created by the app
    audit = [_row(1, "update", "001A", {"phone": "9"}), _row(2, "update", "001C", {"phone": "8"}),
             _row(3, "create", "001N", {"name": "N"}), _row(4, "reject", "001B", None)]
    r = check.check(base, now, [], [], audit)
    got = {(c["id"], c["field"]): c["by_app"] for c in r["changes"]}
    assert got == {("001A", "phone"): True, ("001B", "status"): False, ("001N", None): True}
    assert [(l["id"], l["field"], l["wrote"], l["now"]) for l in r["lost"]] == [("001C", "phone", "8", "3")]
    assert r["by_app"] == 2 and r["outside"] == 1 and not r["missing"]


def test_contacts_too():
    base = [{"contact_id": "003A", "name": "P", "email": "a@x", "is_active": True}]
    now = [{"contact_id": "003A", "name": "P", "email": "b@x", "is_active": True},
           {"contact_id": "003N", "name": "Q", "email": "", "is_active": True}]
    audit = [_row(1, "contact-create", "003N", {"name": "Q"})]
    r = check.check([], [], base, now, audit)
    assert {(c["id"], c["field"]): c["by_app"] for c in r["changes"]} == {("003A", "email"): False, ("003N", None): True}
