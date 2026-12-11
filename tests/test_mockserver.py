"""The mock website and CRM (mockserver/): pages, paging, the API's token check, and the real scraper and CRM
client reading from it over HTTP."""
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from maplecrest import config, scraper, site
from maplecrest.crm import CRMClient
from mockserver.app import DEFAULT_SEED, create_app

AUTH = {"Authorization": "Bearer demo-token"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "x")   # create_app moves it; restored after the test
    return create_app(DEFAULT_SEED, state_dir=tmp_path)


@pytest.fixture
def client(app):
    return TestClient(app)


@pytest.fixture
def live(app, monkeypatch):
    """The mock on a real local port, with isolation off (as in live mode)."""
    monkeypatch.setattr(config, "ISOLATED", False)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


def test_pages(client):
    assert client.get("/").status_code == 200
    assert client.get("/about").status_code == 200
    slug = sorted(site.find_slugs(client.get("/communities?page=1").text))[0]
    r = client.get(f"/communities/{slug}")
    assert r.status_code == 200 and "<h1" in r.text
    assert client.get("/communities/no-such-place").status_code == 404
    assert client.get("/communities/..%2Fhome").status_code == 404


def test_directory_past_the_end_repeats_the_last_page(client):
    first = client.get("/communities?page=1").text
    assert site.page_info(first)[0] == 1
    last_n = site.page_info(first)[1]
    last = client.get(f"/communities?page={last_n}").text
    assert site.page_info(last) == (last_n, last_n)
    assert client.get(f"/communities?page={last_n + 5}").text == last
    assert client.get("/communities?page=0").text == first
    assert client.get("/communities").text == first


def test_api_needs_a_bearer_token(client):
    assert client.get("/api/v1/accounts").status_code == 401
    assert client.get("/api/v1/accounts", headers={"Authorization": "Bearer "}).status_code == 401
    assert client.get("/api/v1/accounts", headers={"Authorization": "Basic abc"}).status_code == 401
    assert client.get("/api/v1/accounts", headers=AUTH).status_code == 200


def test_list_accounts_and_contacts(client):
    d = client.get("/api/v1/accounts?page_size=2", headers=AUTH).json()
    assert len(d["data"]) == 2 and d["total"] > 2 and d["page_size"] == 2
    assert client.get("/api/v1/contacts?page_size=1", headers=AUTH).json()["data"]
    assert client.get("/api/v1/accounts/nope", headers=AUTH).status_code == 404


def test_writes_stay_out_of_the_seed(client, tmp_path):
    before = (DEFAULT_SEED / "crm" / "accounts_list.json").read_bytes()
    acct = client.get("/api/v1/accounts?page_size=1", headers=AUTH).json()["data"][0]
    r = client.patch(f"/api/v1/accounts/{acct['account_id']}", headers=AUTH, json={"phone": "(555) 010-0000"})
    assert r.status_code == 200
    assert client.get(f"/api/v1/accounts/{acct['account_id']}", headers=AUTH).json()["phone"] == "(555) 010-0000"
    assert (DEFAULT_SEED / "crm" / "accounts_list.json").read_bytes() == before
    assert (tmp_path / "sim_crm.json").exists()


def test_crm_browser_page(client):
    r = client.get("/crm/demo-token/accounts")
    assert r.status_code == 200 and "Accounts (" in r.text
    name = client.get("/api/v1/accounts?page_size=1", headers=AUTH).json()["data"][0]["name"]
    assert name in r.text


def test_scraper_and_crm_client_read_from_the_mock(live):
    found = scraper.scrape(base=live)
    assert len(found) == len(scraper.load_snapshot(DEFAULT_SEED))
    crm = CRMClient(api_url=live + "/api/v1", token="demo-token")
    accounts = crm.list_accounts()
    assert len(accounts) > 100
    assert crm.get_account(accounts[0]["account_id"])["name"] == accounts[0]["name"]
    assert crm.list_contacts()
    with pytest.raises(Exception):    # a non-local API is read only
        crm.update_account(accounts[0]["account_id"], {"phone": "x"})
