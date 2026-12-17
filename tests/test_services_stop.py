"""scripts/services.sh running / stop: name what answers, stop only our own processes.

Each test copies the script into a throwaway "repo", so ROOT is that folder, and points
all three service ports at free ports. Nothing here touches the default ports.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "services.sh"

# A server that answers 200 on every path, like /health.
SERVER = """
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass

port = int(sys.argv[sys.argv.index("--port") + 1])
HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / "services.sh")
    return root


@pytest.fixture
def procs():
    started = []
    yield started
    for p in started:
        p.kill()
        p.wait()


# A stand-in for Dagster's process tree. "leader" starts a "child" (the listener) in the same
# process group and reaps it; "lonely" ignores SIGCHLD and just sleeps. Each one answers SIGTERM
# by exiting after a second and writing <marker dir>/term-<role>; a SIGKILL leaves no marker.
TREE = """
import os, signal, subprocess, sys, time
role, marks = sys.argv[1], sys.argv[2]
port = sys.argv[3] if len(sys.argv) > 3 else None
child = None

def term(*a):
    time.sleep(1)
    if child:
        child.wait()
    open(os.path.join(marks, "term-" + role), "w").close()
    os._exit(0)

signal.signal(signal.SIGTERM, term)
if role == "child":
    from http.server import BaseHTTPRequestHandler, HTTPServer
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
        def log_message(self, *a): pass
    HTTPServer(("127.0.0.1", int(port)), H).serve_forever()
else:
    if role == "lonely":
        signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    child_script = os.environ["CHILD_SCRIPT"]
    child = subprocess.Popen([sys.executable, child_script, "child", marks, port])
    while True:
        time.sleep(1)
"""


