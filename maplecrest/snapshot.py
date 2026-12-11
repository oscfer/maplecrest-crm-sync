"""Capture a starting snapshot: the website and the CRM exactly as they are now (GET requests only).

    python -m maplecrest snapshot                 # writes snapshots/baseline_<today>/
    python -m maplecrest snapshot --out DIR

The newest snapshots/baseline_* folder is the starting copy (or set SNAPSHOT_DIR): what Check the CRM compares
against. Nothing ships with the project: the first live refresh saves one automatically, from what it pulled from
the live website and CRM. This command saves a new one by hand. It refuses to overwrite an existing folder.
"""
import argparse
import datetime
import hashlib
import json
import shutil
from pathlib import Path

from . import config, scraper
from .crm import CRMClient


def capture(out_dir, client=None, site=None):
    out = Path(out_dir)
    if out.exists():
        raise FileExistsError(f"{out} already exists; snapshots are never overwritten.")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".partial")
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        locations = scraper.scrape(site, save_dir=tmp / "website")
        client = client or CRMClient()
        accounts = client.list_accounts()
        contacts = client.list_contacts()
        config.use_accounts(accounts)     # fails early if the CRM has no Maplecrest parent account
        crm = tmp / "crm"
        (crm / "accounts").mkdir(parents=True)
        (crm / "contacts").mkdir()
        (crm / "accounts_list.json").write_text(json.dumps(accounts, indent=1), encoding="utf-8")
        (crm / "contacts_list.json").write_text(json.dumps(contacts, indent=1), encoding="utf-8")
        for a in accounts:
            (crm / "accounts" / f"{a['account_id']}.json").write_text(json.dumps(a), encoding="utf-8")
        for c in contacts:
            (crm / "contacts" / f"{c['contact_id']}.json").write_text(json.dumps(c), encoding="utf-8")
        spec = config.starting_snapshot() / "crm" / "openapi.json"   # the API specification does not change per CRM
        if spec.exists():
            shutil.copy(spec, crm / "openapi.json")
        files = sorted(p for p in tmp.rglob("*") if p.is_file())
        manifest = {"captured_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "base_url": (site or config.SITE_URL), "method": "GET only",
                    "counts": {"accounts": len(accounts), "contacts": len(contacts), "community_pages": len(locations)},
                    "sha256": {p.relative_to(tmp).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
        (tmp / "MANIFEST.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        tmp.rename(out)          # only a complete snapshot ever appears under its final name
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def main(out=None):
    if out is None and __name__ == "__main__":
        ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
        ap.add_argument("--out", help="folder to create (default snapshots/baseline_<today>)")
        out = ap.parse_args().out
    out = Path(out) if out else config.SNAPSHOTS_DIR / f"baseline_{datetime.date.today().isoformat()}"
    print(f"Snapshot saved: {capture(out)}")


if __name__ == "__main__":
    main()
