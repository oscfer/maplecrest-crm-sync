"""Starts the bundled mock website and CRM (python -m mockserver) when the settings point at it and it is not running.

Only for a local SITE_URL (127.0.0.1 or localhost). A real server, or isolation, is never touched.
The mock runs as a separate process and is stopped when this program exits. Its changes are kept in
STATE_DIR/mock_crm (never the file the app's simulate mode uses), so what write mode wrote is still there next time.
"""
import atexit
import subprocess
import sys
import time
from urllib.parse import urlparse

import requests

from . import config, site


def _answers(url, needle):
    """True when `url` answers with a page whose <title> contains `needle` (case ignored)."""
    try:
        r = requests.get(url, timeout=2)
    except requests.RequestException:
        return False
    head = r.text.lower().split("</title>")[0]
    return r.status_code == 200 and needle.lower() in head.split("<title>")[-1]


def ensure_running():
    """Make sure the bundled mock answers at SITE_URL. Returns the process it started, or None."""
    u = urlparse(config.SITE_URL)
    if config.ISOLATED or u.hostname not in ("127.0.0.1", "localhost") or not u.port:
        return None
    ours = site.OPERATOR_NAME.split()[0]
    if _answers(config.SITE_URL + "/", ours):
        return None
    if _port_busy(u.hostname, u.port):
        raise RuntimeError(f"port {u.port} is used by another program, not the bundled mock. "
                           f"Stop that program, or set SITE_URL to another port and start the mock there.")
    proc = subprocess.Popen([sys.executable, "-m", "mockserver", "--host", u.hostname, "--port", str(u.port),
                             "--state-dir", str(config.STATE_DIR / "mock_crm")],
                            cwd=config.ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    atexit.register(lambda: (proc.poll() is None) and proc.terminate())
    for _ in range(60):
        if proc.poll() is not None:
            raise RuntimeError("the bundled mock exited at start; run `python -m mockserver` to see why")
        if _answers(config.SITE_URL + "/", ours):
            return proc
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("the bundled mock did not start within 30 seconds")


def _port_busy(host, port):
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex((host, port)) == 0
