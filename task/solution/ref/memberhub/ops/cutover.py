"""Switch the runtime read/write backends by updating the persisted state file."""
from __future__ import annotations

import argparse
import json
import os
import sys

from ..stores import READ_BACKENDS, WRITE_BACKENDS, save_state, state_file_path, validate_state


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cut MemberHub over between SQLite and PostgreSQL")
    parser.add_argument("--read", required=True, choices=READ_BACKENDS)
    parser.add_argument("--write", required=True, choices=WRITE_BACKENDS)
    parser.add_argument("--state-file", default=None)
    args = parser.parse_args(argv)
    if args.state_file:
        os.environ["MEMBERHUB_STATE_FILE"] = args.state_file
    try:
        state = validate_state({"read_backend": args.read, "write_backend": args.write})
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if (state["read_backend"] == "postgres" or state["write_backend"] in ("postgres", "dual")) and not os.environ.get("MEMBERHUB_PG_URL"):
        print("MEMBERHUB_PG_URL is required for postgres or dual-write modes", file=sys.stderr)
        return 2
    path = state_file_path()
    saved = save_state(state)
    print(json.dumps({"state_file": str(path), "state": saved}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
