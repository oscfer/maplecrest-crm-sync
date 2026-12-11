"""In-memory stand-in for the CRM client, seeded from the baseline snapshot.

Used by tests and by simulate mode, so the real apply code can run without touching the live CRM.
With `path`, its state is saved to a JSON file after every write (so the review app survives restarts).
"""
import copy
import datetime
import itertools
import json
from pathlib import Path

from .schema import ACCOUNT_FIELDS, CONTACT_FIELDS


def _now():
    """Same format as the real CRM's updated_at (e.g. '2026-01-01 12:00:00Z'), in UTC."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


class FakeCRM:
    writes_enabled = True  # writes only ever reach this copy (tests, and the data behind the local API copy)
    is_simulation = True

    def __init__(self, accounts, path=None, id_prefix="001SIM", contacts=None):
        self.accounts = {a["account_id"]: copy.deepcopy(a) for a in accounts}
        self.contacts = {c["contact_id"]: copy.deepcopy(c) for c in (contacts or [])}
        self._contact_ids = itertools.count(sum(1 for c in self.contacts if c.startswith("003SIM")) + 1)
        self.calls = []
        self.path = Path(path) if path else None
        self.id_prefix = id_prefix
        n = sum(1 for a in self.accounts if a.startswith(id_prefix))
        self._ids = itertools.count(n + 1)

    @classmethod
    def load(cls, path, baseline_accounts, id_prefix="001SIM", baseline_contacts=None):
        """Resume a saved simulation, or start fresh from the baseline. Contacts live next to the accounts."""
        path = Path(path)
        accounts = json.loads(path.read_text(encoding="utf-8")) if path.exists() else baseline_accounts
        cpath = cls.contacts_path(path)
        contacts = json.loads(cpath.read_text(encoding="utf-8")) if cpath.exists() else (baseline_contacts or [])
        return cls(accounts, path, id_prefix, contacts)

    @staticmethod
    def contacts_path(path):
        return Path(path).with_name(Path(path).stem + "_contacts.json")

    def _save(self):
        if self.path:
            self.path.write_text(json.dumps(list(self.accounts.values()), indent=1), encoding="utf-8")
            self.contacts_path(self.path).write_text(json.dumps(list(self.contacts.values()), indent=1), encoding="utf-8")

    def list_accounts(self, **filters):
        out = list(self.accounts.values())
        for k, v in filters.items():
            if v:
                field = {"zip": "billing_zip", "street": "billing_street", "city": "billing_city", "state": "billing_state"}.get(k, k)
                out = [a for a in out if str(a.get(field, "")) == str(v)]
        return copy.deepcopy(out)

    def get_account(self, account_id):
        return copy.deepcopy(self.accounts[account_id])

    def _guard(self):
        if not self.writes_enabled:
            from .crm import WritesDisabled
            raise WritesDisabled("This copy is read-only.")

    def create_account(self, fields):
        self._guard()
        self.calls.append(("POST", fields))
        new_id = f"{self.id_prefix}{next(self._ids):012d}"
        parent = self.accounts.get(fields.get("parent_id"), {})
        # Every field of a live record, in the live order; fields not sent are empty (money 0).
        rec = {k: ("" if k not in ("lifetime_revenue", "outstanding_ar") else 0) for k in ACCOUNT_FIELDS}
        rec.update(fields)
        rec.update(account_id=new_id, parent_name=parent.get("name", ""), created_by_candidate=True, updated_at=_now())
        self.accounts[new_id] = rec
        self._save()
        return copy.deepcopy(rec)

    def update_account(self, account_id, fields):
        self._guard()
        self.calls.append(("PATCH", account_id, fields))
        rec = self.accounts[account_id]
        rec.update(fields)
        if "parent_id" in fields:
            rec["parent_name"] = self.accounts.get(fields["parent_id"], {}).get("name", "")
        rec["updated_at"] = _now()
        self._save()
        return copy.deepcopy(rec)

    # ---- contacts ----
    def list_contacts(self, **filters):
        out = list(self.contacts.values())
        for k, v in filters.items():
            if v:
                out = [c for c in out if str(c.get(k, "")) == str(v)]
        return copy.deepcopy(out)

    def get_contact(self, contact_id):
        return copy.deepcopy(self.contacts[contact_id])

    def create_contact(self, fields):
        self._guard()
        self.calls.append(("POST contact", fields))
        new_id = f"003SIM{next(self._contact_ids):012d}"
        rec = {k: (True if k == "is_active" else "") for k in CONTACT_FIELDS}
        rec.update(fields)
        rec.update(contact_id=new_id, created_by_candidate=True, updated_at=_now())
        self.contacts[new_id] = rec
        self._save()
        return copy.deepcopy(rec)

    def update_contact(self, contact_id, fields):
        self._guard()
        self.calls.append(("PATCH contact", contact_id, fields))
        rec = self.contacts[contact_id]
        rec.update(fields)
        rec["updated_at"] = _now()
        self._save()
        return copy.deepcopy(rec)
