"""Local copy of the customer relationship management (CRM) application programming interface (API).

Simulate mode points the real CRM client at this copy instead of the live CRM, so approvals go through the
exact code that would talk to the live system (HTTP requests, Bearer header, JSON bodies, response
parsing), while the live CRM is never touched. The copy is seeded from the baseline snapshot and saved to
config.SIM_CRM_PATH. It copies what the evidence shows about the live API (checked in tests/test_replica.py): the
documented endpoints and defaults, the list envelope and order seen in live responses, the record format
of the baseline. It is deliberately STRICTER than what is known about the live API: it refuses any body
outside maplecrest.schema, so the simulation fails where the live CRM might. Behaviour nobody has observed
(how `note` is stored, the exact write responses, errors) is checked on the first live write.
"""
import json
import threading
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException

from . import config, schema
from .fake_crm import FakeCRM

_lock = threading.Lock()
router = APIRouter(prefix=config.LOCAL_API_PREFIX)

LIST_FILTERS = {"city": "billing_city", "state": "billing_state", "zip": "billing_zip",
                "street": "billing_street", "parent_id": "parent_id"}


def _baseline_accounts():
    return json.loads((config.sim_seed_dir() / "crm" / "accounts_list.json").read_text(encoding="utf-8"))


def _contacts():
    return json.loads((config.sim_seed_dir() / "crm" / "contacts_list.json").read_text(encoding="utf-8"))


def _crm():
    # Re-read the saved copy on every request, so two app windows see the same data.
    return FakeCRM.load(config.SIM_CRM_PATH, _baseline_accounts(), baseline_contacts=_contacts())


def reset(seed=None):
    """Start the simulation again from `seed`, default the newest saved snapshot (the local copy is test data;
    resetting it never touches the live CRM)."""
    with _lock:
        config.SIM_CRM_PATH.unlink(missing_ok=True)
        FakeCRM.contacts_path(config.SIM_CRM_PATH).unlink(missing_ok=True)
        config.sim_seed_path().write_text(str(Path(seed or config.latest_snapshot()).resolve()), encoding="utf-8")


def _auth(authorization):
    if authorization != f"Bearer {config.LOCAL_API_TOKEN}":
        raise HTTPException(401, "missing or wrong Bearer token")


def _invalid(errs):
    """Error body in the specification's HTTPValidationError shape."""
    raise HTTPException(422, [{"loc": ["body", k], "msg": f"{k} {m}", "type": "value_error"} for k, m in errs])


def _page(rows, page, page_size):
    page, page_size = max(page, 1), min(max(page_size, 1), 100)
    return {"data": rows[(page - 1) * page_size: page * page_size], "page": page, "page_size": page_size, "total": len(rows)}


@router.get("/me")
def me(authorization: str = Header(None)):
    _auth(authorization)
    return {"name": "Local copy of the CRM API", "live": False}


@router.get("/accounts")
def list_accounts(page: int = 1, page_size: int = 50, q: str = "", city: str = "", state: str = "", zip: str = "",
                  street: str = "", parent_id: str = "", authorization: str = Header(None)):
    _auth(authorization)
    given = {"city": city, "state": state, "zip": zip, "street": street, "parent_id": parent_id}
    rows = sorted(_crm().accounts.values(), key=lambda a: (a["name"], a["account_id"]))   # live order: by name
    if q:
        rows = [a for a in rows if q.lower() in (a.get("name") or "").lower()]
    for k, v in given.items():
        if v:
            rows = [a for a in rows if str(a.get(LIST_FILTERS[k]) or "").lower() == v.lower()]
    return _page(rows, page, page_size)


@router.get("/accounts/{account_id}")
def get_account(account_id: str, authorization: str = Header(None)):
    _auth(authorization)
    a = _crm().accounts.get(account_id)
    if a is None:
        raise HTTPException(404, "account not found")
    return a


@router.post("/accounts", status_code=201)
def create_account(fields: dict, authorization: str = Header(None)):
    _auth(authorization)
    with _lock:
        crm = _crm()
        errs = schema.account_errors(fields, set(crm.accounts), creating=True)
        if errs:
            _invalid(errs)
        # the live CRM answers a create with a receipt, not the record (seen on the first live create)
        return {"account_id": crm.create_account(fields)["account_id"], "message": "created"}


@router.patch("/accounts/{account_id}")
def update_account(account_id: str, fields: dict, authorization: str = Header(None)):
    _auth(authorization)
    with _lock:
        crm = _crm()
        if account_id not in crm.accounts:
            raise HTTPException(404, "account not found")
        errs = schema.account_errors(fields, set(crm.accounts), account_id=account_id)
        if errs:
            _invalid(errs)
        crm.update_account(account_id, fields)
        # the live CRM answers an update with a receipt, not the account (seen on the first live write)
        return {"account_id": account_id, "message": "updated", "fields": sorted(fields)}


@router.get("/contacts")
def list_contacts(page: int = 1, page_size: int = 50, account_id: str = "", q: str = "", authorization: str = Header(None)):
    _auth(authorization)
    rows = sorted(_crm().contacts.values(), key=lambda c: c["contact_id"])
    rows = [c for c in rows if (not account_id or c.get("account_id") == account_id)
            and (not q or q.lower() in (c.get("name") or "").lower())]
    return _page(rows, page, page_size)


@router.get("/contacts/{contact_id}")
def get_contact(contact_id: str, authorization: str = Header(None)):
    _auth(authorization)
    c = _crm().contacts.get(contact_id)
    if c is None:
        raise HTTPException(404, "contact not found")
    return c


@router.post("/contacts", status_code=201)
def create_contact(fields: dict, authorization: str = Header(None)):
    _auth(authorization)
    with _lock:
        crm = _crm()
        errs = schema.contact_errors(fields, set(crm.accounts), creating=True)
        if errs:
            _invalid(errs)
        return {"contact_id": crm.create_contact(fields)["contact_id"], "message": "created"}   # as live


@router.patch("/contacts/{contact_id}")
def update_contact(contact_id: str, fields: dict, authorization: str = Header(None)):
    _auth(authorization)
    with _lock:
        crm = _crm()
        if contact_id not in crm.contacts:
            raise HTTPException(404, "contact not found")
        errs = schema.contact_errors(fields, set(crm.accounts))
        if errs:
            _invalid(errs)
        return crm.update_contact(contact_id, fields)
