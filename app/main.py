"""Review app: a human sees each proposal with its evidence and approves or rejects it.

    ./run-app.sh      # one app at http://127.0.0.1:8010, starts in read mode
    The header switch changes mode while the app runs.

read:      reads only; Approve is refused. Live website and CRM, or the last copy pulled from them
           when MAPLECREST_ISOLATED=1.
           Proposals in data/state.db.
simulate:  Approve sends real POST/PATCH requests through the real CRM client to the LOCAL COPY of the CRM
           API that this app serves at /local-crm/api/v1, seeded from a fresh live pull (data/sim_crm.json,
           data/state_sim.db). This is the exact path a live write will take.
Read mode reads the live CRM and website (reads only; MAPLECREST_ISOLATED=1 works from the saved copy instead). Writes to the live CRM stay off.
"""
import threading
import json
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path
from urllib.parse import quote, urlparse

from starlette.concurrency import run_in_threadpool
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from maplecrest import alternative, apply, check, classify, config, local_api, pipeline, resolve, rules, scraper
from maplecrest.classify import FIELD_LABELS
from maplecrest.crm import CRMClient, WritesDisabled
from maplecrest.store import Store
from app.security import local_host as _local_host, same_origin as _same_origin

app = FastAPI(title="Maplecrest CRM review")
app.include_router(local_api.router)
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def local_time(ts):
    """Stored timestamps are UTC (e.g. 2026-01-01T12:00:00Z); show them in this computer's local time."""
    if not ts:
        return ""
    try:
        t = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return ts
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


templates.env.filters["local"] = local_time
templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else {}

MODE, store, client = None, None, None
_stores, _interrupted = {}, {}
LOCAL_SESSION = None   # tests may inject an in-process HTTP session for the local API copy
LIVE_SESSION = None    # tests may inject a fake session standing in for the live CRM
WRITE_CONFIRM = "WRITE"   # typed to switch to write mode


def set_mode(mode, base_url=None):
    """Switch the whole app to `mode`: its own state database and its own CRM client."""
    global MODE, store, client
    if mode == "write" and not config.write_mode_available():
        raise WritesDisabled(config.WRITE_MODE_OFF)
    config.MODE = mode
    key = config.db_key(mode)                 # write mode decides read mode's proposals (one database)
    if key not in _stores:
        _stores[key] = Store(config.STATE_DBS[key])
        _interrupted[key] = _stores[key].recover_interrupted()   # 'applying' left by a crash -> retryable 'error'
    store = _stores[key]
    if mode == "write":
        # The LIVE CRM, writes on: only here, and only with config.WRITES_ENABLED (checked above and in the client).
        client = CRMClient(writes_enabled=True, session=LIVE_SESSION)
        if client.is_local or not client.writes_enabled:
            raise RuntimeError("write mode must point at the live CRM with writes enabled")
    elif mode == "simulate":
        # The app's own address is known only once a request arrives; until then the client is None.
        client = (CRMClient(api_url=base_url.rstrip("/") + config.LOCAL_API_PREFIX, token=config.LOCAL_API_TOKEN,
                            session=LOCAL_SESSION) if base_url else None)
        if client is not None and not client.is_local:
            raise RuntimeError("simulate mode must point at the local copy of the CRM API")
        if client is not None and not store.db.execute("SELECT 1 FROM runs LIMIT 1").fetchone():
            if not config.ISOLATED:
                try:
                    _fresh_seed()      # live: the first simulation starts from the CRM and website as they are now
                except Exception:
                    pass               # no network or a refused read: start from the newest saved copy instead
            pipeline.run_once(store, scraper.load_snapshot(config.reference_dir(MODE)), client.list_accounts(),
                              trigger="simulate: first start", contacts=pipeline.contacts_for(MODE, client))
    else:
        # Isolated: the saved copy, read-only, no network. Otherwise the live CRM, reads only: its writes are
        # refused in code (config.WRITES_ENABLED), whatever is clicked.
        client = pipeline.baseline_client() if config.ISOLATED else CRMClient(writes_enabled=False, session=LIVE_SESSION)
        if client.writes_enabled:
            raise RuntimeError("read mode must never be able to write")
    MODE = mode


# Write mode is entered only through the header's switch, with the typed confirmation: CRM_MODE=write in the
# environment starts the app in read mode instead.
STARTED_IN_READ_FOR_WRITE = config.MODE == "write"
set_mode("read" if STARTED_IN_READ_FOR_WRITE else config.MODE)


def _other_mode(page_mode, back):
    """A form carries the mode its page was opened in. If the app has switched mode since (another tab), the
    action is refused: proposal numbers belong to one mode's database, and a click on a simulation page must
    never act on the live CRM."""
    if page_mode != MODE:
        return go(back, f"Not done: that page was opened in {page_mode or 'an unknown'} mode, but the app is now in "
                        f"{MODE} mode. This is the page as it is now: check it, then try again.")
    return None


_sim_start = threading.Lock()


def _start_simulation(base_url):
    with _sim_start:                    # two first requests at once start one simulation
        if MODE == "simulate" and client is None:
            set_mode("simulate", base_url)


@app.middleware("http")
async def per_request(request: Request, call_next):
    if not _local_host(request):
        return PlainTextResponse("Refused: this app answers only on this computer (127.0.0.1 or localhost).", 403)
    if request.url.path.startswith(config.LOCAL_API_PREFIX):
        return await call_next(request)          # the local API copy itself
    if request.method == "POST" and not _same_origin(request):
        return PlainTextResponse("Refused: this request did not come from the review app.", 403)
    if MODE == "simulate" and client is None:
        # In a worker thread: the first simulation reads the app's own local copy of the CRM API over HTTP, which
        # this server must stay free to answer (run here, on the event loop, it waited on itself and timed out).
        await run_in_threadpool(_start_simulation, str(request.base_url))
    return await call_next(request)


