"""Worktrees (make worktree): own ports and database each, and no mix-ups between checkouts.

The script runs in throwaway repositories with a Makefile whose `install` does nothing.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def run(*args: str, cwd: Path, check: bool = True, **env: str) -> subprocess.CompletedProcess:
    result = subprocess.run(
        args, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, check=False
    )
    if check:
        assert result.returncode == 0, result.stdout + result.stderr
    return result


def git(*args: str, cwd: Path) -> str:
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
    return run("git", *identity, *args, cwd=cwd).stdout.strip()


def worktree(main: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return run("scripts/worktree.sh", *args, cwd=main, check=check)


def settings(path: Path) -> dict[str, str]:
    lines = (path / "data" / "worktree.mk").read_text().splitlines()
    return dict(line.split(" := ") for line in lines if " := " in line)


@pytest.fixture
def main(tmp_path: Path) -> Path:
    """A main checkout with an `origin`, holding the two scripts."""
    tmp_path = tmp_path.resolve()
    source = tmp_path / "source"
    (source / "scripts").mkdir(parents=True)
    for script in ("worktree.sh", "services.sh"):
        shutil.copy(ROOT / "scripts" / script, source / "scripts" / script)
    (source / "Makefile").write_text("install:\n\t@true\n")
    (source / ".gitignore").write_text("data/\n.claude/worktrees/\n")
    git("init", "-q", "-b", "main", cwd=source)
    git("add", "-A", cwd=source)
    git("commit", "-q", "-m", "start", cwd=source)
    run("git", "clone", "-q", str(source), str(tmp_path / "main"), cwd=tmp_path)
    return tmp_path / "main"


def test_each_worktree_gets_its_own_ports_and_clickhouse_database(main: Path):
    worktree(main, "new", "build/a")
    worktree(main, "new", "build/b")
    a, b = (settings(main / ".claude/worktrees" / name) for name in ("build+a", "build+b"))
    assert (a["DAGSTER_PORT"], a["API_PORT"]) == ("3101", "8101")
    assert (b["DAGSTER_PORT"], b["API_PORT"]) == ("3102", "8102")
    assert a["CLICKHOUSE_DATABASE"] == "core_metrics_wt_build_a"
    assert a["CLICKHOUSE"] == "0"


def test_setup_in_parallel_never_hands_out_the_same_ports(main: Path):
    """Agents start together, in worktrees Claude Code made with plain git."""
    paths = [main / ".claude/worktrees" / f"agent-{i}" for i in range(5)]
    for path in paths:
        git("worktree", "add", "-q", "-b", path.name, str(path), cwd=main)
    running = [subprocess.Popen(["scripts/worktree.sh", "setup"], cwd=path) for path in paths]
    assert [p.wait(timeout=60) for p in running] == [0] * 5
    assert {settings(p)["DAGSTER_PORT"] for p in paths} == {"3101", "3102", "3103", "3104", "3105"}


def test_a_new_worktree_starts_from_the_latest_main_on_origin(main: Path):
    source = main.parent / "source"
    git("commit", "-q", "--allow-empty", "-m", "merged meanwhile", cwd=source)
    worktree(main, "new", "build/a")
    head = git("rev-parse", "HEAD", cwd=main / ".claude/worktrees/build+a")
    assert head == git("rev-parse", "main", cwd=source)


def test_remove_refuses_uncommitted_work_and_keeps_the_branch(main: Path):
    worktree(main, "new", "build/a")
    path = main / ".claude/worktrees/build+a"
    (path / "new.txt").write_text("work")
    refused = worktree(main, "remove", "build/a", check=False)
    assert refused.returncode == 1 and "Uncommitted changes" in refused.stderr
    assert path.exists()

    (path / "new.txt").unlink()
    worktree(main, "remove", "build/a")
    assert not path.exists()
    assert "build/a" in git("branch", "--list", "build/a", cwd=main)


def test_setup_refuses_the_main_checkout(main: Path):
    assert "main checkout" in worktree(main, "setup", check=False).stderr
    assert not (main / "data").exists()


@pytest.mark.skipif(not shutil.which("lsof"), reason="ownership is only checked with lsof")
def test_a_service_of_another_checkout_is_not_mistaken_for_ours(main: Path):
    """The main checkout's Dagster answers on a port; only the main checkout may call it its own."""
    worktree(main, "new", "build/a")
    other = main / ".claude/worktrees/build+a"
    (main / "server_info").write_text("{}")  # the page services.sh asks Dagster for
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = str(s.getsockname()[1])
    # Port 1 never answers: no Metrics API and no ClickHouse in this test.
    ports = {"DAGSTER_PORT": port, "API_PORT": "1", "CLICKHOUSE_HTTP_PORT": "1", "CLICKHOUSE": "0"}
    server = subprocess.Popen(
        [sys.executable, "-m", "http.server", port, "--bind", "127.0.0.1"],
        cwd=main,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/server_info", timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        assert run("scripts/services.sh", "running", cwd=main, check=False, **ports).returncode == 0
        mine = run("scripts/services.sh", "running", cwd=other, check=False, **ports)
        assert mine.returncode != 0
        status = run("scripts/services.sh", "status", cwd=other, check=False, **ports)
        assert f"port {port} is in use by another checkout" in status.stdout
    finally:
        server.terminate()
        server.wait()
