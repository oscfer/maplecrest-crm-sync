"""Setup for any user and any starting state (website module, paging without a size limit, captures, the
simulation's starting point, the installer, one shared database) and the reasoning the app shows for each
proposal. Offline: pages and CRM data are served in-process."""
import json
import os
import re
import sys
from pathlib import Path

import pytest

from maplecrest import classify, config, local_api, pipeline, rules, scraper, site
from maplecrest.crm import CRMClient

ROOT = Path(__file__).resolve().parent.parent
SNAP = ROOT / "tests" / "data" / "baseline_saved"
DATE = "2026-12-06"


@pytest.fixture(scope="module")
def accounts():
    return json.loads((SNAP / "crm" / "accounts_list.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def proposals(accounts):
    ps, _ = classify.classify(scraper.load_snapshot(SNAP), accounts, DATE)
    return {p["key"]: p for p in ps}


@pytest.fixture(scope="module")
def locations_contacts_run():
    """Every proposal and finding on the saved snapshot, with its contacts read."""
    accounts = json.loads((SNAP / "crm" / "accounts_list.json").read_text(encoding="utf-8"))
    contacts = json.loads((SNAP / "crm" / "contacts_list.json").read_text(encoding="utf-8"))
    return classify.classify(scraper.load_snapshot(SNAP), accounts, DATE, contacts)[0]


def _serve_saved_site(monkeypatch, pages=None):
    """Serve the saved website pages as if they were live; `pages` overrides some of them."""
    pages = pages or {}

    def fetch(session, url):
        path = url[len(config.SITE_URL):] or "/"
        if path in pages:
            return pages[path]
        if path == "/":
            name = "home.html"
        elif path == "/about":
            name = "about.html"
        elif path.startswith("/communities?page="):
            name = f"communities_page{path.split('=')[1]}.html"
        else:
            name = f"communities/{path.rsplit('/', 1)[1]}.html"
        return (SNAP / "website" / name).read_text(encoding="utf-8")
    monkeypatch.setattr(scraper, "_fetch", fetch)


# ---- everything website-specific lives in maplecrest/site.py ----
def test_site_module_reads_the_saved_pages():
    page1 = (SNAP / "website" / "communities_page1.html").read_text(encoding="utf-8")
    assert site.page_info(page1) == (1, 3)
    assert site.find_slugs(page1)
    slug = "maplecrest-of-tiffin"
    rec = site.parse_community((SNAP / "website" / "communities" / f"{slug}.html").read_text(encoding="utf-8"), slug)
    assert rec["name"] == "Maplecrest of Tiffin" and rec["state"] == "OH"


def test_scraper_follows_pages_until_the_last_one_with_no_page_limit(monkeypatch):
    """A directory with more pages than before is read to its end: the scraper stops on "Page N of N"."""
    page3 = (SNAP / "website" / "communities_page3.html").read_text(encoding="utf-8")
    more = {f"/communities?page={n}": page3.replace("Page 3 of 3", f"Page {n} of 7") for n in range(1, 8)}
    asked = []
    _serve_saved_site(monkeypatch, more)
    inner = scraper._fetch
    monkeypatch.setattr(scraper, "_fetch", lambda s, url: asked.append(url) or inner(s, url))
    scraper.scrape()
    assert sum("communities?page=" in u for u in asked) == 7


# ---- the CRM is read whole, whatever its size ----
class _Pages:
    """A fake HTTP session serving `total` accounts, in pages of the size asked for."""
    def __init__(self, total):
        self.total, self.calls, self.headers = total, 0, {}

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        start = (params["page"] - 1) * params["page_size"]
        rows = [{"account_id": f"A{i}"} for i in range(start, min(start + params["page_size"], self.total))]
        body = {"data": rows, "total": self.total}
        return type("R", (), {"status_code": 200, "text": "", "json": lambda self: body,
                              "raise_for_status": lambda self: None})()


@pytest.mark.parametrize("total", [0, 99, 5_000, 12_345])
def test_crm_list_reads_every_page_beyond_5000(total):
    s = _Pages(total)
    client = CRMClient(api_url=f"http://127.0.0.1:1{config.LOCAL_API_PREFIX}", token="t", session=s)
    rows = client.list_accounts()
    assert len(rows) == total and len({r["account_id"] for r in rows}) == total
    assert s.calls == max(1, -(-total // config.PAGE_SIZE))


# ---- live refresh saves its inputs; the simulation starts from the newest saved data ----
class _CRM:
    def __init__(self, accounts):
        self.accounts = accounts

    def list_accounts(self, **_):
        return self.accounts

    def list_contacts(self, **_):
        return []


def _old_capture(dirpath, when):
    (dirpath / "crm").mkdir(parents=True)
    (dirpath / "crm" / "accounts_list.json").write_text("[]", encoding="utf-8")
    (dirpath / "MANIFEST.json").write_text(json.dumps({"captured_at_utc": when}), encoding="utf-8")


def test_capture_saves_inputs_and_keeps_only_the_newest(tmp_path, monkeypatch, accounts):
    monkeypatch.setattr(config, "SNAPSHOTS_DIR", tmp_path)
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "state" / "sim_crm.json")
    monkeypatch.setattr(config, "KEEP_CAPTURES", 2)
    monkeypatch.delenv("SNAPSHOT_DIR", raising=False)          # this test is about the newest copy
    (tmp_path / "state").mkdir()
    for i in range(3):
        _old_capture(tmp_path / f"capture_2026-01-0{i + 1}T000000Z", f"2026-01-0{i + 1}T00:00:00+00:00")
    _old_capture(tmp_path / "baseline_2025-01-01", "2025-01-01T00:00:00+00:00")
    _serve_saved_site(monkeypatch)
    out = pipeline.capture_inputs(_CRM(accounts))
    assert (out / "crm" / "accounts_list.json").exists() and len(scraper.load_snapshot(out)) == 35
    left = sorted(d.name for d in tmp_path.iterdir() if d.name != "state")
    assert left == ["baseline_2025-01-01", "capture_2026-01-03T000000Z", out.name]   # baseline_* is never removed
    assert config.latest_snapshot() == out


def test_simulation_starts_from_the_newest_snapshot_and_reset_restarts_it(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SNAPSHOTS_DIR", tmp_path / "snaps")
    monkeypatch.setattr(config, "SIM_CRM_PATH", tmp_path / "sim_crm.json")
    monkeypatch.delenv("SNAPSHOT_DIR", raising=False)
    older, newer = tmp_path / "snaps" / "baseline_a", tmp_path / "snaps" / "capture_b"
    _old_capture(older, "2026-01-01T00:00:00+00:00")
    _old_capture(newer, "2026-02-01T00:00:00+00:00")
    local_api.reset()
    assert config.sim_seed_dir() == newer.resolve()
    assert config.reference_dir("simulate") == newer.resolve()
    (tmp_path / "sim_crm.json").write_text("{}", encoding="utf-8")
    local_api.reset(older)
    assert config.sim_seed_dir() == older.resolve() and not (tmp_path / "sim_crm.json").exists()


# ---- the schedule and the app share one database ----
def test_scheduled_run_and_review_app_use_the_same_database():
    assert config.STATE_DBS["read"] == config.LIVE_DB
    assert config.STATE_DBS["simulate"] != config.LIVE_DB


# ---- setup for a new user ----
def test_installer_saves_the_token_and_keeps_other_settings(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT))
    try:
        import install
    finally:
        sys.path.remove(str(ROOT))
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nCRM_TOKEN=old\n", encoding="utf-8")
    monkeypatch.setattr(install, "ENV_FILE", env)
    install.save_token("néw-tøken")
    assert env.read_text(encoding="utf-8") == "OTHER=1\nCRM_TOKEN=néw-tøken\n"
    assert install.has_token()


def test_check_command_reports_the_starting_copy(capsys):
    from maplecrest.__main__ import main
    main(["check"])
    out = capsys.readouterr().out
    assert "starting copy: baseline_saved, pulled from the live CRM on unknown date" in out
    assert "parent account found" in out


@pytest.mark.parametrize("name", ["run-app.sh", "run-app.command", "run-app.bat"])
def test_every_launcher_starts_the_app_and_installs_if_needed(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    assert ("install.py" in text and "-m maplecrest app" in text) or "./run-app.sh" in text   # macOS hands over to run-app.sh
    assert "-m maplecrest app" in (ROOT / "run-app.sh").read_text(encoding="utf-8") and "maplecrest.pipeline" not in text


# ---- the reasoning behind each proposal ----
def test_every_rule_says_what_it_is_why_and_who_decided(proposals):
    for key, r in rules.RULES.items():
        assert r["title"] and r["rule"] and r["why"] and r["decided_by"] in rules.DECIDED_BY, key
    for p in proposals.values():
        keys = rules.for_proposal(p["kind"], p["operations"], p["evidence"])     # the fallback for older proposals
        assert keys and set(keys) <= set(rules.RULES), p["key"]


def test_every_proposal_records_the_rules_that_decided_it(locations_contacts_run):
    """The deciding code records each rule where it applies it; the page shows that list, never a reconstruction."""
    for p in locations_contacts_run:
        recorded = p["evidence"].get("rules")
        assert recorded and set(recorded) <= set(rules.RULES), p["key"]
        assert rules.applied(p) == recorded
    by_key = {p["key"]: p for p in locations_contacts_run}
    assert by_key["location:maplecrest-of-owosso"]["evidence"]["rules"][:3] == ["match_address", "duplicates", "survivor_order"]
    assert "contacts_follow" in by_key["location:maplecrest-of-owosso"]["evidence"]["rules"]
    assert "chow_rule" in by_key["location:maplecrest-of-tiffin"]["evidence"]["rules"]
    assert "administrator" in next(p for p in locations_contacts_run if p["kind"] == "create")["evidence"]["rules"]


def test_a_stored_proposal_without_recorded_rules_falls_back():
    p = {"kind": "orphan-review", "operations": [], "evidence": {}}
    assert rules.applied(p) == ["orphan_needs_review"]


def test_kettering_ladder_shows_where_each_candidate_lost(proposals):
    p = proposals["location:maplecrest-of-kettering"]
    assert "survivor_order" in rules.for_proposal(p["kind"], p["operations"], p["evidence"])
    ladder = {r["account_id"]: r["result"] for r in p["evidence"]["survivor"]["ladder"]}
    assert ladder.pop("001F2CG8MXYCNFW0F6") == "survives"
    assert ladder and all(r.startswith("loses at step ") for r in ladder.values())


def test_detail_page_shows_how_it_was_decided(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    ui.post("/run")
    page = ui.get("/").text
    row = next(r for r in re.findall(r"<tr data-id.*?</tr>", page, re.S) if "Kettering" in r)
    href = re.search(r'href="(/p/\d+)"', row).group(1)
    detail = ui.get(href).text
    assert "How this was decided" in detail and 'class="ladder"' in detail
    assert "survives" in detail and "loses at step" in detail
    assert "/checks" not in page


def test_findings_have_their_own_page_and_are_not_proposals(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    monkeypatch.setattr(config, "STATE_DBS", {m: tmp_path / f"{m}.db" for m in config.MODES})
    import app.main as main
    monkeypatch.setattr(main, "_stores", {})
    monkeypatch.setattr(main, "_interrupted", {})
    main.set_mode("read")
    ui = TestClient(main.app)
    ui.post("/run")
    proposals = ui.get("/").text
    assert "Autumn Hill" in proposals and "Findings (2)" in proposals and "From the website" in proposals
    assert "Add contact" in proposals and "Deactivate contact" in proposals and "Move contact" in proposals
    page = ui.get("/findings").text
    assert page.count("<tr><td data-v=") == 2 and "dbexley@maplecrestliving.example" in page
    pid = next(r for r in page.split("<tr>") if "dbexley@maplecrestliving.example" in r and 'href="/p/' in r)
    pid = re.search(r'href="/p/(\d+)"', pid).group(1)
    assert "Flo Fenwick" in page                                             # still active on Sandusky
    item = ui.get(f"/p/{pid}").text
    assert "nothing is written" in item and "Dismiss" in item and "Keep on" in item
    cid = re.search(r'name="contact_id" value="([^"]+)"', item).group(1)
    chosen = ui.post(f"/p/{pid}/keep-email", data={"contact_id": cid, "page_mode": main.MODE}, follow_redirects=True).text
    assert "Resolution saved as a proposal" in chosen and "update contact" in chosen and "(empty)" in chosen
    assert '<a href="/findings">Findings (1)</a>' in ui.get("/").text       # Flo Fenwick's is still open
    ui.post("/run")
    assert '<a href="/findings">Findings (1)</a>' in ui.get("/").text      # the open choice keeps the email finding away