KIND_LABELS = {
    "chow": "Change of ownership", "reparent": "Re-parent", "duplicate": "Duplicates",
    "create": "New account", "update": "Field fixes", "orphan-review": "Not on website: Needs Review",
    "orphan-chow": "Not on website: change of ownership", "orphan-duplicate": "Not on website: duplicate",
    "orphan-decide": "Not on website: needs a decision",
    "resolve-closed": "Resolved: closed", "resolve-active": "Resolved: still Maplecrest",
    "resolve-chow": "Resolved: sold (change of ownership)", "resolve-reparent": "Resolved: sold (re-parent)",
    "resolve-duplicate": "Resolved: sold (duplicate)",
    "contacts": "Administrator contact", "resolve-email": "Resolved: shared email",
    "crm-data": "CRM's own data", "finding": "Finding (writes nothing)",
}
FINDING = "finding"     # reported to a person; writes nothing, so it is not a proposal
DIFF_IGNORE = {"updated_at"}


def source(p):
    """Where a proposal comes from."""
    if p["kind"] == "crm-data":
        return "From the CRM's own data"
    if p["kind"] == FINDING:
        return "From the website" if p["evidence"].get("source") == "website" else "From the CRM's own data"
    if p["kind"].startswith("resolve-"):
        return "From a person's decision (Resolve)"
    return "From the website"


def proposals_only(rows):
    return [p for p in rows if p["kind"] != FINDING]


def go(path, msg):
    """Redirect with a message; the text is URL-encoded so '&' or '#' in an error cannot cut it short."""
    return RedirectResponse(f"{path}{'&' if '?' in path else '?'}msg={quote(str(msg))}", 303)


def _back(back):
    """The list view the form came from (status, grouping, sort), so an action keeps it. Local paths only."""
    return back if isinstance(back, str) and back.startswith("/?") and not back.startswith("//") else "/"


def ctx(request, **kw):
    return {"request": request, "mode": MODE, "modes": config.MODES, "isolated": config.ISOLATED,
            "write_available": config.write_mode_available(), "write_off": config.WRITE_MODE_OFF,
            "write_confirm": WRITE_CONFIRM,
            "local_api_url": client.api_url if MODE == "simulate" and client else "",
            "kind_labels": KIND_LABELS, "snapshot_date": config.snapshot_date(config.reference_dir(MODE)),
            "snapshot_name": config.reference_dir(MODE).name, "seed_time": seed_time(),
            # live: the app reads (and in write mode writes) the real CRM, so "what changed" is checked, not diffed
            "live": MODE in ("read", "write") and not config.ISOLATED,
            "findings_open": sum(p["kind"] == FINDING for p in store.list("pending")), **kw}


def seed_time():
    """When the copy the current mode starts from was read (local time)."""
    return local_time(config._captured_at(config.reference_dir(MODE))) or config.snapshot_date(config.reference_dir(MODE))


def baseline_by_id():
    """The starting copy's accounts by id; empty until the first live refresh has saved one."""
    d = config.reference_dir(MODE)
    return {a["account_id"]: a for a in pipeline.snapshot_accounts(d)} if config.has_copy(d) else {}


# The separate changes inside a proposal, shown as tags, used to filter, sort and group the list.
CHANGE_ORDER = (["Needs a decision", "New account", "Change of ownership", "Resolve duplicates", "Mark as duplicate", "Re-parent",
                 "Needs Review", "Mark Inactive (closed)", "Back to Active",
                 "Add contact", "Move contact", "Deactivate contact", "Clear contact email", "Fix contact phone"]
                + ["Update " + label for label in FIELD_LABELS.values()])


def _changes(p):
    kind, out = p["kind"], []
    if kind in ("create", "chow"):
        out.append("New account")
    if kind in ("chow", "orphan-chow"):
        out.append("Change of ownership")
    if kind == "orphan-duplicate":
        out.append("Mark as duplicate")
    if kind == "orphan-review":
        out.append("Needs Review")
    if kind == "orphan-decide":
        out.append("Needs a decision")
    if kind.startswith("resolve-"):
        for op in p["operations"]:
            fields = op.get("set") or {}
            if op["op"] == "create":
                out.append("New account")
            if "chow_current_account" in fields:
                out.append("Change of ownership")
            if "duplicate_of_account" in fields:
                out.append("Mark as duplicate")
            elif fields.get("status") == "Inactive":
                out.append("Mark Inactive (closed)")
            if "parent_id" in fields:
                out.append("Re-parent")
            if fields.get("status") == "Active":
                out.append("Back to Active")
    elif kind == "crm-data":
        for op in p["operations"]:
            fields = op.get("set") or {}
            if "duplicate_of_account" in fields:
                out.append("Mark as duplicate")
            if "chow_current_account" in fields:
                out.append("Change of ownership")
            if fields.get("status") == "Inactive":
                out.append("Mark Inactive (closed)")
            if fields.get("status") == "Needs Review":
                out.append("Needs Review")
            out += ["Update " + label for key, label in FIELD_LABELS.items() if key in fields and key != "status"]
    elif not kind.startswith("orphan"):
        for op in p["operations"]:
            fields = op.get("set") or {}
            if "duplicate_of_account" in fields:
                out.append("Resolve duplicates")
            if "parent_id" in fields:
                out.append("Re-parent")
            out += ["Update " + label for key, label in FIELD_LABELS.items() if key in fields]
            if fields.get("status") == "Active":
                out.append("Back to Active")
    out += _contact_changes(p)
    return sorted(set(out), key=lambda c: CHANGE_ORDER.index(c) if c in CHANGE_ORDER else 99)


