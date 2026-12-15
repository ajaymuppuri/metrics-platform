"""Shared fixtures. pytest loads this file for every test module in tests/.

ClickHouse (docs/adr/0007): tests that take `ch` or `ch_database` talk to a ClickHouse
server. Settings come from the environment, with defaults that match the local server
`make run` starts:

    CLICKHOUSE_HOST      localhost
    CLICKHOUSE_PORT      8123
    CLICKHOUSE_USER      default
    CLICKHOUSE_PASSWORD  (empty)

Without a reachable server those tests are skipped, unless CLICKHOUSE_REQUIRED=1 (set in
CI), where they fail instead, so CI can't silently skip them. Each test gets its own
throwaway database, so a real `core_metrics` database on a laptop is never touched.

If CLICKHOUSE_FINDINGS names a file, `record_finding` appends a line to it; CI turns
those lines into notices on the run.

Parallel runs (pytest-xdist, `-n auto --dist loadfile` in pyproject.toml): a test file runs
in one worker, and every fixture and temporary folder is per worker or per test. What the
workers share is `dbt/target`, which is only read while they run: `pytest_configure` below
makes sure `dbt parse` has written it before they start, and tests that run dbt send its
artifacts and log to their own lake folder (`test_dbt_ducklake.run`).
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DBT_PROJECT = ROOT / "dbt"


def pytest_configure(config) -> None:
    """Once per run, before xdist starts its workers: bring dbt/target up to date.

    Tests read dbt/target (Dagster definitions, `mf`, the sink's table list) but never write
    it, so parallel workers can't clobber each other's manifest. It's rewritten here, serially,
    only if the project changed since the last parse (the same test as in definitions.py).
    """
    if hasattr(config, "workerinput"):  # an xdist worker: the controller already did this
        return
    manifest = DBT_PROJECT / "target" / "manifest.json"
    sources = [DBT_PROJECT / "dbt_project.yml", DBT_PROJECT / "profiles.yml"]
    sources += [p for folder in ("models", "macros") for p in (DBT_PROJECT / folder).rglob("*")]
    if (
        manifest.exists()
        and manifest.with_name("semantic_manifest.json").exists()
        and not any(p.is_file() and p.stat().st_mtime > manifest.stat().st_mtime for p in sources)
    ):
        return
    env = {
        **os.environ,
        "METRICS_DATA_DIR": str(ROOT / "data"),
        "DBT_PROFILES_DIR": str(DBT_PROJECT),
        "DO_NOT_TRACK": "1",
    }
    done = subprocess.run(
        [str(Path(sys.executable).parent / "dbt"), "parse"],
        cwd=DBT_PROJECT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        pytest.exit(f"dbt parse failed:\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}", 1)


def record_finding(text: str) -> None:
    """Note something a ClickHouse test observed (CI shows it on the run's summary)."""
    path = os.environ.get("CLICKHOUSE_FINDINGS")
    if path:
        with open(path, "a") as f:
            f.write(text.replace("\n", " ") + "\n")


@pytest.fixture(scope="session")
def ch():
    """A clickhouse_connect client, or a skip (a failure in CI) if there's no server."""
    clickhouse_connect = pytest.importorskip("clickhouse_connect")
    settings = {
        "host": os.environ.get("CLICKHOUSE_HOST", "localhost"),
        "port": int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        "username": os.environ.get("CLICKHOUSE_USER", "default"),
        "password": os.environ.get("CLICKHOUSE_PASSWORD", ""),
    }
    try:
        client = clickhouse_connect.get_client(**settings, connect_timeout=3)
    except Exception as e:  # noqa: BLE001 - any connection failure means "no server"
        where = f"{settings['host']}:{settings['port']} as {settings['username']}"
        message = f"No ClickHouse at {where}: {type(e).__name__}: {e}"
        if os.environ.get("CLICKHOUSE_REQUIRED") == "1":
            pytest.fail(message)
        pytest.skip(message)
    record_finding(f"server version {client.server_version}")
    yield client
    client.close()


@pytest.fixture
def ch_database(ch) -> str:
    """A throwaway database for one test, dropped afterwards."""
    name = f"test_{uuid.uuid4().hex[:8]}"
    ch.command(f"CREATE DATABASE {name}")
    try:
        yield name
    finally:
        ch.command(f"DROP DATABASE IF EXISTS {name}")


@pytest.fixture(scope="session")
def starting_history(tmp_path_factory) -> Path:
    """The starting history (examples/landing) landed, loaded into raw and built through
    every layer, once per pytest process, for tests that only read the lake.

    READ-ONLY: no test that takes this may write to the lake (dbt, raw loader, landing). A test
    that changes the lake builds its own. With pytest-xdist a test file runs in one worker, and
    each worker builds this once, the first time one of its files asks for it. dbt's artifacts
    are in `dbt_target(lake)`.
    """
    from test_dbt_ducklake import run, write_landing_and_load_raw

    data_dir = tmp_path_factory.mktemp("starting_history")
    write_landing_and_load_raw(data_dir)
    run("dbt", "build", "--full-refresh", data_dir=data_dir)
    return data_dir
