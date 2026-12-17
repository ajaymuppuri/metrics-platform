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


def services(repo, command, api_port):
    env = {
        **os.environ,
        "NO_COLOR": "1",
        "CLICKHOUSE": "0",
        "CLICKHOUSE_HTTP_PORT": str(free_port()),
        "DAGSTER_PORT": str(free_port()),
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