def _contact_changes(p):
    """Tags for the contact writes inside any proposal."""
    out = []
    for op in p["operations"]:
        if op["op"] == "create_contact":
            out.append("Add contact")
        elif op["op"] == "update_contact":
            fields = op.get("set") or {}
            if "account_id" in fields:
                out.append("Move contact")
            if fields.get("is_active") is False:
                out.append("Deactivate contact")
            if fields.get("email") == "":
                out.append("Clear contact email")
            if fields.get("phone"):
                out.append("Fix contact phone")
    return out


def _change_key(p):
    """Sort key for the Changes column: proposals with the same changes end up next to each other."""
    return ".".join(f"{CHANGE_ORDER.index(c) if c in CHANGE_ORDER else 99:02d}" for c in p["changes"])


SORT_KEYS = {
    "id": lambda p: p["id"],
    "type": lambda p: list(KIND_LABELS).index(p["kind"]) if p["kind"] in KIND_LABELS else 99,
    "title": lambda p: p["title"].lower(),
    "changes": _change_key,
    "writes": lambda p: len(p["operations"]),
    "status": lambda p: p["status"],
}
GROUPED_COLUMN = {"type": "type", "status": "status", "change": "changes"}   # sorting by the grouped column changes nothing


def _sorted(items, sort, dir):
    """Sort by the chosen column; ties stay in alphabetical order (both directions)."""
    items = sorted(items, key=SORT_KEYS["title"])
    return sorted(items, key=SORT_KEYS[sort], reverse=dir == "desc")


def _current_parent(p):
    ev = p.get("evidence") or {}
    acct = ev.get("account")                                   # account not on the website
    if not acct and ev.get("survivor"):
        acct = next((m["account"] for m in ev.get("matches", [])
                     if m["account"]["account_id"] == ev["survivor"]["account_id"]), None)
    if not acct:
        return "No CRM account yet"
    return (acct.get("parent_name") or "No parent").replace(" (Parent Account)", "")


US_STATES = dict(x.split(":") for x in (
    "AL:Alabama AK:Alaska AZ:Arizona AR:Arkansas CA:California CO:Colorado CT:Connecticut DE:Delaware "
    "DC:District_of_Columbia FL:Florida GA:Georgia HI:Hawaii ID:Idaho IL:Illinois IN:Indiana IA:Iowa KS:Kansas "
    "KY:Kentucky LA:Louisiana ME:Maine MD:Maryland MA:Massachusetts MI:Michigan MN:Minnesota MS:Mississippi "
    "MO:Missouri MT:Montana NE:Nebraska NV:Nevada NH:New_Hampshire NJ:New_Jersey NM:New_Mexico NY:New_York "
    "NC:North_Carolina ND:North_Dakota OH:Ohio OK:Oklahoma OR:Oregon PA:Pennsylvania RI:Rhode_Island "
    "SC:South_Carolina SD:South_Dakota TN:Tennessee TX:Texas UT:Utah VT:Vermont VA:Virginia WA:Washington "
    "WV:West_Virginia WI:Wisconsin WY:Wyoming").replace("_", "~").split())
US_STATES = {k: v.replace("~", " ") for k, v in US_STATES.items()}


def _state(p):
    ev = p.get("evidence") or {}
    code = (ev.get("website") or {}).get("state") or (ev.get("account") or {}).get("billing_state") or ""
    return US_STATES.get(code.strip().upper(), code or "Unknown state")


GROUPS = {   # key -> (label in the menu, function giving a proposal's group)
    "none": ("No grouping", None),
    "type": ("Type of change", lambda p: KIND_LABELS.get(p["kind"], p["kind"])),
    "parent": ("Current parent company in the CRM", _current_parent),
    "state": ("State", _state),
    "status": ("Status", lambda p: p["status"]),
    "source": ("Source", source),
    "change": ("Each change (a proposal shows under every change it makes)", lambda p: p["changes"]),
}


def _grouped(items, group):
    fn = GROUPS[group][1]
    if fn is None:
        return [("", items)]
    out = {}
    for p in items:
        keys = fn(p)
        for k in (keys if isinstance(keys, list) else [keys]):
            out.setdefault(k, []).append(p)
    order = list(KIND_LABELS.values()) if group == "type" else CHANGE_ORDER if group == "change" else []
    return sorted(out.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else len(order), kv[0]))


