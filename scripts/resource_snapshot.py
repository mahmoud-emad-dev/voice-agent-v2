"""Measure the service's startup time, idle memory and CPU, and append one ledger record.

Starts the real server (`uvicorn vagent.main:create_app --factory`) on a free local port,
waits for /health/ready, samples the idle process, then stops it with SIGINT and checks it
shut down cleanly. Linux only (reads /proc). Usage:

    uv run python scripts/resource_snapshot.py [--idle-seconds 2] [--ledger PATH]
"""

import argparse
import platform
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from vagent import __version__
from vagent.config import Settings
from vagent.observability.measurement import ResourceSnapshot, append_record, read_process_usage

READY_TIMEOUT_S = 30.0
SHUTDOWN_TIMEOUT_S = 10.0


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def wait_until_ready(url: str, server: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_S
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"server exited during startup with code {server.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except urllib.error.URLError, ConnectionError:
            pass  # not listening or not ready yet; poll again
        time.sleep(0.01)
    raise TimeoutError(f"server not ready within {READY_TIMEOUT_S}s")


def measure(settings: Settings, idle_seconds: float) -> ResourceSnapshot:
    sha = git("rev-parse", "HEAD")
    port = free_port()
    started = time.perf_counter()
    # Run uvicorn directly (not through `uv run`) so the measured pid is the server itself.
    command = [sys.executable, "-m", "uvicorn", "vagent.main:create_app", "--factory"]
    server = subprocess.Popen(
        [*command, "--host", "127.0.0.1", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_until_ready(f"http://127.0.0.1:{port}/health/ready", server)
        startup_ms = (time.perf_counter() - started) * 1000
        at_ready = read_process_usage(server.pid)
        time.sleep(idle_seconds)
        idle = read_process_usage(server.pid)
    finally:
        server.send_signal(signal.SIGINT)
        exit_code: int | None
        try:
            exit_code = server.wait(timeout=SHUTDOWN_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
            exit_code = None

    return ResourceSnapshot(
        commit_time=datetime.fromisoformat(git("show", "-s", "--format=%cI", sha)),
        git_sha=sha,
        git_dirty=bool(git("status", "--porcelain", "--untracked-files=no")),
        service=settings.runtime.service_name,
        version=__version__,
        environment=settings.runtime.environment,
        python=platform.python_version(),
        platform=f"{platform.system()} {platform.release()} {platform.machine()}",
        startup_to_ready_ms=round(startup_ms, 1),
        startup_cpu_s=round(at_ready.cpu_seconds, 2),
        idle_rss_mb=round(idle.rss_bytes / 2**20, 1),
        idle_cpu_percent=round((idle.cpu_seconds - at_ready.cpu_seconds) / idle_seconds * 100, 1),
        idle_window_s=idle_seconds,
        clean_shutdown=exit_code == 0,
    )


def main(argv: list[str] | None = None) -> int:
    settings = Settings()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--idle-seconds", type=float, default=2.0)
    parser.add_argument("--ledger", type=Path, default=settings.observability.resource_ledger_path)
    args = parser.parse_args(argv)

    snapshot = measure(settings, args.idle_seconds)
    append_record(args.ledger, snapshot)
    print(snapshot.model_dump_json(indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
