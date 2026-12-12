"""Coordinate launchers that share one local workspace."""

from contextlib import contextmanager
import errno
import os
import re
import tempfile
import time
from urllib.request import ProxyHandler, build_opener


LOCAL_HTTP = build_opener(ProxyHandler({}))


@contextmanager
def workspace_lock(path):
    # The OS releases the lock after a crash. Keep the file so all launchers
    # always lock the same object, including while another process exits.
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno not in {errno.EACCES, errno.EAGAIN}:
                raise
            yield False
        else:
            yield True


def publish(path, address):
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".session-")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as handle:
            handle.write(address)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def current_address(path):
    try:
        address = path.read_text(encoding="ascii")
        if not re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/[\w-]{32}/", address, re.ASCII):
            return None
        with LOCAL_HTTP.open(address + "api/session", timeout=0.5) as response:
            if response.read(32) == b'{"session": true}':
                return address
    except (OSError, ValueError):
        pass
    return None


def launch(root, run_server, open_page):
    root.mkdir(parents=True, exist_ok=True)
    address_file = root / ".bel-dub-session"
    deadline = time.monotonic() + 15
    while True:
        with workspace_lock(root / ".bel-dub-lock") as owns_workspace:
            if owns_workspace:
                return run_server(address_file)
        address = current_address(address_file)
        if address:
            return open_page(address)
        if time.monotonic() >= deadline:
            raise RuntimeError("配音工具正在啟動或無法回應，請稍後重新開啟。")
        time.sleep(0.2)
