"""Small process checks for update.sh and scripts/upgrade.sh (stdlib only, Linux /proc).

    python scripts/app_check.py owner PORT              -> "PID<TAB>PGID<TAB>CWD" of whatever listens on PORT
    python scripts/app_check.py wait-free PORT SECONDS  -> exit 0 once nothing listens on PORT
    python scripts/app_check.py wait-ready PORT SECONDS PIDFILE TOKEN
        -> exit 0 once the app started from PIDFILE answers /app (and /bridge/v1/status when TOKEN is set)

wait-ready only accepts an answer from a process in the process group named by PIDFILE, so an old copy
still holding the port can never make a broken update look healthy.
"""

from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request


def listener(port: int) -> int | None:
    """PID of the process listening on 127.0.0.1/0.0.0.0/:: PORT, or None (or unknown: -1)."""
    hex_port = f"{port:04X}"
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(table) as fh:
                for line in fh.readlines()[1:]:
                    f = line.split()
                    if f[1].endswith(":" + hex_port) and f[3] == "0A":  # 0A = LISTEN
                        inodes.add(f[9])
        except OSError:
            pass
    if not inodes:
        return None
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                link = os.readlink(f"/proc/{pid}/fd/{fd}")
                if link.startswith("socket:[") and link[8:-1] in inodes:
                    return int(pid)
        except OSError:
            continue
    return -1  # something listens, but it belongs to a process we may not inspect


def owner(port: int) -> int:
    pid = listener(port)
    if pid is None:
        return 0
    if pid == -1:
        print("-1\t-1\t(a process of another user)")
        return 0
    try:
        cwd = os.readlink(f"/proc/{pid}/cwd")
        pgid = os.getpgid(pid)
    except OSError:
        cwd, pgid = "?", -1
    print(f"{pid}\t{pgid}\t{cwd}")
    return 0


def wait_free(port: int, seconds: float) -> int:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if listener(port) is None:
            return 0
        time.sleep(0.5)
    return 1


def _get(url: str, token: str = "") -> int:
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}"} if token else {}
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status


def wait_ready(port: int, seconds: float, pidfile: str, token: str) -> int:
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + seconds
    last = "no answer yet"
    while time.time() < deadline:
        try:
            with open(pidfile) as fh:
                group = int(fh.read().strip())
            os.kill(group, 0)
        except (OSError, ValueError):
            print(
                f"the app stopped while starting ({pidfile} names no running process)"
            )
            return 1
        pid = listener(port)
        if pid is not None and pid > 0:
            try:
                mine = os.getpgid(pid) == group
            except OSError:
                mine = False
            if not mine:
                print(
                    f"port {port} is held by another program (PID {pid}), not by the app that was just started"
                )
                return 1
            try:
                if _get(base + "/app") == 200 and (
                    not token or _get(base + "/bridge/v1/status", token) == 200
                ):
                    print(f"the app answers on http://localhost:{port}/app")
                    return 0
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code} from {e.url}"
            except OSError as e:
                last = str(e)
        time.sleep(1)
    print(f"no healthy answer on port {port} after {int(seconds)} s ({last})")
    return 1


if __name__ == "__main__":
    cmd, args = sys.argv[1], sys.argv[2:]
    if cmd == "owner":
        sys.exit(owner(int(args[0])))
    if cmd == "wait-free":
        sys.exit(wait_free(int(args[0]), float(args[1])))
    if cmd == "wait-ready":
        sys.exit(
            wait_ready(
                int(args[0]), float(args[1]), args[2], args[3] if len(args) > 3 else ""
            )
        )
    sys.exit(f"unknown command: {cmd}")