@app.get("/", response_class=HTMLResponse)
def index(request: Request, status: str = "pending", msg: str = "", sort: str = "title", dir: str = "asc",
          group: str = "type", has: str = ""):
    if _interrupted.get(config.db_key(MODE)) and not msg:
        msg = (f"Proposal(s) {', '.join(map(str, _interrupted[config.db_key(MODE)]))} were interrupted while applying (app stopped) and are now "
               "'error'. Open them and approve again to finish; writes already done are skipped.")
    global STARTED_IN_READ_FOR_WRITE
    if STARTED_IN_READ_FOR_WRITE and MODE == "read" and not msg:
        STARTED_IN_READ_FOR_WRITE = False   # said once
        msg = (f"Started in read mode, not write mode: switch to write mode in the header and type {WRITE_CONFIRM} "
               "to confirm.")
    sort = sort if sort in SORT_KEYS else "title"
    dir = "desc" if dir == "desc" else "asc"
    group = group if group in GROUPS else "type"
    if GROUPED_COLUMN.get(group) == sort:
        sort = "title"
    items = proposals_only(store.list(None if status == "all" else status))
    for p in items:
        p["source"] = source(p)
        p["changes"] = _changes(p)
        p["location"] = p["title"].partition(": ")[0]
        p["changes_key"] = _change_key(p)
    items = _sorted(items, sort, dir)
    counts = Counter(p["status"] for p in proposals_only(store.list()))
    runs = [dict(r) for r in store.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 5")]
    return templates.TemplateResponse(request, "index.html", ctx(request, items=items, status=status, counts=counts, msg=msg, runs=runs,
                                                                        sort=sort, dir=dir, group=group, nosort=GROUPED_COLUMN.get(group), kind_order=list(KIND_LABELS), change_order=CHANGE_ORDER, has=has, change_counts=Counter(c for p in items for c in p['changes']), waiting=waiting_for_decision(), categories=category_counts(),
                                                                        groups=_grouped(items, group), group_options=GROUPS))


@app.get("/findings", response_class=HTMLResponse)
def findings_page(request: Request, status: str = "pending"):
    """Problems the CRM's own data shows but cannot settle: nothing is written; a person corrects the CRM by hand
    and dismisses the finding."""
    status = status if status in ("pending", "rejected", "all") else "pending"
    rows = [p for p in store.list(None if status == "all" else status) if p["kind"] == FINDING]
    rows.sort(key=lambda p: (rules.FINDING_ORDER.index(p["evidence"].get("check")) if p["evidence"].get("check") in rules.FINDING_ORDER
                             else 99, p["title"].lower()))
    for p in rows:
        p["check_label"] = rules.FINDING_LABELS.get(p["evidence"].get("check"), p["evidence"].get("check"))
        p["source"] = "The website" if p["evidence"].get("source") == "website" else "The CRM's own data"
    counts = Counter(p["status"] for p in store.list() if p["kind"] == FINDING)
    return templates.TemplateResponse(request, "findings.html", ctx(request, rows=rows, status=status, counts=counts))


def _review_order(p):
    """For Previous / Next on a proposal's page: every item of its list (proposals, or findings) in the list's
    default order (grouped by type of change, then by title), and which of them are still open. The page
    follows the order of the list the person last opened instead, when the browser has it."""
    rows = [x for x in store.list() if (x["kind"] == FINDING) == (p["kind"] == FINDING)]
    order = [x["id"] for _, group in _grouped(_sorted(rows, "title", "asc"), "type") for x in group]
    return order, [x["id"] for x in rows if x["status"] in ("pending", "error")]


@app.get("/p/{pid}", response_class=HTMLResponse)
def detail(request: Request, pid: int, msg: str = ""):
    p = store.get(pid)
    applied = [(k, rules.RULES[k]) for k in rules.applied(p)] if p else []
    order, open_ids = _review_order(p) if p else ([], [])
    return templates.TemplateResponse(request, "detail.html", ctx(
        request, p=p, audit=store.audit_rows(pid), msg=msg, rules_applied=applied, decided_by=rules.DECIDED_BY,
        survivor_steps=rules.SURVIVOR_STEPS, review_order=order, open_ids=open_ids))


@app.post("/p/{pid}/approve")
def approve(pid: int, page_mode: str = Form("")):
    if (stale := _other_mode(page_mode, f"/p/{pid}")):
        return stale
    if MODE == "read":
        return go(f"/p/{pid}", "Read mode: approvals are disabled. Switch to simulate mode to try them.")
    try:
        apply.apply_proposal(store, client, pid)
        if MODE == "write":
            return go(f"/p/{pid}", "Approved and WRITTEN TO THE LIVE CRM. Every write is in the audit log.")
        return go(f"/p/{pid}", "Approved and written to the LOCAL COPY of the CRM API (simulation), through real HTTP "
                               "requests. The live CRM was not touched.")
    except Exception as e:
        return go(f"/p/{pid}", f"Not applied: {e}")


@app.post("/p/{pid}/reject")
def reject(pid: int, reason: str = Form(""), note_on_account: str = Form(""), page_mode: str = Form("")):
    if (stale := _other_mode(page_mode, f"/p/{pid}")):
        return stale
    p = store.get(pid)
    if not p or p["status"] not in ("pending", "error"):
        return go(f"/p/{pid}", "Nothing to reject.")
    reason = reason.strip()
    target = (p.get("evidence") or {}).get("account") or {}
    note_msg = ""
    if note_on_account and p["kind"] in ORPHAN_KINDS and target.get("account_id"):
        if not reason:
            return go(f"/p/{pid}", "Not rejected: write the reason to add it as a note on the account.")
        if MODE == "read":
            return go(f"/p/{pid}", "Not rejected: read mode cannot write the note. Reject without the note, or switch to simulate mode.")
        try:
            live = client.get_account(target["account_id"])
            line = classify.note_line(pipeline.today(), f"Checked: still operated by Maplecrest (missing from its website). {reason}")
            body = {"note": (live.get("note") + "\n" if live.get("note") else "") + line}
            resp = client.update_account(target["account_id"], body)
            store.audit(pid, "note", target["account_id"], {"note": live.get("note")}, body, resp)
            note_msg = f" The reason was added as a note on {target['account_id']}."
        except Exception as e:
            return go(f"/p/{pid}", f"Not rejected: the note could not be written ({e}).")
    store.reject(pid, reason or None)
    if p["kind"] == FINDING:
        return go(f"/p/{pid}", "Dismissed. It will not be reported again.")
    return go(f"/p/{pid}", "Rejected. It will not be proposed again." + note_msg)


ORPHAN_KINDS = ("orphan-review", "orphan-decide")


def _resolvable(account_id):
    """Why this account can be resolved now (or None): it is flagged Needs Review, or a 'not on website' item is open."""
    try:
        a = client.get_account(account_id)
        maplecrest_id = config.use_accounts(client.list_accounts())
    except Exception:
        return None, None
    if a.get("parent_id") != maplecrest_id or a.get("chow_current_account") or a.get("duplicate_of_account") \
            or a.get("status") == "Inactive":
        return a, None
    if a.get("status") == resolve.NEEDS_REVIEW:
        return a, "flagged"
    open_item = next((p for p in store.list() if p["key"] == f"orphan:{account_id}" and p["kind"] in ORPHAN_KINDS
                      and p["status"] in ("pending", "error")), None)
    return a, ("open item" if open_item else None)


def waiting_for_decision():
    """Accounts flagged Needs Review in the CRM that nobody has settled yet."""
    open_res = {p["key"].split(":", 1)[1]: p for p in store.list() if p["key"].startswith("resolve:")
                and p["status"] in ("pending", "applying", "error")}
    out, accounts = [], client.list_accounts()
    try:
        maplecrest_id = config.use_accounts(accounts)
    except config.ParentNotFound:
        return out
    for a in accounts:
        if a.get("status") == resolve.NEEDS_REVIEW and a.get("parent_id") == maplecrest_id \
                and not a.get("chow_current_account") and not a.get("duplicate_of_account"):
            out.append({"a": a, "resolution": open_res.get(a["account_id"])})
    return out


@app.get("/resolve/{account_id}", response_class=HTMLResponse)
def resolve_form(request: Request, account_id: str, msg: str = ""):
    a, why = _resolvable(account_id)
    accounts = client.list_accounts()
    parents = resolve.parent_companies(accounts)
    facilities = [x for x in accounts if x.get("parent_id") in {p["account_id"] for p in parents}
                  and not x.get("chow_current_account") and not x.get("duplicate_of_account") and x.get("status") != "Inactive"]
    facilities.sort(key=lambda x: (x.get("billing_state") != (a or {}).get("billing_state"), x["name"].lower()))
    return templates.TemplateResponse(request, "resolve.html", ctx(request, a=a, why=why, parents=parents, facilities=facilities,
                                                                   msg=msg, decision=resolve.sop.decide((a or {}).get("lifetime_revenue"),
                                                                                                        (a or {}).get("outstanding_ar"))))


@app.post("/resolve/{account_id}")
def resolve_submit(account_id: str, outcome: str = Form(""), reason: str = Form(""), new_parent_id: str = Form(""),
                   existing_id: str = Form(""), new_name: str = Form(""), page_mode: str = Form("")):
    if (stale := _other_mode(page_mode, f"/resolve/{account_id}")):
        return stale
    a, why = _resolvable(account_id)
    if not why:
        return go(f"/resolve/{account_id}", "This account has nothing to resolve (not flagged Needs Review and no open item).")
    try:
        p = resolve.build(a, outcome, client.list_accounts(), pipeline.today(), reason=reason,
                          new_parent_id=new_parent_id, existing_id=existing_id, new_name=new_name)
    except resolve.InvalidResolution as e:
        return go(f"/resolve/{account_id}", f"Not saved: {e}")
    pid, message = store.add_resolution(p)
    if pid is None:
        return go(f"/resolve/{account_id}", f"Not saved: {message}")
    return go(f"/p/{pid}", message)


@app.get("/p/{pid}/alternative", response_class=HTMLResponse)
def alternative_form(request: Request, pid: int, msg: str = ""):
    p = store.get(pid)
    if not p or p["status"] not in ("pending", "error") or p["kind"] in (FINDING, "orphan-decide"):
        return go(f"/p/{pid}", "No alternative for this item.")
    accounts = client.list_accounts()
    return templates.TemplateResponse(request, "alternative.html", ctx(
        request, p=p, o=alternative.options(p, accounts), msg=msg, chow=resolve.sop.CHOW, reparent=resolve.sop.REPARENT))


@app.post("/p/{pid}/alternative")
async def alternative_submit(request: Request, pid: int):
    p = store.get(pid)
    if not p or p["kind"] in (FINDING, "orphan-decide"):
        return go(f"/p/{pid}", "No alternative for this item.")
    form = await request.form()
    if (stale := _other_mode(form.get("page_mode", ""), f"/p/{pid}/alternative")):
        return stale
    fields = {}
    for name, value in form.multi_items():
        if name.startswith("v|"):
            _, aid, k = name.split("|", 2)
            fields[(aid, k)] = value.strip() if form.get(f"w|{aid}|{k}") else None
    choice = {"survivor": form.get("survivor", ""), "existing": (form.get("existing") or "").strip(),
              "sop": form.get("sop", ""), "fields": fields}
    try:
        new = alternative.build(p, choice, client.list_accounts(), pipeline.today(), form.get("reason", ""),
                                contacts=pipeline.contacts_for(MODE, client))
    except (alternative.InvalidAlternative, StopIteration, KeyError) as e:
        return go(f"/p/{pid}/alternative", f"Not saved: {e}")
    new_id, message = store.add_resolution(new)
    if new_id is None:
        return go(f"/p/{pid}/alternative", f"Not saved: {message}")
    store.reject(pid, f"Replaced by a person's alternative, proposal #{new_id}. {form.get('reason', '').strip()}")
    return go(f"/p/{new_id}", f"Proposal #{pid} rejected; your alternative is proposal #{new_id}. Check it and approve it to write it.")


@app.post("/p/{pid}/keep-email")
def keep_email(pid: int, contact_id: str = Form(""), page_mode: str = Form("")):
    """A person picks who keeps a shared email; the others' email is cleared in a proposal to approve."""
    if (stale := _other_mode(page_mode, f"/p/{pid}")):
        return stale
    p = store.get(pid)
    if not p or p["kind"] != FINDING or p["status"] != "pending":
        return go(f"/p/{pid}", "Nothing to choose: this item is not an open shared-email finding.")
    try:
        r = resolve.keep_email(p, contact_id, pipeline.contacts_for(MODE, client))
    except resolve.InvalidResolution as e:
        return go(f"/p/{pid}", f"Not saved: {e}")
    new_id, message = store.add_resolution(r)
    if new_id is None:
        return go(f"/p/{pid}", f"Not saved: {message}")
    return go(f"/p/{new_id}", message)


OUTCOME_LABELS = {"match": "No change needed", "orphan-flagged": "Not on website: already flagged Needs Review"}

# The four outcomes for comparing the website with the CRM: (key, title, what it means).
CATEGORIES = [
    ("match", "Confident match", "On the website, and one CRM account clearly matches it by address. Nothing to change."),
    ("fix", "Match that needs a fix", "On the website and matched, but something in the CRM is wrong: parent company, "
                                      "change of ownership, duplicates, name, address or phone."),
    ("new", "No CRM account yet", "On the website, but no CRM account matches it: a new account is proposed."),
    ("gone", "No longer on the website", "Accounts under Maplecrest in the CRM that the website no longer lists."),
]
CATEGORY_TITLES = {k: t for k, t, _ in CATEGORIES}


def _category(outcome):
    """Which of the four outcomes a location result (or a proposal kind) belongs to."""
    if outcome == "match":
        return "match"
    if outcome == "create":
        return "new"
    if outcome.startswith(("orphan", "resolve")):
        return "gone"
    return "fix"


def category_counts():
    """How many locations the latest refresh put in each of the four outcomes."""
    _, rows = store.latest_results()
    c = Counter(_category(r["outcome"]) for r in rows)
    return [(k, t, c.get(k, 0)) for k, t, _ in CATEGORIES]


@app.get("/locations", response_class=HTMLResponse)
def locations_page(request: Request):
    """How the latest refresh classified every website location (and every Maplecrest account not on the website),
    confident matches included."""
    run, rows = store.latest_results()
    by_key = {}
    for p in store.list():   # the newest proposal for each key
        if p["key"] not in by_key or p["id"] > by_key[p["key"]]["id"]:
            by_key[p["key"]] = p
    for r in rows:
        r["label"] = OUTCOME_LABELS.get(r["outcome"]) or KIND_LABELS.get(r["outcome"], r["outcome"])
        r["proposal"] = by_key.get(r["proposal_key"]) if r["proposal_key"] else None
    order = ["match"] + list(KIND_LABELS) + ["orphan-flagged"]
    groups = {k: [] for k, _, _ in CATEGORIES}
    for r in sorted(rows, key=lambda r: (order.index(r["outcome"]) if r["outcome"] in order else 99, r["name"])):
        groups[_category(r["outcome"])].append(r)
    return templates.TemplateResponse(request, "locations.html", ctx(request, run=run, groups=groups, categories=CATEGORIES,
                                                                     on_site=sum(1 for r in rows if r["slug"]),
                                                                     off_site=sum(1 for r in rows if not r["slug"])))


@app.get("/audit", response_class=HTMLResponse)
def audit(request: Request):
    return templates.TemplateResponse(request, "audit.html", ctx(request, rows=store.audit_rows()))


@app.get("/account/{account_id}", response_class=HTMLResponse)
def account(request: Request, account_id: str):
    current = client.get_account(account_id)
    base = baseline_by_id().get(account_id)
    return templates.TemplateResponse(request, "account.html", ctx(request, a=current, base=base or {}, is_new=base is None))


@app.get("/check", response_class=HTMLResponse)
def check_page(request: Request):
    """Live modes: the live CRM against the starting copy and the audit log (reads only)."""
    if not (MODE in ("read", "write") and not config.ISOLATED):
        return go("/diff", "The check compares the live CRM; here the changes page shows the differences.")
    if not config.has_copy(config.reference_dir(MODE)):
        return go("/", "Nothing to compare with yet: the first Refresh proposals saves what it pulls from the live CRM "
                       "as the starting copy.")
    r = check.check(list(baseline_by_id().values()), client.list_accounts(), _saved_contacts(), _contacts_now(),
                    store.audit_rows())
    return templates.TemplateResponse(request, "check.html", ctx(request, r=r))


@app.get("/diff", response_class=HTMLResponse)
def diff(request: Request):
    """Simulate and isolated read: every account that differs from the saved copy. Live modes use /check."""
    if MODE in ("read", "write") and not config.ISOLATED:
        return RedirectResponse("/check", 303)
    base = baseline_by_id()
    rows = []
    for a in sorted(client.list_accounts(), key=lambda x: x["name"]):
        b = base.get(a["account_id"])
        if b is None:
            rows.append({"a": a, "new": True, "changes": {}})
            continue
        ch = {k: (b.get(k), v) for k, v in a.items() if k not in DIFF_IGNORE and b.get(k) != v}
        if ch:
            rows.append({"a": a, "new": False, "changes": ch})
    saved = {c["contact_id"]: c for c in _saved_contacts()}
    contact_rows = []
    for c in sorted(_contacts_now() or [], key=lambda x: x["name"]):
        b = saved.get(c["contact_id"])
        ch = {} if b is None else {k: (b.get(k), v) for k, v in c.items() if k not in DIFF_IGNORE and b.get(k) != v}
        if b is None or ch:
            contact_rows.append({"c": c, "new": b is None, "changes": ch})
    return templates.TemplateResponse(request, "diff.html", ctx(request, rows=rows, contact_rows=contact_rows))


# ---- CRM browser look-alike (simulated CRM in simulate mode; in read mode the live CRM, or the saved copy if isolated) ----
PAGE_SIZE = 40


def _changes_vs_baseline(a, base):
    b = base.get(a["account_id"])
    if b is None:
        return {}
    return {k: b.get(k) for k, v in a.items() if k not in DIFF_IGNORE and b.get(k) != v}


def _saved_contacts():
    f = config.reference_dir(MODE) / "crm" / "contacts_list.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


def _contacts_now():
    """Contacts as the CRM pages show them: the simulated CRM's in simulate mode (with its contact writes), the
    live CRM's in live read mode (a GET, like the accounts), the saved copy's when isolated."""
    if MODE in ("read", "write") and not config.ISOLATED:
        return client.list_contacts()
    return pipeline.contacts_for(MODE, client)


def _contacts_by_account():
    out = {}
    for c in _contacts_now() or []:
        out.setdefault(c["account_id"], []).append(c)
    return out


def _crm_order(a):
    """The real CRM's own order: by name exactly as written (capitals first, as it lists them), then by id."""
    return (a["name"], a["account_id"])


CRM_SORTS = {"name": _crm_order, "parent": lambda a: (a.get("parent_name") or "~").lower(),
             "city": lambda a: (a.get("billing_city") or "~").lower(), "state": lambda a: a.get("billing_state") or "~",
             "care": lambda a: a.get("care_type") or "~", "status": lambda a: a.get("status") or "~"}


@app.get("/crm/accounts", response_class=HTMLResponse)
def crm_list(request: Request, q: str = "", city: str = "", state: str = "", page: int = 1, marks: int = 1,
             sort: str = "name", dir: str = "asc"):
    base = baseline_by_id()
    accts = client.list_accounts()
    changed = {a["account_id"] for a in accts if _changes_vs_baseline(a, base)}
    n_new = sum(1 for a in accts if a["account_id"] not in base)
    rows = [a for a in accts
            if q.lower() in a["name"].lower() and city.lower() in (a.get("billing_city") or "").lower()
            and (not state or (a.get("billing_state") or "").lower() == state.lower())]
    sort = sort if sort in CRM_SORTS else "name"
    dir = "desc" if dir == "desc" else "asc"
    rows.sort(key=_crm_order)                                         # ties stay in the CRM's own order
    rows.sort(key=CRM_SORTS[sort], reverse=dir == "desc")
    pages = max(1, -(-len(rows) // PAGE_SIZE))
    page = min(max(page, 1), pages)
    return templates.TemplateResponse(request, "crm_list.html", ctx(
        request, rows=rows[(page - 1) * PAGE_SIZE: page * PAGE_SIZE], total=len(rows), page=page, pages=pages,
        q=q, city=city, state=state, marks=bool(marks) and MODE == "simulate", changed=changed,
        n_changed=len(changed), n_new=n_new, sort=sort, dir=dir))


@app.get("/crm/accounts/{account_id}", response_class=HTMLResponse)
def crm_detail(request: Request, account_id: str, marks: int = 1):
    a = client.get_account(account_id)
    accts = client.list_accounts()
    names = {x["account_id"]: x["name"] for x in accts}
    children = sorted((x for x in accts if x.get("parent_id") == account_id), key=_crm_order)   # every status, like the real CRM
    base = baseline_by_id()
    return templates.TemplateResponse(request, "crm_detail.html", ctx(
        request, a=a, names=names, contacts=_contacts_by_account().get(account_id, []), children=children,
        changed_children={x["account_id"] for x in children if _changes_vs_baseline(x, base)},
        changes=_changes_vs_baseline(a, base), marks=bool(marks) and MODE == "simulate"))


# ---- full simulation: apply every pending proposal, re-run, report ----
@app.post("/sim/apply-all")
def sim_apply_all():
    if MODE != "simulate":
        return go("/", "Only available in simulate mode.")
    done, failed, skipped = 0, 0, 0
    for p in store.list("pending"):
        if any(op["op"] in ("finding", "decide") for op in p["operations"]):
            skipped += 1     # writes nothing by itself: a person decides
            continue
        try:
            apply.apply_proposal(store, client, p["id"])
            done += 1
        except Exception:
            failed += 1
    rerun = pipeline.run_once(store, scraper.load_snapshot(config.reference_dir(MODE)), client.list_accounts(),
                              trigger="simulate: refresh after the rehearsal", contacts=pipeline.contacts_for(MODE, client))
    msg = (f"Rehearsal: {done} applied now" + (f", {failed} failed" if failed else "") +
           (f", {skipped} left for a person (they write nothing by themselves)" if skipped else "") +
           f". Refresh afterwards: {rerun['new_proposals']} new proposals." if done or failed
           else "Rehearsal: nothing was pending, so nothing was applied. The report shows the simulation so far.")
    return go("/sim/report", msg)


def _counts(accts):
    maplecrest_id = config.MAPLECREST_PARENT_ID
    return {"total": len(accts), "under_maplecrest": sum(a.get("parent_id") == maplecrest_id for a in accts),
            "active": sum(a.get("status") == "Active" for a in accts),
            "inactive": sum(a.get("status") == "Inactive" for a in accts),
            "needs_review": sum(a.get("status") == "Needs Review" for a in accts),
            "chow_links": sum(bool(a.get("chow_current_account")) for a in accts),
            "duplicates": sum(bool(a.get("duplicate_of_account")) for a in accts)}


@app.get("/sim/report", response_class=HTMLResponse)
def sim_report(request: Request, msg: str = ""):
    """The simulation so far, built from the stored state (not from the last button click): every proposal
    with its status, the simulated CRM against the baseline, and what the latest refresh found."""
    if MODE != "simulate":
        return templates.TemplateResponse(request, "sim_report.html", ctx(request, r=None, rows=[], msg=msg))
    base, after = baseline_by_id(), client.list_accounts()
    config.use_accounts(after)
    proposals = proposals_only(store.list())
    rows = []
    for p in proposals:
        if p["status"] == "superseded":
            continue
        p["changes"] = _changes(p)
        rows.append({"id": p["id"], "kind": p["kind"], "title": p["title"], "status": p["status"], "error": p.get("error") or "",
                     "location": p["title"].partition(": ")[0], "changes": p["changes"], "changes_key": _change_key(p),
                     "writes": len(p["operations"]),
                     "type_order": list(KIND_LABELS).index(p["kind"]) if p["kind"] in KIND_LABELS else 99})
    rows.sort(key=lambda r: (r["type_order"], r["location"].lower()))
    last = store.db.execute("SELECT * FROM runs WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
    r = {"status_counts": Counter(x["status"] for x in rows), "last_run": dict(last) if last else None,
         "before": _counts(list(base.values())), "after": _counts(after),
         "changed": sum(1 for a in after if _changes_vs_baseline(a, base)),
         "created": sum(1 for a in after if a["account_id"] not in base),
         "audit_rows": len(store.audit_rows())}
    return templates.TemplateResponse(request, "sim_report.html", ctx(request, r=r, rows=rows, msg=msg))


@app.post("/mode")
def switch_mode(request: Request, mode: str = Form(...), back: str = Form("/"), confirm: str = Form("")):
    if mode not in config.MODES:
        return go(_back(back), f"Unknown mode {mode!r}.")
    if mode == "write":
        if not config.write_mode_available():
            return go(_back(back), f"Not switched. {config.WRITE_MODE_OFF}")
        if confirm.strip() != WRITE_CONFIRM:
            return go(_back(back), f"Not switched: type {WRITE_CONFIRM} to switch to write mode.")
    set_mode(mode, str(request.base_url))
    return go(_back(back), {"read": ("Read mode, isolated: the website and CRM as saved before any change; approvals disabled." if config.ISOLATED
                             else "Read mode: reads the live website and CRM; approvals disabled, nothing can be written."),
                    "simulate": "Simulate mode: approvals write, through real requests, to the local copy of the CRM API. "
                                "The live CRM cannot be written.",
                    "write": "WRITE mode: each approval writes to the LIVE CRM."}[mode])


# ---- read mode: run the pipeline only when the reviewer asks ----
@app.post("/run")
def run_pipeline(back: str = Form("/")):
    """Read mode: compare the baseline website and CRM snapshots. Proposals are stored locally; a refresh
    never writes to any CRM."""
    if MODE == "simulate":
        return go(_back(back), "Use the simulate-mode buttons in simulate mode.")
    try:
        locations, accounts = pipeline.fetch_inputs(MODE, client)
        s = pipeline.run_once(store, locations, accounts, trigger="app: Refresh proposals button", contacts=pipeline.contacts_for(MODE, client))
    except Exception as e:
        return go(_back(back), f"Refresh failed: {e}")
    return go(_back(back), f"Refreshed (run {s['run']}): {s['proposals']} proposals and {s['findings']} "
              f"finding{'' if s['findings'] == 1 else 's'} found; {s['new_proposals']} new, {s['superseded']} superseded, "
              f"{s['held']} held back (overlap an unfinished proposal). Nothing was written to the CRM.")


# ---- simulate-mode controls ----
@app.post("/sim/run")
def sim_run(back: str = Form("/")):
    if MODE != "simulate":
        return go(_back(back), "Only available in simulate mode.")
    s = pipeline.run_once(store, scraper.load_snapshot(config.reference_dir(MODE)), client.list_accounts(),
                          trigger="simulate: Refresh proposals button", contacts=pipeline.contacts_for(MODE, client))
    return go(_back(back), f"Refreshed against the simulated CRM: {s['proposals']} proposals found, "
              f"{s['new_proposals']} new, {s['superseded']} superseded, {s['held']} held back.")


def _fresh_seed():
    """Not isolated: read the live website and CRM now (reads only, same checks as a refresh) and start the
    simulation from that copy, so it shows what approvals would do to the CRM as it is now. Isolated: the newest
    saved copy."""
    if config.ISOLATED:
        local_api.reset()
        return None
    snap = pipeline.capture_inputs(CRMClient(writes_enabled=False, session=LIVE_SESSION))
    local_api.reset(snap)
    return snap


@app.post("/sim/reset")
def sim_reset(back: str = Form("/")):
    if MODE != "simulate":
        return go(_back(back), "Only available in simulate mode.")
    try:
        _fresh_seed()
    except Exception as e:
        return go(_back(back), f"Not reset: reading the live CRM and website failed ({e}). The simulation is unchanged.")
    store.reset()
    pipeline.run_once(store, scraper.load_snapshot(config.reference_dir(MODE)), client.list_accounts(),
                      trigger="simulate: Reset button", contacts=pipeline.contacts_for(MODE, client))
    return go(_back(back), f"Simulation started again from the CRM as read on {seed_time()}, "
                           "and proposals regenerated. The live CRM was not touched.")
