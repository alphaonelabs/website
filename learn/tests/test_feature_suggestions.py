import asyncio, importlib.util, json, sqlite3, sys
from pathlib import Path
from types import ModuleType, SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]


class Resp:
    def __init__(self, body="", status=200, headers=None, **_):
        self.body, self.status, self.headers = body, status, headers or {}


def _load_worker():
    """Load worker.py with fake Cloudflare modules, then restore sys.modules."""
    workers = ModuleType("workers")
    workers.Response, workers.DurableObject = Resp, object
    ffi = ModuleType("pyodide.ffi")
    ffi.to_js = lambda value, **_: value
    fakes = {"js": MagicMock(), "workers": workers, "pyodide": ModuleType("pyodide"), "pyodide.ffi": ffi}
    with patch.dict(sys.modules, fakes):
        spec = importlib.util.spec_from_file_location("worker_fs", ROOT / "src" / "worker.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


w = _load_worker()