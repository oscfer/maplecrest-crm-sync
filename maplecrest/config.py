"""All tunables in one place. Secrets come from the environment (.env), never from code."""
import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", encoding="utf-8")

from . import site   # noqa: E402  (everything specific to the operator's website; reads the environment)

SITE_URL = site.SITE_URL
API_URL = os.environ.get("CRM_API_URL", SITE_URL + "/api/v1")
CRM_TOKEN = os.environ.get("CRM_TOKEN", "")
if not CRM_TOKEN and (urlparse(API_URL).hostname or "") in ("127.0.0.1", "localhost"):
    CRM_TOKEN = "demo-token"     # the bundled mock CRM (python -m mockserver) accepts any token
# Customer relationship management (CRM) browser base, e.g. https://.../crm/<your-id>/accounts
# The browser path embeds the API token, so it is built at runtime and never written in code.
CRM_BROWSER_URL = os.environ.get("CRM_BROWSER_URL") or (f"{SITE_URL}/crm/{CRM_TOKEN}/accounts" if CRM_TOKEN else "")

# Modes (the review app switches between them in its header; the command line uses CRM_MODE):
#   read      (default) reads the live CRM and website; approvals are refused.
#   simulate  approvals send real POST/PATCH requests through the real CRM client, but ONLY to the review
#             app's LOCAL COPY of the CRM API (/local-crm/api/v1, seeded from the baseline).
#   write     approvals write to the LIVE CRM through the same client and apply code as simulate. Built, but
#             OFF: it needs WRITES_ENABLED = True below (a person edits that line) and isolation lifted, and the
#             app asks for a typed confirmation before switching to it. Until then the live CRM cannot be
#             written: see WRITES_ENABLED and crm.is_local_api.
MODES = ("read", "simulate", "write")
MODE = os.environ.get("CRM_MODE", "read")
if MODE not in MODES:
    raise SystemExit(f"CRM_MODE={MODE!r} is not a mode. Use one of: {', '.join(MODES)}.")

# Isolation is off by default: read mode reads the live CRM and website again,
# READS ONLY. MAPLECREST_ISOLATED=1 turns isolation back on (no request of any kind to the live CRM or website;
# read mode then works from the baseline snapshot). The tests always run isolated (tests/conftest.py).
ISOLATED = os.environ.get("MAPLECREST_ISOLATED", "") == "1"

# Writes to the CRM: on by default only for a local server (the bundled mock CRM, python -m mockserver), where there
# is nothing to protect. For any other server they stay off unless a person sets MAPLECREST_WRITES_ENABLED=1 in
# the folder's .env; MAPLECREST_WRITES_ENABLED=0 turns them off for a local server too. Even when on, only write
# mode writes, after a typed confirmation, and never while isolated. The tests always run with it off.
_FLAG = os.environ.get("MAPLECREST_WRITES_ENABLED", "")
WRITES_ENABLED = (_FLAG == "1") or (_FLAG != "0" and (urlparse(API_URL).hostname or "") in ("127.0.0.1", "localhost"))


def write_mode_available():
    """Write mode can be switched on only when writes are on (default for the local mock, else set in .env) and isolation is lifted."""
    return WRITES_ENABLED and not ISOLATED


WRITE_MODE_OFF = ("Write mode is off: for a CRM other than the bundled mock, set MAPLECREST_WRITES_ENABLED=1 in .env"
                  " (and the project must not be isolated, and MAPLECREST_WRITES_ENABLED must not be 0), then restart"
                  " the app. Nothing can be written to the CRM.")
if MODE == "write" and not write_mode_available():
    raise SystemExit(f"CRM_MODE=write refused. {WRITE_MODE_OFF}")

# Saved copies of the website and the CRM ("snapshots"): baseline_<date> ones saved by hand
# (python -m maplecrest snapshot) and capture_<time> ones saved by each live refresh.
SNAPSHOTS_DIR = Path(os.environ.get("SNAPSHOTS_DIR", ROOT / "snapshots"))
KEEP_CAPTURES = 5           # a live refresh keeps this many of its own captures (baseline_* are never removed)


def snapshots():
    """Every complete saved snapshot, oldest first (by the time in its MANIFEST)."""
    found = [d for d in SNAPSHOTS_DIR.glob("*_*") if d.is_dir() and not d.name.endswith(".partial")
             and (d / "MANIFEST.json").exists()]
    return sorted(found, key=lambda d: (_captured_at(d), d.name))


def latest_snapshot():
    """SNAPSHOT_DIR, or the newest saved snapshot."""
    if os.environ.get("SNAPSHOT_DIR"):
        return Path(os.environ["SNAPSHOT_DIR"]).resolve()
    found = snapshots()
    return found[-1] if found else SNAPSHOTS_DIR / "none-yet"


def has_copy(snapshot_dir):
    return (Path(snapshot_dir) / "crm" / "accounts_list.json").exists()


def _captured_at(d):
    import json
    try:
        return json.loads((d / "MANIFEST.json").read_text(encoding="utf-8"))["captured_at_utc"]
    except (OSError, ValueError, KeyError):
        return ""


def starting_snapshot():
    """The CRM and website before any change: SNAPSHOT_DIR, or the newest baseline_* copy. Nothing ships with the
    project: the first live refresh saves what it pulled from the live website and CRM as the starting copy
    (pipeline.capture_inputs), before any approval can write; `python -m maplecrest snapshot` saves a new one by hand.
    A later refresh's capture_* never replaces it, so the check keeps comparing with the state before any write."""
    if os.environ.get("SNAPSHOT_DIR"):
        return Path(os.environ["SNAPSHOT_DIR"]).resolve()
    found = [d for d in snapshots() if d.name.startswith("baseline_")]
    return found[-1] if found else latest_snapshot()


