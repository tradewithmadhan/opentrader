"""Throwaway cache, source wired to the fake API, and the app side of the connection."""
import atexit
import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import fake_api  # noqa: E402
import plugin  # noqa: E402

_FOLDERS = set()


def _clean():
    for folder in _FOLDERS:
        shutil.rmtree(folder, ignore_errors=True)


atexit.register(_clean)


def fresh_cache():
    folder = tempfile.mkdtemp(prefix="nse-api-suite-")
    _FOLDERS.add(folder)
    plugin.local_app_data = lambda: folder
    return folder


def make_source(fake):
    fresh_cache()
    source = plugin.Source()
    source._api_url_override = fake.url
    source._equity_list_url = fake.url + "/equity.csv"
    source._sme_list_url = fake.url + "/sme.csv"
    return source


class CaptureSocket:
    def __init__(self):
        self.lock = threading.Lock()
        self.lines = []

    def sendall(self, data):
        with self.lock:
            self.lines.extend(line for line in data.decode("utf-8").split("\n") if line.strip())

    def messages(self):
        with self.lock:
            lines = list(self.lines)
        return [json.loads(line) for line in lines]

    def payloads(self, method):
        return [m.get("params") for m in self.messages()
                if m.get("method") == method and "id" not in m]


def make_plugin(source):
    app = plugin.Plugin(source)
    app.alive = True
    app.sock = CaptureSocket()
    return app
