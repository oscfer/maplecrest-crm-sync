"""Local SQLite state: runs, proposals (with decisions) and the audit log of every write."""
import datetime
import json
import sqlite3

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT, status TEXT, message TEXT,
  locations INTEGER, accounts INTEGER, new_proposals INTEGER, superseded INTEGER,
  trigger TEXT            -- what started the run: schedule/command line, app button, ...
);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY, key TEXT, fingerprint TEXT UNIQUE, kind TEXT, title TEXT,
  operations TEXT, summary TEXT, warnings TEXT, evidence TEXT,
  status TEXT,            -- pending | applying | applied | rejected | error | superseded
  created_run INTEGER, last_seen_run INTEGER, created_at TEXT, decided_at TEXT, applied_at TEXT,
  error TEXT, result TEXT, -- result: JSON, e.g. {"new": "<created account id>"}
  reason TEXT              -- why a person rejected (or dismissed) it
);
CREATE TABLE IF NOT EXISTS location_results (   -- how each run classified every location / orphan account
  run_id INTEGER, slug TEXT, name TEXT, city TEXT, state TEXT, url TEXT, outcome TEXT, proposal_key TEXT, accounts TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (   -- every write to the CRM, and every rejection (which writes nothing)
  id INTEGER PRIMARY KEY, at TEXT, proposal_id INTEGER, op TEXT, account_id TEXT,
  before TEXT, after TEXT, response TEXT
);
"""
DECIDED = ("applying", "applied", "rejected", "error")


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path=None):
        self.db = sqlite3.connect(str(path or config.DB_PATH), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if "trigger" not in {r[1] for r in self.db.execute("PRAGMA table_info(runs)")}:   # older databases
            self.db.execute("ALTER TABLE runs ADD COLUMN trigger TEXT")
            self.db.commit()
        if "reason" not in {r[1] for r in self.db.execute("PRAGMA table_info(proposals)")}:   # older databases kept it in error
            self.db.execute("ALTER TABLE proposals ADD COLUMN reason TEXT")
            self.db.execute("UPDATE proposals SET reason=error, error=NULL WHERE status='rejected'")
            self.db.commit()

    def reset(self):
        """Wipe all state (used only by simulate mode's Reset button)."""
        self.db.executescript("DROP TABLE IF EXISTS runs; DROP TABLE IF EXISTS proposals; DROP TABLE IF EXISTS audit_log; DROP TABLE IF EXISTS location_results;")
        self.db.executescript(SCHEMA)

    # ---- runs ----
    def start_run(self, trigger="schedule / command line"):
        cur = self.db.execute("INSERT INTO runs(started_at, status, trigger) VALUES (?, 'running', ?)", (now(), trigger))
        self.db.commit()
        return cur.lastrowid

    def finish_run(self, run_id, status, message="", **counts):
        self.db.execute("UPDATE runs SET finished_at=?, status=?, message=?, locations=?, accounts=?, new_proposals=?, superseded=? WHERE id=?",
                        (now(), status, message, counts.get("locations"), counts.get("accounts"),
                         counts.get("new_proposals"), counts.get("superseded"), run_id))
        self.db.commit()

    def last_good_location_count(self):
        r = self.db.execute("SELECT locations FROM runs WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
        return r["locations"] if r else None

    def save_results(self, run_id, results):
        self.db.executemany("INSERT INTO location_results(run_id, slug, name, city, state, url, outcome, proposal_key, accounts)"
                            " VALUES (?,?,?,?,?,?,?,?,?)",
                            [(run_id, r["slug"], r["name"], r["city"], r["state"], r["url"], r["outcome"], r["proposal_key"],
                              json.dumps(r["accounts"])) for r in results])
        self.db.commit()

    def latest_results(self):
        """(run row, results) of the latest successful run that recorded results."""
        run = self.db.execute("SELECT * FROM runs WHERE status='ok' AND id IN (SELECT run_id FROM location_results)"
                              " ORDER BY id DESC LIMIT 1").fetchone()
        if not run:
            return None, []
        rows = [dict(r) for r in self.db.execute("SELECT * FROM location_results WHERE run_id=? ORDER BY name", (run["id"],))]
        for r in rows:
            r["accounts"] = json.loads(r["accounts"])
        return dict(run), rows

    # ---- proposals ----
    def upsert_proposals(self, proposals, run_id):
        """Insert new proposals; refresh evidence on pending ones; never re-propose decided ones.
        Proposals in 'error' keep their status but get fresh 'before' values and evidence, so a retry
        checks against today's data. Pending proposals not produced by this run become 'superseded'.
        Returns (new, superseded)."""
        new, seen = 0, set()
        open_resolutions = {r["key"].split(":", 1)[1] for r in self.db.execute(
            "SELECT key FROM proposals WHERE key LIKE 'resolve:%' AND status IN ('pending','applying','error')")}
        for p in proposals:
            if p["key"].startswith(("orphan:", "finding:")) and p["key"].split(":", 1)[1] in open_resolutions:
                continue   # a person's resolution for this account (or email) is under way; it replaces this item
            if "alt:" + p["key"] in open_resolutions:
                continue   # a person's alternative to this proposal is under way (maplecrest/alternative.py)
            seen.add(p["fingerprint"])
            row = self.db.execute("SELECT id, status FROM proposals WHERE fingerprint=?", (p["fingerprint"],)).fetchone()
            if row is None:
                self.db.execute(
                    "INSERT INTO proposals(key, fingerprint, kind, title, operations, summary, warnings, evidence, status,"
                    " created_run, last_seen_run, created_at) VALUES (?,?,?,?,?,?,?,?, 'pending', ?, ?, ?)",
                    (p["key"], p["fingerprint"], p["kind"], p["title"], json.dumps(p["operations"]), json.dumps(p["summary"]),
                     json.dumps(p["warnings"]), json.dumps(p["evidence"]), run_id, run_id, now()))
                new += 1
            elif row["status"] in ("pending", "superseded"):
                self.db.execute("UPDATE proposals SET status='pending', title=?, kind=?, operations=?, summary=?, warnings=?, evidence=?, last_seen_run=? WHERE id=?",
                                (p["title"], p["kind"], json.dumps(p["operations"]), json.dumps(p["summary"]), json.dumps(p["warnings"]),
                                 json.dumps(p["evidence"]), run_id, row["id"]))
            elif row["status"] == "error":
                self.db.execute("UPDATE proposals SET title=?, kind=?, operations=?, summary=?, warnings=?, evidence=?, last_seen_run=? WHERE id=?",
                                (p["title"], p["kind"], json.dumps(p["operations"]), json.dumps(p["summary"]), json.dumps(p["warnings"]),
                                 json.dumps(p["evidence"]), run_id, row["id"]))
        # Resolutions are made by a person, not by a run, so a run never supersedes them.
        stale = [r["id"] for r in self.db.execute("SELECT id, fingerprint FROM proposals WHERE status='pending' AND key NOT LIKE 'resolve:%'")
                 if r["fingerprint"] not in seen]
        for pid in stale:
            self.db.execute("UPDATE proposals SET status='superseded' WHERE id=?", (pid,))
        self.db.commit()
        return new, len(stale)

    def add_resolution(self, p):
        """Store a person's resolution as a pending proposal. Replaces an earlier pending resolution of the
        same account and the 'needs a decision' item it settles. Returns (id, message); id is None if this
        exact resolution was already decided."""
        row = self.db.execute("SELECT id, status FROM proposals WHERE fingerprint=?", (p["fingerprint"],)).fetchone()
        if row and row["status"] in ("pending", "superseded"):
            self.db.execute("UPDATE proposals SET status='pending', title=?, kind=?, operations=?, summary=?, warnings=?, evidence=? WHERE id=?",
                            (p["title"], p["kind"], json.dumps(p["operations"]), json.dumps(p["summary"]), json.dumps(p["warnings"]),
                             json.dumps(p["evidence"]), row["id"]))
            pid = row["id"]
        elif row:
            return None, f"This exact resolution was already decided (proposal {row['id']}, {row['status']})."
        else:
            pid = self.db.execute(
                "INSERT INTO proposals(key, fingerprint, kind, title, operations, summary, warnings, evidence, status, created_at)"
                " VALUES (?,?,?,?,?,?,?,?, 'pending', ?)",
                (p["key"], p["fingerprint"], p["kind"], p["title"], json.dumps(p["operations"]), json.dumps(p["summary"]),
                 json.dumps(p["warnings"]), json.dumps(p["evidence"]), now())).lastrowid
        account = p["key"].split(":", 1)[1]
        self.db.execute("UPDATE proposals SET status='superseded' WHERE status='pending' AND id<>? AND key IN (?, ?, ?)",
                        (pid, p["key"], f"orphan:{account}", f"finding:{account}"))
        self.db.commit()
        return pid, "Resolution saved as a proposal. Check it and approve it to write it."

    def get(self, pid):
        r = self.db.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()
        return _load(r) if r else None

    def list(self, status=None):
        q, args = "SELECT * FROM proposals", ()
        if status:
            q, args = q + " WHERE status=?", (status,)
        return [_load(r) for r in self.db.execute(q + " ORDER BY kind, title", args)]

    def set_status(self, pid, status, error=None):
        col = "applied_at" if status == "applied" else "decided_at"
        self.db.execute(f"UPDATE proposals SET status=?, error=?, {col}=? WHERE id=?", (status, error, now(), pid))
        self.db.commit()

    def reject(self, pid, reason=None):
        """A person's Reject (Dismiss, for a finding): recorded on the proposal and in the audit log. Writes
        nothing to the CRM; the same change is never proposed again."""
        p = self.get(pid)
        self.db.execute("UPDATE proposals SET status='rejected', reason=?, error=NULL, decided_at=? WHERE id=?",
                        (reason or None, now(), pid))
        self.db.commit()
        account = next((o["account_id"] for o in p["operations"] if o.get("account_id") and o["account_id"] != "$new"),
                       (p["evidence"].get("account") or {}).get("account_id"))
        self.audit(pid, "dismiss" if p["kind"] == "finding" else "reject", account, None, None,
                   {"reason": reason or "", "title": p["title"]})

    def claim_for_apply(self, pid):
        """Atomically move pending (or error, for a retry) -> applying. False if someone else got it."""
        cur = self.db.execute("UPDATE proposals SET status='applying', decided_at=?, error=NULL WHERE id=? AND status IN ('pending','error')", (now(), pid))
        self.db.commit()
        return cur.rowcount == 1

    def unfinished(self):
        """Proposals that started writing but did not finish ('error' or 'applying')."""
        return self.list("error") + self.list("applying")

    def recover_interrupted(self):
        """At app start nothing can be mid-apply, so any 'applying' row was interrupted (crash, Ctrl+C).
        Move it to 'error' so it can be retried; the retry skips writes already done. Returns ids."""
        ids = [r["id"] for r in self.db.execute("SELECT id FROM proposals WHERE status='applying'")]
        for pid in ids:
            self.db.execute("UPDATE proposals SET status='error', error=? WHERE id=?",
                            ("Interrupted while applying (app stopped). Retry is safe: writes already done are skipped.", pid))
        self.db.commit()
        return ids

    def set_result(self, pid, result):
        self.db.execute("UPDATE proposals SET result=? WHERE id=?", (json.dumps(result), pid))
        self.db.commit()

    # ---- audit ----
    def audit(self, pid, op, account_id, before, after, response):
        self.db.execute("INSERT INTO audit_log(at, proposal_id, op, account_id, before, after, response) VALUES (?,?,?,?,?,?,?)",
                        (now(), pid, op, account_id, json.dumps(before), json.dumps(after), json.dumps(response)))
        self.db.commit()

    def audit_rows(self, pid=None):
        q, args = "SELECT * FROM audit_log", ()
        if pid is not None:
            q, args = q + " WHERE proposal_id=?", (pid,)
        return [dict(r) for r in self.db.execute(q + " ORDER BY id", args)]


def _load(r):
    d = dict(r)
    for k in ("operations", "summary", "warnings", "evidence", "result"):
        d[k] = json.loads(d[k]) if d.get(k) else ({} if k == "result" else [])
    return d
