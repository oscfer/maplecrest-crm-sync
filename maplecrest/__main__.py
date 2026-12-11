"""The sync's commands, the same on Windows, macOS and Linux:

    python -m maplecrest app        start the review app and open it in the browser (Ctrl+C stops it)
    python -m maplecrest run        refresh the proposals; the daily schedule runs this (--dry-run prints only)
    python -m maplecrest snapshot   save the website and the CRM as they are now (read only)
    python -m maplecrest check      check the setup: token, starting data, the operator's parent account

Use the Python inside .venv (install.py creates it), or the run-app wrapper for your system.
"""
import argparse
import socket
import sys
import threading
import webbrowser

import requests

from . import config
from .crm import CRMClient


def _port_in_use(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def _is_this_app(url):
    try:
        return "crm review" in requests.get(url, timeout=2).text.lower().split("</title>")[0]
    except requests.RequestException:
        return False


def cmd_app(args):
    url = f"http://127.0.0.1:{args.port}"
    if _port_in_use(args.port):
        if _is_this_app(url):
            print(f"The app is already running. Opening {url}")
            webbrowser.open(url)
            return 0
        print(f"Port {args.port} is used by another program, not this app. "
              f"Stop it, or start this app on another port: python -m maplecrest app --port {args.port + 1}",
              file=sys.stderr)
        return 1
    from . import bundled_mock
    bundled_mock.ensure_running()
    if not args.no_browser:
        threading.Timer(1.5, webbrowser.open, [url]).start()
    print(f"Maplecrest review app at {url} (starts in read mode). Press Ctrl+C to stop.")
    sys.path.insert(0, str(config.ROOT))
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=args.port)
    return 0


def cmd_run(args):
    from . import bundled_mock, pipeline
    bundled_mock.ensure_running()
    pipeline.run(args.dry_run)
    return 0


def cmd_snapshot(args):
    from . import snapshot
    snapshot.main(args.out)
    return 0


def cmd_check(args):
    """Each line: OK or a problem with what to do."""
    ok = True

    def line(good, text):
        nonlocal ok
        ok &= good
        print(("OK       " if good else "PROBLEM  ") + text)

    line(sys.version_info >= (3, 11), f"Python {sys.version.split()[0]} (3.11 or newer needed)")
    line(bool(config.CRM_TOKEN), "CRM token in .env" if config.CRM_TOKEN else
         "no CRM token: run install.py again, or add CRM_TOKEN=... to .env")
    snap = config.starting_snapshot()
    from . import pipeline
    if config.has_copy(snap):
        line(True, f"starting copy: {snap.name}, pulled from the live CRM on {config.snapshot_date(snap)}")
        accounts = pipeline.baseline_accounts
    elif config.ISOLATED:
        line(False, "isolated, and no copy of the CRM saved yet: turn isolation off and refresh once")
        return 1
    else:
        print("NOTE     no starting copy yet: the first refresh saves what it pulls from the live CRM as the starting copy")
        accounts = lambda: CRMClient(writes_enabled=False).list_accounts()      # reads only
    try:
        parent = config.use_accounts(accounts())
        line(True, f"'{config.MAPLECREST_PARENT_NAME}' parent account found: {parent}; "
                   f"{len(config.ACQUIRED_PARENT_IDS)} acquired brand(s) found")
    except config.ParentNotFound as e:
        line(False, str(e))
    if config.ISOLATED:
        print("NOTE     isolated: nothing contacts the live CRM or website yet, so the checks above use the saved data.")
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m maplecrest", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    a = sub.add_parser("app", help="start the review app")
    a.add_argument("--port", type=int, default=8010)
    a.add_argument("--no-browser", action="store_true", help="do not open the browser")
    a.set_defaults(fn=cmd_app)
    r = sub.add_parser("run", help="refresh the proposals (what the daily schedule runs)")
    r.add_argument("--dry-run", action="store_true", help="print the proposals, store nothing")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("snapshot", help="save the website and the CRM as they are now")
    s.add_argument("--out", help="folder to create (default snapshots/baseline_<today>)")
    s.set_defaults(fn=cmd_snapshot)
    sub.add_parser("check", help="check the setup").set_defaults(fn=cmd_check)
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except KeyboardInterrupt:
        return 0
    except Exception as e:                      # a clear one-line message, not a traceback
        print(f"{args.command} failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
