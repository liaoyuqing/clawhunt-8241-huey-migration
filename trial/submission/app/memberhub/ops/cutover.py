"""Safe backend cutover: validate a pair and atomically replace the state file.

Usage: python -m memberhub.ops.cutover --read {sqlite,postgres} \
           --write {sqlite,dual,postgres} [--state-file PATH]

Exit codes: 0 state written, 2 invalid pair / missing MEMBERHUB_PG_URL / IO error.
On failure the previous state file is left untouched.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..config import pg_url, state_file_path
from ..runtime import ALLOWED_PAIRS, write_state

READ_CHOICES = ("sqlite", "postgres")
WRITE_CHOICES = ("sqlite", "dual", "postgres")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m memberhub.ops.cutover")
    parser.add_argument("--read", required=True, choices=READ_CHOICES)
    parser.add_argument("--write", required=True, choices=WRITE_CHOICES)
    parser.add_argument("--state-file", default=None)
    args = parser.parse_args(argv)

    pair = (args.read, args.write)
    if pair not in ALLOWED_PAIRS:
        print(
            json.dumps(
                {
                    "status": "error",
                    "error": "invalid_backend_pair",
                    "read_backend": args.read,
                    "write_backend": args.write,
                }
            ),
            file=sys.stderr,
        )
        return 2

    needs_postgres = args.read == "postgres" or args.write in ("dual", "postgres")
    if needs_postgres and not pg_url():
        print(
            json.dumps({"status": "error", "error": "missing_MEMBERHUB_PG_URL"}),
            file=sys.stderr,
        )
        return 2

    state = {"read_backend": args.read, "write_backend": args.write}
    target = Path(args.state_file) if args.state_file else state_file_path()
    try:
        written = write_state(state, target)
    except Exception as exc:
        print(
            json.dumps({"status": "error", "error": f"state_write_failed: {exc}"}),
            file=sys.stderr,
        )
        return 2

    print(json.dumps(written, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
