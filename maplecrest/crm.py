"""Thin client for the customer relationship management (CRM) application programming interface (API).

Reads (GET) are retried on failure. Writes (POST/PATCH) are never retried. Writes are refused unless
the client points at the review app's LOCAL COPY of the CRM API (simulate mode). Writes to the live CRM
need config.WRITES_ENABLED, which is hard-coded False: code cannot turn it on; a person edits that line.
Even then, only a client made with writes_enabled=True (the app's write mode) writes to the live CRM.
"""
import time
from urllib.parse import urlparse

import requests

from . import config


class WritesDisabled(RuntimeError):
    pass


class LiveAccessBlocked(RuntimeError):
    """Raised for any request to the live CRM while the project runs isolated (config.ISOLATED)."""


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "testserver"}   # testserver = in-process test client


def is_local_api(url):
    """True only for the review app's own local copy of the CRM API (never the live CRM)."""
    u = urlparse(url)
    return u.hostname in LOCAL_HOSTS and u.path.rstrip("/").endswith(config.LOCAL_API_PREFIX)


class CRMClient:
    def __init__(self, api_url=None, token=None, writes_enabled=None, session=None):
        self.api_url = (api_url or config.API_URL).rstrip("/")
        self.is_local = is_local_api(self.api_url)
        # Local copy: writes on unless turned off. Live CRM: only when the caller asks (write mode) AND
        # config.WRITES_ENABLED is True; code cannot turn that on.
        self.writes_enabled = (self.is_local and writes_enabled is not False) or \
                              (not self.is_local and config.WRITES_ENABLED and writes_enabled is True)
        self.is_simulation = self.is_local
        self.s = session or requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token or config.CRM_TOKEN}"

    # ---- reads ----
    def _get(self, path, params=None):
        if config.ISOLATED and not self.is_local:
            raise LiveAccessBlocked(f"Isolated: no requests to the live CRM ({self.api_url}).")
        last = None
        for attempt in range(config.GET_RETRIES):
            try:
                r = self.s.get(self.api_url + path, params=params, timeout=config.HTTP_TIMEOUT)
                if r.status_code >= 500:
                    raise requests.HTTPError(f"{r.status_code} {r.text[:200]}")
                r.raise_for_status()
                return r.json()
            except (requests.ConnectionError, requests.Timeout, requests.HTTPError) as e:
                last = e
                if isinstance(e, requests.HTTPError) and e.response is not None and e.response.status_code < 500:
                    raise
                time.sleep(1.5 * (attempt + 1))
        raise last

    def _list(self, path, **filters):
        """Every row, page by page. No size limit: it stops at the total the API reports, or at an empty page."""
        rows, page, pages = [], 1, 1
        while page <= pages:
            d = self._get(path, {**filters, "page": page, "page_size": config.PAGE_SIZE})
            rows += d["data"]
            if len(rows) >= d["total"]:
                return rows
            if not d["data"]:     # the API says there are more rows but sends none: never treat that as "no rows"
                raise RuntimeError(f"{path}: the API reports {d['total']} rows but page {page} came back empty "
                                   f"after {len(rows)}; nothing is used from this read.")
            pages = -(-d["total"] // max(len(d["data"]), 1)) + 1   # the pages the total needs, plus one spare
            page += 1
        raise RuntimeError(f"{path}: {len(rows)} rows after {pages} pages, but the API reports {d['total']}")

    def list_accounts(self, **filters):
        return self._list("/accounts", **filters)

    def get_account(self, account_id):
        return self._get(f"/accounts/{account_id}")

    def list_contacts(self, **filters):
        return self._list("/contacts", **filters)

    def get_contact(self, contact_id):
        return self._get(f"/contacts/{contact_id}")

    # ---- writes (guarded, never retried) ----
    def _guard(self):
        if config.ISOLATED and not self.is_local:
            raise LiveAccessBlocked(f"Isolated: no requests to the live CRM ({self.api_url}).")
        if not self.writes_enabled:
            raise WritesDisabled(f"Writes refused: {self.api_url} is not the local copy of the CRM API, and this "
                                 "client may not write to the live CRM (only write mode may, with WRITES_ENABLED on).")

    def create_account(self, fields):
        self._guard()
        r = self.s.post(self.api_url + "/accounts", json=fields, timeout=config.HTTP_TIMEOUT)
        r.raise_for_status()
        acct = _unwrap(r.json())
        if not acct.get("account_id"):
            raise RuntimeError(f"create returned no account_id: {r.text[:300]}")
        return acct

    def update_account(self, account_id, fields):
        self._guard()
        r = self.s.patch(f"{self.api_url}/accounts/{account_id}", json=fields, timeout=config.HTTP_TIMEOUT)
        r.raise_for_status()
        return _unwrap(r.json())


def _contact_writes(cls):
    def create_contact(self, fields):
        self._guard()
        r = self.s.post(self.api_url + "/contacts", json=fields, timeout=config.HTTP_TIMEOUT)
        r.raise_for_status()
        c = _unwrap(r.json())
        if not c.get("contact_id"):
            raise RuntimeError(f"create returned no contact_id: {r.text[:300]}")
        return c

    def update_contact(self, contact_id, fields):
        self._guard()
        r = self.s.patch(f"{self.api_url}/contacts/{contact_id}", json=fields, timeout=config.HTTP_TIMEOUT)
        r.raise_for_status()
        return _unwrap(r.json())
    cls.create_contact, cls.update_contact = create_contact, update_contact
    return cls


def _unwrap(body):
    """The spec does not document write responses; accept a bare account or {"data": account}."""
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"]
    return body


_contact_writes(CRMClient)   # contact writes: same guard, never retried
