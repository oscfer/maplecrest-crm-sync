"""Daily pipeline: read website + CRM -> sanity gate -> classify -> store proposals.

It never writes to the CRM. Writes happen only from the review app when a human approves.
Read mode reads the live website and CRM (reads only) unless MAPLECREST_ISOLATED=1 (config.ISOLATED).

    python -m maplecrest run                   # read mode: live website + CRM (saved first), proposals in data/state.db
    python -m maplecrest run --dry-run         # print proposals, store nothing
    CRM_MODE=simulate python -m maplecrest run        # baseline website + simulated CRM, proposals in data/state_sim.db
"""
import argparse
import datetime
import json
import shutil
import sys
from pathlib import Path

from . import classify, config, scraper
from .store import Store


def today():
    return datetime.datetime.now(datetime.timezone.utc).date().isoformat()


def snapshot_accounts(snapshot_dir):
    return json.loads((Path(snapshot_dir) / "crm" / "accounts_list.json").read_text(encoding="utf-8"))


def baseline_accounts():
    d = config.starting_snapshot()
    if not config.has_copy(d):
        raise RuntimeError("No copy of the CRM saved yet: turn isolation off (MAPLECREST_ISOLATED) and refresh once; "
                           "the first refresh saves what it pulls from the live CRM.")
    return snapshot_accounts(d)


def baseline_client():
    """Read mode: the baseline CRM snapshot, read-only and in memory (no network)."""
    from .fake_crm import FakeCRM
    c = FakeCRM(baseline_accounts())
    c.writes_enabled = False
    return c


def sim_client():
    from .fake_crm import FakeCRM
    f = config.sim_seed_dir() / "crm" / "contacts_list.json"
    contacts = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    return FakeCRM.load(config.SIM_CRM_PATH, snapshot_accounts(config.sim_seed_dir()), baseline_contacts=contacts)


def _account_ids(proposal):
    ids = set()
    for op in proposal["operations"]:
        if op["op"] == "update":
            ids.add(op["account_id"])
            ids.update(op["set"][k] for k in ("duplicate_of_account", "chow_current_account")
                       if isinstance(op["set"].get(k), str) and not op["set"][k].startswith("$"))
    ids.update(v for v in (proposal.get("result") or {}).values() if isinstance(v, str))
    return ids


def hold_overlapping(proposals, unfinished):
    """Drop new proposals that touch an account an unfinished ('error'/'applying') proposal is still
    working on. Example: a change of ownership (CHOW) whose create succeeded but whose PATCH failed must
    be finished by retrying it, not 'fixed' by a new proposal that marks the old account a duplicate.
    The unfinished proposal itself (same fingerprint) passes through so its evidence is refreshed."""
    busy, own = set(), set()
    for u in unfinished:
        busy |= _account_ids(u)
        own.add(u["fingerprint"])
    keep = [p for p in proposals if p["fingerprint"] in own or not (_account_ids(p) & busy)]
    return keep, len(proposals) - len(keep)


def contacts_for(mode=None, client=None):
    """The CRM's contacts, from where the run reads its accounts: the simulated CRM in simulate mode (it holds
    the simulation's contact writes), otherwise the saved copy the run works from."""
    mode = mode or config.MODE
    if mode == "simulate":
        return (client or sim_client()).list_contacts()
    d = config.starting_snapshot() if config.ISOLATED else config.latest_snapshot()
    f = d / "crm" / "contacts_list.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def run_once(store, locations, accounts, run_date=None, trigger="schedule / command line", contacts=None):
    """Sanity gate + classify + store. Shared by read and simulate modes."""
    run_id = store.start_run(trigger)
    try:
        last = store.last_good_location_count()
        if not locations or (last and len(locations) < config.SANITY_MIN_RATIO * last):
            raise RuntimeError(f"sanity gate: scraped {len(locations)} locations vs {last} last run; "
                               "website may be down or changed. Nothing proposed.")
        proposals, stats = classify.classify(locations, accounts, run_date or today(), contacts)
        results = stats.pop("results")
        proposals, held = hold_overlapping(proposals, store.unfinished())
        new, superseded = store.upsert_proposals(proposals, run_id)
        store.save_results(run_id, results)
        store.finish_run(run_id, "ok", locations=len(locations), accounts=len(accounts), new_proposals=new, superseded=superseded)
        stats.update(run=run_id, new_proposals=new, superseded=superseded, held=held, pending=len(store.list("pending")))
        return stats
    except Exception as e:
        store.finish_run(run_id, "failed", str(e))
        raise


