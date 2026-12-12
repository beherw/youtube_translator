"""Exercise relaunch, idle exit, and crash recovery with the packaged Python."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


APP = Path(sys.argv[1]).resolve()
PYTHON = APP / "python" / ("python.exe" if os.name == "nt" else "bin/python3")
START = """
import sys
import app
import webbrowser

app.IDLE_SECONDS = 3
def browser(address):
    print(address, flush=True)
    return True
webbrowser.open = browser

def load(self, url):
    import time
    time.sleep(4)
app.App.load = load
sys.argv = [sys.argv[0], '--data', sys.argv[1]]
app.main()
"""


def get(address, route, payload=None):
    request = Request(address + route)
    if payload is not None:
        request.data = json.dumps(payload).encode()
        request.add_header("Content-Type", "application/json")
    with urlopen(request, timeout=4) as response:
        return json.load(response)


def launch(root, processes):
    child = subprocess.Popen([str(PYTHON), "-B", "-X", "utf8", "-c", START, str(root)],
                             cwd=APP, stdout=subprocess.PIPE, text=True)
    processes.append(child)
    return child


def wait_for_address(root, child):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and child.poll() is None:
        try:
            address = (root / ".bel-dub-session").read_text("ascii")
            if get(address, "api/session") == {"session": True}:
                return address
        except OSError:
            time.sleep(0.1)
    raise AssertionError("Service did not start")


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory) / "中文配音工作室"
    processes = []
    try:
        primary = launch(root, processes)
        address = wait_for_address(root, primary)
        assert get(address, "api/load", {"url": "test"}) == {"ok": True}
        # A task outlives the idle timeout even with the browser closed.
        time.sleep(3.2)
        assert get(address, "api/status")["busy"]
        try:
            get(address, "api/exit", {})
        except HTTPError as error:
            assert error.code == 400
        else:
            raise AssertionError("Exit interrupted a running job")
        reopened = launch(root, processes)
        stdout, _ = reopened.communicate(timeout=10)
        assert reopened.returncode == 0 and stdout.strip() == address
        assert primary.wait(timeout=10) == 0
        assert not (root / ".bel-dub-session").exists()

        primary = launch(root, processes)
        address = wait_for_address(root, primary)
        primary.kill()
        primary.wait(timeout=5)
        # A leftover address and lock file cannot block the next launch.
        recovered = launch(root, processes)
        new_address = wait_for_address(root, recovered)
        assert new_address != address
        assert get(new_address, "api/exit", {}) == {"ok": True}
        assert recovered.wait(timeout=5) == 0
    finally:
        for child in processes:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
            child.stdout.close()
print("Relaunch, active task, idle exit, crash recovery, and explicit exit passed.")
