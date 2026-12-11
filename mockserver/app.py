"""The mock server: a website and a CRM API built from a saved snapshot (a seed folder).

Website   /, /about, /communities?page=N, /communities/<slug>   (the seed's website/ pages)
CRM API   /api/v1/...   answers like the app's local copy of the CRM API (maplecrest.local_api), for any
                         non-empty `Authorization: Bearer <token>`; 401 otherwise
Browser   /crm/<token>/accounts   a plain HTML list of the accounts

The seed is only read. Writes to the CRM API go to a temporary folder, deleted when the server stops (or, with state_dir, to that folder, kept).
"""
import atexit
import html
import re
import shutil
import tempfile
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse

from maplecrest import config, local_api, site

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SEED = ROOT / "tests" / "data" / "baseline_saved"
API_PREFIX = "/api/v1"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class _ApiAdapter:
    """Serves the local copy's router (maplecrest.local_api) under /api/v1: any non-empty Bearer token is
    accepted (the router itself checks for one fixed token, so it is swapped in after the check)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == API_PREFIX or path.startswith(API_PREFIX + "/")):
            headers = dict(scope["headers"])
            scheme, _, token = headers.get(b"authorization", b"").decode("latin-1").partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                r = JSONResponse({"detail": "missing Bearer token"}, status_code=401)
                return await r(scope, receive, send)
            headers[b"authorization"] = f"Bearer {config.LOCAL_API_TOKEN}".encode()
            path = config.LOCAL_API_PREFIX + path[len(API_PREFIX):]
            scope = {**scope, "path": path, "raw_path": path.encode(), "headers": list(headers.items())}
        await self.app(scope, receive, send)


def create_app(seed=DEFAULT_SEED, state_dir=None):
    seed = Path(seed).resolve()
    web = seed / "website"
    if not (seed / "crm" / "accounts_list.json").exists() or not web.is_dir():
        raise SystemExit(f"{seed} is not a saved snapshot (no crm/accounts_list.json and website/).")
    # The CRM API keeps its state in config.SIM_CRM_PATH: point it at a temporary folder (or `state_dir`), seeded from `seed`.
    if state_dir:
        state = Path(state_dir)
        state.mkdir(parents=True, exist_ok=True)
    else:
        state = Path(tempfile.mkdtemp(prefix="mockserver-"))
        atexit.register(shutil.rmtree, state, True)
    config.SIM_CRM_PATH = state / "sim_crm.json"
    config.sim_seed_path().write_text(str(seed), encoding="utf-8")

    app = FastAPI(title="mock website and CRM")
    app.include_router(local_api.router)   # at config.LOCAL_API_PREFIX; /api/v1 reaches it through _ApiAdapter

    def serve(folder, name):
        f = folder / name
        if not f.is_file():
            raise HTTPException(404, "not found")
        return HTMLResponse(f.read_text(encoding="utf-8"))

    @app.get("/", response_class=HTMLResponse)
    def home():
        return serve(web, dict(site.LINK_PAGES)["/"])

    @app.get("/about", response_class=HTMLResponse)
    def about():
        return serve(web, dict(site.LINK_PAGES)["/about"])

    @app.get("/communities", response_class=HTMLResponse)
    def directory(page: int = 1):
        last = len(list(web.glob(site.DIRECTORY_FILE.format(n="*"))))
        # like the real site, asking past the last page gives the last page
        return serve(web, site.DIRECTORY_FILE.format(n=min(max(page, 1), max(last, 1))))

    @app.get("/communities/{slug}", response_class=HTMLResponse)
    def community(slug: str):
        if not _SLUG.match(slug):
            raise HTTPException(404, "not found")
        return serve(web / "communities", f"{slug}.html")

    @app.get("/crm/{token}/accounts", response_class=HTMLResponse)
    def crm_browser(token: str):
        rows = sorted(local_api._crm().accounts.values(), key=lambda a: (a["name"], a["account_id"]))
        cell = lambda v: f"<td>{html.escape(str(v or ''))}</td>"
        body = "".join("<tr>" + "".join(cell(a.get(k)) for k in ("name", "billing_city", "billing_state", "care_type", "status"))
                       + "</tr>" for a in rows)
        return HTMLResponse(f"<!doctype html><html><head><title>Accounts</title></head><body><h1>Accounts ({len(rows)})</h1>"
                            "<table><tr><th>Name</th><th>City</th><th>State</th><th>Care type</th><th>Status</th></tr>"
                            f"{body}</table></body></html>")

    return _ApiAdapter(app)
