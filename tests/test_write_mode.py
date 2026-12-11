"""Write mode: off unless MAPLECREST_WRITES_ENABLED=1 in .env (the tests force it off). They never reach the live CRM:
the 'live' CRM in the wiring test is a fake session that serves the local API copy under a made-up address."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from maplecrest import config, pipeline, scraper
from maplecrest.crm import CRMClient, WritesDisabled

FAKE_LIVE = "https://crm.invalid/api/v1"     # .invalid never resolves: nothing can leave the machine


def test_writes_are_off_unless_the_env_turns_them_on_except_for_the_bundled_mock():
    import os, subprocess, sys
    root = Path(__file__).resolve().parent.parent
    on = lambda value, isolated="", api=FAKE_LIVE: subprocess.run(
        [sys.executable, "-c", "from maplecrest import config; print(config.WRITES_ENABLED, config.write_mode_available())"],
        capture_output=True, text=True, cwd=root,
        env={**os.environ, "MAPLECREST_WRITES_ENABLED": value, "MAPLECREST_ISOLATED": isolated, "CRM_API_URL": api}).stdout.split()
    assert on("") == ["False", "False"] and on("0") == ["False", "False"] and on("yes") == ["False", "False"]
    assert on("1") == ["True", "True"] and on("1", isolated="1") == ["True", "False"]
    mock = "http://127.0.0.1:8001/api/v1"        # the bundled mock CRM: on by default, unless turned off
    assert on("", api=mock) == ["True", "True"] and on("0", api=mock) == ["False", "False"]
    assert on("", isolated="1", api=mock) == ["True", "False"]
    assert config.WRITES_ENABLED is False and not config.write_mode_available()
    assert CRMClient(api_url=FAKE_LIVE, token="x", writes_enabled=True).writes_enabled is False


def test_the_app_refuses_write_mode_while_it_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in ("read", "simulate")})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    page = ui.get("/").text
    assert re.search(r'<option value="write"[^>]* disabled', page) and "write (off)" in page
    r = ui.post("/mode", data={"mode": "write", "confirm": "WRITE"})
    assert "Write mode is off" in r.text and main.MODE == "read"
    with pytest.raises(WritesDisabled):
        main.set_mode("write")
    assert main.MODE == "read"


class _FakeLive:
    """Stands in for the live CRM: serves the local API copy under FAKE_LIVE and records every request."""
    def __init__(self, tc):
        self.tc, self.headers, self.calls = tc, {}, []

    def _u(self, url):
        assert url.startswith(FAKE_LIVE), url
        return config.LOCAL_API_PREFIX + url[len(FAKE_LIVE):]

    def _do(self, method, url, params=None, json=None, timeout=None):
        self.calls.append((method, url))
        return self.tc.request(method, self._u(url), params=params, json=json,
                               headers={"Authorization": f"Bearer {config.LOCAL_API_TOKEN}"})

    def get(self, url, **kw):
        return self._do("GET", url, **kw)

    def post(self, url, **kw):
        return self._do("POST", url, **kw)

    def patch(self, url, **kw):
        return self._do("PATCH", url, **kw)


def test_write_mode_when_a_person_turns_it_on(tmp_path, monkeypatch):
    """As if a person turned writes on in .env: switching needs the typed word, write mode decides read mode's
    proposals (one database), and Approve writes through the real client to the (fake) live address."""
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in ("read", "simulate")})
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")                     # isolated: proposals from the saved copy, as a refresh would make
    pipeline.run_once(main.store, scraper.load_snapshot(config.starting_snapshot()), main.client.list_accounts(),
                      contacts=pipeline.contacts_for("read"))
    read_store = main.store
    ui = TestClient(main.app)
    live = _FakeLive(ui)
    monkeypatch.setattr(main, "LIVE_SESSION", live)
    monkeypatch.setattr(config, "API_URL", FAKE_LIVE)
    monkeypatch.setattr(config, "CRM_TOKEN", "test")
    monkeypatch.setattr(config, "WRITES_ENABLED", True)
    monkeypatch.setattr(config, "ISOLATED", False)
    try:
        assert '<option value="write" >write</option>' in ui.get("/").text.replace("  ", " ")
        assert "type WRITE" in ui.post("/mode", data={"mode": "write"}).text and main.MODE == "read"
        assert "type WRITE" in ui.post("/mode", data={"mode": "write", "confirm": "write please"}).text
        r = ui.post("/mode", data={"mode": "write", "confirm": "WRITE"})
        assert main.MODE == "write" and main.store is read_store and "WRITE mode" in r.text
        assert main.client.writes_enabled and not main.client.is_local and main.client.api_url == FAKE_LIVE
        p = next(p for p in main.store.list("pending") if p["kind"] == "reparent")
        page = ui.get(f"/p/{p['id']}").text
        assert "Approve: WRITE to the live CRM" in page and "LIVE CRM (approvals WRITE here)" in page
        r = ui.post(f"/p/{p['id']}/approve", data={"page_mode": "simulate"})
        assert "Not done" in r.text and main.store.get(p["id"])["status"] == "pending"   # a simulation page
        r = ui.post(f"/p/{p['id']}/approve", data={"page_mode": "write"})
        assert "WRITTEN TO THE LIVE CRM" in r.text, r.text[-800:]
        assert main.store.get(p["id"])["status"] == "applied" and main.store.audit_rows(p["id"])
        writes = [c for c in live.calls if c[0] != "GET"]
        assert writes and all(url.startswith(FAKE_LIVE) for _, url in writes)
        ui.post("/mode", data={"mode": "read"})
        assert main.MODE == "read" and main.client.writes_enabled is False    # read mode never writes, even now
    finally:
        monkeypatch.setattr(config, "ISOLATED", True)
        monkeypatch.setattr(config, "WRITES_ENABLED", False)
        main.set_mode("read")


def test_live_simulation_starts_from_a_fresh_read(tmp_path, monkeypatch):
    """Not isolated: Reset simulation reads the website and CRM now (reads only) and starts from that copy."""
    from tests.test_other_starts import _serve_saved_site
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in ("read", "simulate")})
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    monkeypatch.setattr(config, "SNAPSHOTS_DIR", tmp_path / "snapshots")
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    ui = TestClient(main.app)
    live = _FakeLive(ui)
    _serve_saved_site(monkeypatch)
    monkeypatch.setattr(main, "LIVE_SESSION", live)
    monkeypatch.setattr(main, "LOCAL_SESSION", ui)
    monkeypatch.setattr(config, "API_URL", FAKE_LIVE)
    monkeypatch.setattr(config, "CRM_TOKEN", "test")
    monkeypatch.setattr(config, "ISOLATED", False)
    try:
        snap = main._fresh_seed()
        assert snap.name.startswith("capture_") and config.sim_seed_dir() == snap.resolve()
        assert live.calls and all(m == "GET" for m, _ in live.calls)          # reads only
    finally:
        monkeypatch.setattr(config, "ISOLATED", True)
        main.set_mode("read")
