"""Set up the Maplecrest CRM sync on Windows, macOS or Linux. Run it once with Python 3.11 or newer:

    python install.py            (Windows: py install.py)

It creates a private Python environment in .venv, installs what the sync needs, asks for the CRM token
(saved in .env, which is never committed), and checks the setup. Running it again is safe.

    --no-token    do not ask for the token
    --skip-check  do not run the setup check at the end
Uses only Python's standard library.
"""
import argparse
import getpass
import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
PY = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
ENV_FILE = ROOT / ".env"


def step(text):
    print(f"\n== {text}")


def run(*cmd):
    subprocess.run([str(c) for c in cmd], check=True, cwd=ROOT)


def save_token(token):
    """Write CRM_TOKEN into .env (UTF-8), keeping any other settings already there."""
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.exists() else []
    lines = [l for l in lines if not l.startswith("CRM_TOKEN=")] + [f"CRM_TOKEN={token}"]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def has_token():
    return ENV_FILE.exists() and any(l.startswith("CRM_TOKEN=") and l[10:].strip()
                                     for l in ENV_FILE.read_text(encoding="utf-8").splitlines())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-token", action="store_true")
    ap.add_argument("--skip-check", action="store_true")
    args = ap.parse_args()

    if sys.version_info < (3, 11):
        sys.exit(f"Python 3.11 or newer is needed; this is {sys.version.split()[0]}. Install it from python.org.")

    step("Python environment (.venv)")
    if not PY.exists():
        venv.create(VENV, with_pip=True)
    print(f"ready: {PY}")

    step("Packages")
    run(PY, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", ROOT / "requirements.txt")
    print("installed")

    if not args.no_token:
        step("CRM token")
        if has_token() and input("A token is already saved. Replace it? [y/N] ").strip().lower() != "y":
            print("kept")
        else:
            token = getpass.getpass("Paste the CRM token (input hidden). Press Enter to use the bundled demo CRM, which needs none: ").strip()
            if token:
                save_token(token)
                print("saved in .env")
            else:
                print("skipped: the bundled demo CRM needs no token; add CRM_TOKEN=... to .env to use a real CRM")

    if not args.skip_check:
        step("Check")
        subprocess.run([str(PY), "-m", "maplecrest", "check"], cwd=ROOT)

    start = "run-app.bat (double-click)" if os.name == "nt" else (
        "run-app.command (double-click)" if sys.platform == "darwin" else "./run-app.sh")
    print(f"\nDone. Start the review app with {start}, or: {PY.relative_to(ROOT)} -m maplecrest app")


if __name__ == "__main__":
    main()
