"""Shared ground for the FYERS suites: a throwaway cache, a fake deployment and a captured socket."""
import json
import atexit
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import plugin  # noqa: E402

KEY = "fake-secret"

# mkdtemp leaves the folder behind; remove every throwaway cache when the suite exits.
_SUITE_FOLDERS = set()


def _clean_suite_folders():
    for folder in _SUITE_FOLDERS:
        shutil.rmtree(folder, ignore_errors=True)


atexit.register(_clean_suite_folders)


def point_at(fake):
    host = f"http://127.0.0.1:{fake.port}"
    plugin.REST_HOST = host
    plugin.MASTER_HOST = host
    plugin.AUTH_URL = host + "/login"
    return host


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def fresh_cache():
    folder = tempfile.mkdtemp(prefix="fyers-suite-")
    _SUITE_FOLDERS.add(folder)
    plugin.local_app_data = lambda: folder
    return folder


def settings(fake=None, **extra):
    base = {"appId": "TEST123-100", "secretId": KEY,
            "redirectUri": "http://127.0.0.1:8080/callback", "product": "MIS"}
    base.update(extra)
    return base


def make_source(fake=None, **extra):
    fresh_cache()
    source = plugin.FyersSource()
    source.settings = settings(fake, **extra)
    source.app_id = source.settings["appId"]
    source.secret_id = source.settings["secretId"]
    source.redirect_uri = source.settings["redirectUri"]
    source.exchanges = [e.strip().upper() for e in source.settings.get("exchanges", "NSE,BSE,MCX").split(",") if e.strip()]
    source.token = fake.token if fake is not None else "fake-token"
    source.rest_ok = True
    return source


class CaptureSocket:
    def __init__(self):
        self.lock = threading.Lock()
        self.lines = []

    def sendall(self, line):
        with self.lock:
            self.lines.append(bytes(line).decode())

    def messages(self):
        with self.lock:
            return [json.loads(line) for line in self.lines]

    def notifications(self, method=None):
        out = [m for m in self.messages() if "method" in m and "id" not in m]
        return [m for m in out if method is None or m["method"] == method]

    def payloads(self, method):
        return [m.get("params") for m in self.notifications(method)]


def make_plugin(source):
    p = plugin.Plugin(source)
    p.alive = True
    p.sock = CaptureSocket()
    return p


def wait_until(predicate, timeout=5.0, interval=0.02):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()