def capture_inputs(client=None, site=None):
    """Live refresh: save the website and the CRM as read now (snapshots/capture_<time>), so every proposal can be
    traced to what it was made from and the simulation can start from it. Keeps the newest KEEP_CAPTURES captures;
    baseline_* snapshots and the simulation's starting point are never removed."""
    from . import snapshot
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H%M%SZ")
    previous = [d for d in config.snapshots() if (d / "crm" / "accounts_list.json").exists()]
    out = snapshot.capture(config.SNAPSHOTS_DIR / f"capture_{stamp}", client=client, site=site)
    try:
        check_drop(out, previous)
    except RuntimeError:
        shutil.rmtree(out, ignore_errors=True)    # a refused read is not kept: nothing may work from it
        raise
    if not any(d.name.startswith("baseline_") for d in config.snapshots()):
        # The first live pull is the starting copy: the CRM as it was before this install wrote anything. Kept for good.
        shutil.copytree(out, config.SNAPSHOTS_DIR / f"baseline_{stamp[:10]}")
    captures = [d for d in config.snapshots() if d.name.startswith("capture_")]
    keep = {out.resolve(), config.sim_seed_dir().resolve()}
    for old in captures[:-config.KEEP_CAPTURES]:
        if old.resolve() not in keep:
            shutil.rmtree(old, ignore_errors=True)
    return out


def _counts(d):
    crm = Path(d) / "crm"
    accounts = json.loads((crm / "accounts_list.json").read_text(encoding="utf-8"))
    f = crm / "contacts_list.json"
    contacts = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    return {a["account_id"] for a in accounts}, {"accounts": len(accounts), "contacts": len(contacts)}


def check_drop(new_dir, previous_dirs):
    """Sanity gate for a live read: refuse it if its accounts or contacts fall below SANITY_MIN_RATIO of the
    newest earlier copy of the same CRM that had any. Same CRM: at least that share of today's account ids were
    already in that copy (so a different CRM, any starting state, is never compared). A read that suddenly comes
    back empty is a failed read, not a CRM that emptied overnight."""
    ids, counts = _counts(new_dir)
    for kind in ("accounts", "contacts"):
        for d in reversed(previous_dirs):           # newest first
            old_ids, old = _counts(d)
            if not old[kind] or len(ids & old_ids) < config.SANITY_MIN_RATIO * len(ids):
                continue     # that copy had none of them, or it is another CRM (most of today's accounts unknown there)
            if counts[kind] < config.SANITY_MIN_RATIO * old[kind]:
                raise RuntimeError(f"sanity gate: the CRM returned {counts[kind]} {kind}, but {Path(d).name} had "
                                   f"{old[kind]}. The read is refused and not kept; nothing proposed. If the CRM really "
                                   "lost them, save a new starting copy (python -m maplecrest snapshot) and refresh again.")
            break


def fetch_inputs(mode=None, client=None):
    """Locations and accounts for a run.
    simulate: the website as saved in the simulation's starting snapshot + the simulated CRM (through the app's
              local API copy when `client` is given; the command line reads the same saved data directly).
    read, isolated (config.ISOLATED): the starting snapshot; nothing is fetched from the live website or CRM.
    read, live: reads the website and the CRM, saves them first (capture_inputs), then works from that copy."""
    mode = mode or config.MODE
    if mode == "simulate":
        return scraper.load_snapshot(config.sim_seed_dir()), (client or sim_client()).list_accounts()
    if config.ISOLATED:
        return scraper.load_snapshot(config.starting_snapshot()), (client or baseline_client()).list_accounts()
    snap = capture_inputs(client)
    return scraper.load_snapshot(snap), snapshot_accounts(snap)


def run(dry_run=False):
    locations, accounts = fetch_inputs()
    if dry_run:
        proposals, stats = classify.classify(locations, accounts, today(), contacts_for())
        stats.pop("results")
        for p in proposals:
            print(f"[{p['kind']}] {p['title']}")
            for o in p["operations"]:
                print("    ", o["op"], o.get("account_id", ""), o.get("set") or {k: v for k, v in (o.get("fields") or {"check": o.get("check")}).items() if k != "note"})
        print(stats)
        return stats
    stats = run_once(Store(), locations, accounts, contacts=contacts_for())
    print(f"[{config.MODE}] run {stats['run']} ok: {stats}")
    return stats


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    try:
        run(ap.parse_args().dry_run)
    except Exception as e:
        print(f"run failed: {e}", file=sys.stderr)
        sys.exit(1)
