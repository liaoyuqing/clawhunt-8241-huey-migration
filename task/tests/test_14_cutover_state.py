import json
import os
from pathlib import Path

from conftest import Case, PG_DSN, cli_env, run_cli


def test_cutover_state_machine_validation_and_status():
    case = Case("cu")
    state = Path(case.state)
    assert not state.exists()

    for read, write in (("sqlite", "sqlite"), ("sqlite", "dual"), ("postgres", "dual"), ("postgres", "postgres")):
        proc = case.cutover(read, write)
        assert proc.returncode == 0
        assert json.loads(state.read_text()) == {"read_backend": read, "write_backend": write}
        printed = json.loads(proc.stdout.strip().splitlines()[-1])
        assert printed.get("state", printed) == {"read_backend": read, "write_backend": write}

    before = state.read_text()
    for read, write in (("postgres", "sqlite"), ("sqlite", "postgres"), ("sqlite", "bogus")):
        proc = run_cli(["cutover", "--read", read, "--write", write, "--state", case.state], check=False)
        assert proc.returncode == 2, (read, write, proc.stdout, proc.stderr)
        assert state.read_text() == before
    assert json.loads(state.read_text()) == {"read_backend": "postgres", "write_backend": "postgres"}

    env = cli_env()
    env.pop("HUEY_PG_DSN", None)
    proc = run_cli(["cutover", "--read", "postgres", "--write", "dual", "--state", case.state],
                   env=env, check=False)
    assert proc.returncode == 2
    assert state.read_text() == before

    status = run_cli(["status", "--state", case.state])
    assert json.loads(status.stdout.strip().splitlines()[-1]) == {"read_backend": "postgres", "write_backend": "postgres"}
    default_env = cli_env(HUEY_STATE_FILE=case.state)
    status2 = run_cli(["status"], env=default_env)
    assert json.loads(status2.stdout.strip().splitlines()[-1]) == {"read_backend": "postgres", "write_backend": "postgres"}