def services(repo, command, api_port, dagster_port=None, clickhouse_port=None):
    env = {
        **os.environ,
        "NO_COLOR": "1",
        "CLICKHOUSE": "0",
        "CLICKHOUSE_HTTP_PORT": str(clickhouse_port or free_port()),
        "DAGSTER_PORT": str(dagster_port or free_port()),
        "API_PORT": str(api_port),
    }
    return subprocess.run(
        ["bash", str(repo / "scripts" / "services.sh"), command],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def answers(port) -> bool:
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
        return True
    except OSError:
        return False


def start(procs, argv, port, cwd):
    p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    procs.append(p)
    for _ in range(300):
        if answers(port):
            return p
        time.sleep(0.1)
    raise AssertionError("dummy server didn't start")


def test_running_names_the_service_that_answers(repo, procs, tmp_path):
    port = free_port()
    (tmp_path / "server.py").write_text(SERVER)
    start(procs, [sys.executable, str(tmp_path / "server.py"), "--port", str(port)], port, tmp_path)
    result = services(repo, "running", port)
    assert result.returncode == 0
    assert result.stdout.strip() == f"Metrics API is answering on port {port}."
    assert services(repo, "running", free_port()).returncode != 0


def test_stop_leaves_an_unrelated_process_and_fails_naming_it(repo, procs, tmp_path):
    port = free_port()
    (tmp_path / "server.py").write_text(SERVER)
    p = start(
        procs, [sys.executable, str(tmp_path / "server.py"), "--port", str(port)], port, tmp_path
    )
    result = services(repo, "stop", port)
    assert result.returncode != 0
    assert f"Port {port} is held by" in result.stdout
    assert f"(pid {p.pid})" in result.stdout
    assert "API_PORT=" in result.stdout
    assert "Stopped." not in result.stdout
    assert p.poll() is None and answers(port)


def test_stop_stops_our_own_api_without_a_pid_file(repo, procs):
    port = free_port()
    stub = repo / ".venv" / "bin" / "uvicorn"
    stub.parent.mkdir(parents=True)
    stub.write_text(SERVER)
    # Same command line as `make run` starts, with the stub as uvicorn.
    p = start(
        procs,
        [
            sys.executable,
            str(stub),
            "--app-dir",
            "packages",
            "metrics_api.app:app",
            "--port",
            str(port),
        ],
        port,
        repo,
    )
    result = services(repo, "stop", port)
    assert result.returncode == 0, result.stdout
    assert "Stopped." in result.stdout
    assert p.wait(timeout=10) is not None
    assert not answers(port)


def test_stop_with_nothing_running_succeeds(repo):
    result = services(repo, "stop", free_port())
    assert result.returncode == 0
    assert "Stopped." in result.stdout


def test_stop_ignores_a_worktrees_api(repo, procs):
    port = free_port()
    worktree = repo / ".claude" / "worktrees" / "other"
    stub = worktree / ".venv" / "bin" / "uvicorn"
    stub.parent.mkdir(parents=True)
    stub.write_text(SERVER)
    p = start(
        procs,
        [
            sys.executable,
            str(stub),
            "--app-dir",
            "packages",
            "metrics_api.app:app",
            "--port",
            str(port),
        ],
        port,
        worktree,
    )
    result = services(repo, "stop", port)
    assert result.returncode != 0
    assert f"Port {port} is held by" in result.stdout
    assert p.poll() is None and answers(port)


def tree(repo, tmp_path, procs, leader_role, leader_script, port):
    """Start the dummy tree; returns (leader, marks dir). The child (listener) always looks like ours."""
    marks = tmp_path / "marks"
    marks.mkdir()
    child_script = repo / ".venv" / "bin" / "dagster"
    child_script.parent.mkdir(parents=True)
    child_script.write_text(TREE)
    leader_script.write_text(TREE)
    env = {**os.environ, "CHILD_SCRIPT": str(child_script)}
    leader = subprocess.Popen(
        [sys.executable, str(leader_script), leader_role, str(marks), str(port)],
        cwd=leader_script.parent,
        env=env,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    procs.append(leader)
    for _ in range(300):
        if answers(port):
            return leader, marks
        time.sleep(0.1)
    raise AssertionError("dummy tree didn't start")


def test_stop_stops_our_dagster_group_with_term_and_spares_outsiders(repo, procs, tmp_path):
    port = free_port()
    # The leader's command line has "dagster" and the repo path, like `.venv/bin/dagster dev`.
    leader_script = repo / ".venv" / "bin" / "dagster-leader"
    leader, marks = tree(repo, tmp_path, procs, "leader", leader_script, port)
    outsider = subprocess.Popen(["sleep", "60"])
    procs.append(outsider)
    result = services(repo, "stop", free_port(), dagster_port=port)
    assert result.returncode == 0, result.stdout
    assert leader.wait(timeout=10) == 0
    assert not answers(port)
    # Both exited through their SIGTERM handler, not SIGKILL.
    assert (marks / "term-leader").exists() and (marks / "term-child").exists()
    assert outsider.poll() is None


def test_stop_kills_only_the_listener_when_the_group_leader_is_not_ours(repo, procs, tmp_path):
    port = free_port()
    leader, marks = tree(repo, tmp_path, procs, "lonely", tmp_path / "leader.py", port)
    result = services(repo, "stop", free_port(), dagster_port=port)
    assert result.returncode == 0, result.stdout
    assert not answers(port)
    assert (marks / "term-child").exists()
    assert leader.poll() is None
    assert not (marks / "term-leader").exists()


def test_clickhouse_zero_leaves_clickhouse_alone(repo, procs, tmp_path):
    ch_port = free_port()
    (tmp_path / "server.py").write_text(SERVER)
    p = start(
        procs,
        [sys.executable, str(tmp_path / "server.py"), "--port", str(ch_port)],
        ch_port,
        tmp_path,
    )
    # ClickHouse looks installed, and clickhousectl records every call it gets.
    (repo / "data" / "clickhouse").mkdir(parents=True)
    (repo / "data" / "clickhouse" / ".initialised").touch()
    calls = tmp_path / "clickhousectl-calls"
    ctl = tmp_path / "clickhousectl"
    ctl.write_text(f'#!/bin/bash\necho "$@" >> {calls}\n')
    ctl.chmod(0o755)
    api_port, dagster_port = free_port(), free_port()

    def run(command, **extra):
        env = {
            **os.environ,
            "NO_COLOR": "1",
            "CLICKHOUSE": "0",
            "CLICKHOUSECTL": str(ctl),
            "CLICKHOUSE_HTTP_PORT": str(ch_port),
            "DAGSTER_PORT": str(dagster_port),
            "API_PORT": str(api_port),
            **extra,
        }
        return subprocess.run(
            ["bash", str(repo / "scripts" / "services.sh"), command],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )

    # `run` exits at once (.venv/bin/dagster is missing), and its EXIT trap runs stop_all.
    result = run("run", FRESH="0", UV="false")
    assert "Stopped." in result.stdout, result.stdout
    assert not calls.exists()
    result = run("stop")
    assert result.returncode == 0, result.stdout
    assert not calls.exists()
    assert p.poll() is None and answers(ch_port)
    result = services(repo, "running", api_port, dagster_port, ch_port)
    assert result.returncode != 0
    assert "ClickHouse" not in result.stdout