def snapshot_date(snapshot_dir=None):
    """When the snapshot was taken (YYYY-MM-DD), from its MANIFEST.json."""
    import json
    try:
        return json.loads((Path(snapshot_dir or starting_snapshot()) / "MANIFEST.json").read_text(encoding="utf-8"))["captured_at_utc"][:10]
    except (OSError, ValueError, KeyError):
        return "unknown date"
# Where the app keeps its local state (SQLite databases and the simulated CRM data): the data/ folder.
# STATE_DIR moves them all, e.g. to a temporary folder for a test run.
STATE_DIR = Path(os.environ.get("STATE_DIR", ROOT / "data"))
STATE_DIR.mkdir(parents=True, exist_ok=True)
# One database of proposals and decisions for everything that concerns the real CRM: the daily schedule, read
# mode and write mode all use state.db, so a decision made in the app is seen by the next
# scheduled run and never proposed again. Only the simulation keeps its own.
LIVE_DB = STATE_DIR / "state.db"
STATE_DBS = {"read": LIVE_DB, "simulate": STATE_DIR / "state_sim.db"}


def db_key(mode=None):
    """Which database a mode uses: write mode decides the proposals read mode shows (state.db)."""
    return "read" if (mode or MODE) == "write" else (mode or MODE)

SIM_CRM_PATH = STATE_DIR / "sim_crm.json"        # data behind the local copy of the CRM API (simulate mode)


def sim_seed_path():
    """Where the simulation records which snapshot it started from (next to its data)."""
    return SIM_CRM_PATH.with_name(SIM_CRM_PATH.stem + "_seed.txt")


def sim_seed_dir():
    """The snapshot the current simulation started from; a new simulation starts from the newest one."""
    try:
        d = Path(sim_seed_path().read_text(encoding="utf-8").strip())
        if (d / "crm" / "accounts_list.json").exists():
            return d
    except OSError:
        pass
    return starting_snapshot()


def reference_dir(mode=None):
    """The saved copy a mode starts from and compares against: the simulation's seed in simulate mode,
    otherwise the starting copy (starting_snapshot)."""
    return sim_seed_dir() if (mode or MODE) == "simulate" else starting_snapshot()
LOCAL_API_PREFIX = "/local-crm/api/v1"
LOCAL_API_TOKEN = "local-copy"                    # not a secret: the local copy only checks one is sent
DB_PATH = STATE_DBS[db_key(MODE)]

HTTP_TIMEOUT = 20          # seconds, every request
GET_RETRIES = 3            # retries apply to GET only, never to POST/PATCH

# The operator and the brands it acquired are found in the CRM BY NAME on every run, so the sync works on
# any CRM, not only on the ids of this one. An id can be pinned with MAPLECREST_PARENT_ID if names are ambiguous.
MAPLECREST_PARENT_NAME = site.OPERATOR_NAME
ACQUIRED_BRAND_NAMES = site.ACQUIRED_BRAND_NAMES   # see site.py
_PINNED_PARENT_ID = os.environ.get("MAPLECREST_PARENT_ID", "")
MAPLECREST_PARENT_ID = _PINNED_PARENT_ID or None   # set by use_accounts()
ACQUIRED_PARENT_IDS = set()                       # set by use_accounts()


class ParentNotFound(RuntimeError):
    pass


def _is_company(a, parent_ids):
    """A parent company account: has children, or has no parent and no address."""
    return a["account_id"] in parent_ids or (not a.get("parent_id") and not a.get("billing_street"))


def use_accounts(accounts):
    """Find Maplecrest's parent account and the acquired brands' accounts in this CRM, by name."""
    global MAPLECREST_PARENT_ID, ACQUIRED_PARENT_IDS
    parent_ids = {a.get("parent_id") for a in accounts if a.get("parent_id")}
    companies = [a for a in accounts if _is_company(a, parent_ids)]
    starts = lambda a, n: (a.get("name") or "").lower().startswith(n.lower())
    if _PINNED_PARENT_ID:
        MAPLECREST_PARENT_ID = _PINNED_PARENT_ID
    else:
        found = [a for a in companies if starts(a, MAPLECREST_PARENT_NAME)]
        if len(found) != 1:
            raise ParentNotFound(f"Expected exactly one parent company account named '{MAPLECREST_PARENT_NAME}…' in the CRM, "
                                 f"found {len(found)}. Set MAPLECREST_PARENT_ID to choose it.")
        MAPLECREST_PARENT_ID = found[0]["account_id"]
    ACQUIRED_PARENT_IDS = {a["account_id"] for a in companies for n in ACQUIRED_BRAND_NAMES if starts(a, n)}
    return MAPLECREST_PARENT_ID

CARE_TYPE_MAP = site.CARE_TYPE_MAP                  # website care offering -> CRM care_type

NAME_MATCH_THRESHOLD = 0.85   # name similarity needed for the name-based fallback match
SANITY_MIN_RATIO = 0.9        # abort a run if scraped locations < 90% of the last good run; a live read of the
                              # same CRM is refused if its accounts or contacts fall below 90% of the last copy
PAGE_SIZE = 50                # rows per page when reading the CRM: the specification's documented default

NOTE_TAG = "maplecrest-sync"
