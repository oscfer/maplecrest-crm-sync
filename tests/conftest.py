"""Every test runs isolated and with live writes off: no request of any kind reaches the live CRM or website,
whatever the folder's .env says.
A test of a live path serves saved pages through a fake session and turns isolation off itself."""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

# The tests always work from their own data (a saved pull of the CRM and website, in tests/data), never
# from the copies a live refresh saved in snapshots/ (set before maplecrest is imported).
os.environ["SNAPSHOT_DIR"] = str(Path(__file__).resolve().parent / "data" / "baseline_saved")
os.environ["SNAPSHOTS_DIR"] = str(Path(__file__).resolve().parent / "data")   # never the live copies in snapshots/

# The tests never open the real data/state.db (importing the app opens its database): every state file goes to a
# temporary folder, deleted when the run ends.
_STATE = tempfile.mkdtemp(prefix="maplecrest-tests-")
os.environ["STATE_DIR"] = _STATE
atexit.register(shutil.rmtree, _STATE, True)

from maplecrest import config  # noqa: E402


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(config, "ISOLATED", True)
    monkeypatch.setattr(config, "WRITES_ENABLED", False)
