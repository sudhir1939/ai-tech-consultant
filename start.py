"""Start the whole project with one command:   python start.py

First start: creates the Python environment, installs all packages and asks for nothing.
Every start: runs the three apps until you press Ctrl+C.

  1. Knowledge Brain    http://localhost:8001
  2. Inbox Agent        http://localhost:8002
  3. Meeting to Scope   http://localhost:8003

`python start.py --check` starts everything, checks that all three answer, and stops again.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
KNOWLEDGE, INBOX, MEETINGS = ROOT / "task1-knowledge-brain", ROOT / "task2-inbox-agent", ROOT / "task3-meeting-to-scope"
APPS = [("Knowledge Brain", 8001), ("Inbox Agent", 8002), ("Meeting to Scope", 8003)]


def fail(message: str) -> None:
    raise SystemExit(f"\nCannot start: {message}")


def get(url: str, timeout: float = 3) -> dict[str, object] | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as reply:
            return json.load(reply)  # type: ignore[no-any-return]
    except (urllib.error.URLError, OSError, ValueError):
        return None


def prepare() -> str:
    """Install what is missing. Returns the path of npm's program."""
    if sys.version_info < (3, 11):
        fail("Python 3.11 or newer is needed.")
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        fail("Node.js 22 is needed. Get it from https://nodejs.org")
    version = subprocess.run([node, "--version"], capture_output=True, text=True, check=True).stdout.strip()
    if int(version.lstrip("v").split(".")[0]) < 22:
        fail(f"Node.js 22 or newer is needed, found {version}.")
    if not (ROOT / ".env").exists():
        fail("the file .env is missing. Copy .env.example to .env and put your model key in it.")

    if not VENV_PYTHON.exists():
        print("First start: creating the Python environment...")
        subprocess.run([sys.executable, "-m", "venv", str(ROOT / ".venv")], check=True)
    wanted = "".join((task / "requirements.txt").read_text(encoding="utf-8-sig") for task in (KNOWLEDGE, MEETINGS))
    done = ROOT / ".venv" / "installed-requirements.txt"
    if not done.exists() or done.read_text(encoding="utf8") != wanted:
        print("Installing Python packages (about 200 MB; only the first time)...")
        files = [arg for task in (KNOWLEDGE, MEETINGS) for arg in ("-r", str(task / "requirements.txt"))]
        subprocess.run([str(VENV_PYTHON), "-m", "pip", "install", *files], check=True)
        done.write_text(wanted, encoding="utf8")
    if not (INBOX / "node_modules").exists():
        print("Installing Node packages...")
        subprocess.run([npm, "ci"], cwd=INBOX, check=True)
    return node


def wait_until_ready(processes: list[subprocess.Popen[bytes]], seconds: int = 120) -> None:
    waiting = dict(APPS)
    end = time.monotonic() + seconds
    while waiting:
        for name, port in list(waiting.items()):
            if get(f"http://127.0.0.1:{port}/health"):
                print(f"  ready: {name:<17} http://localhost:{port}")
                del waiting[name]
        if any(p.poll() is not None for p in processes):
            fail("one app stopped. Its error message is above.")
        if time.monotonic() > end:
            fail(f"no answer from {', '.join(waiting)}.")
        time.sleep(0.5)


def fill_empty_knowledge() -> None:
    """A fresh copy has no articles yet (they are not in git). Download them in the background."""
    health = get("http://127.0.0.1:8001/health") or {}
    if health.get("articles"):
        return
    request = urllib.request.Request(
        "http://127.0.0.1:8001/ingestion/run", data=b'{"describe_limit": 0}', headers={"Content-Type": "application/json"}
    )
    try:
        urllib.request.urlopen(request, timeout=30).close()
        print("\nThe Knowledge Brain is still empty. It now reads the help center, slowly, to be polite to its server.")
        print("This takes about 45 minutes. Progress: http://localhost:8001/status")
    except (urllib.error.URLError, OSError) as exc:
        print(f"\nThe Knowledge Brain is empty and the download did not start ({exc}).")
        print('Open http://localhost:8001/status and press "Update now".')


def main() -> None:
    busy = [f"{name} ({port})" for name, port in APPS if get(f"http://127.0.0.1:{port}/health")]
    if busy:
        fail(f"already running: {', '.join(busy)}. Close it first, or just open http://localhost:8001")
    sys.stdout.reconfigure(line_buffering=True)  # type: ignore[union-attr]  # show progress at once
    node = prepare()
    print("Starting the three apps...")
    processes: list[subprocess.Popen[bytes]] = []
    try:
        processes.append(subprocess.Popen([str(VENV_PYTHON), "-m", "kb.api"], cwd=KNOWLEDGE))
        processes.append(subprocess.Popen(
            [node, "--experimental-sqlite", "--no-warnings=ExperimentalWarning", "--import", "tsx", "src/server.ts"], cwd=INBOX))
        processes.append(subprocess.Popen([str(VENV_PYTHON), "-m", "scoper"], cwd=MEETINGS))
        wait_until_ready(processes)
        if "--check" in sys.argv:
            print("All three apps answer.")
            return
        fill_empty_knowledge()
        print("\nOpen http://localhost:8001. Press Ctrl+C here to stop everything.")
        while all(p.poll() is None for p in processes):
            time.sleep(1)
        print("One app stopped, so the others are stopped too. Its error message is above.")
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        for p in processes:
            if p.poll() is None:
                p.terminate()
        for p in processes:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    main()
