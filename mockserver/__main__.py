"""python -m mockserver --port 8001 [--host 127.0.0.1] [--seed DIR]"""
import argparse

import uvicorn

from .app import DEFAULT_SEED, create_app


def main():
    p = argparse.ArgumentParser(prog="mockserver", description=__doc__)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8001)
    p.add_argument("--state-dir", default=None, help="keep the CRM's changes in this folder between runs (default: a temporary folder, deleted at exit)")
    p.add_argument("--seed", default=str(DEFAULT_SEED), help="saved snapshot to serve (default: %(default)s)")
    a = p.parse_args()
    uvicorn.run(create_app(a.seed, state_dir=a.state_dir), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
