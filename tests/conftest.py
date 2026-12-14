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
"""

from __future__ import annotations

import os
import uuid

import pytest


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
