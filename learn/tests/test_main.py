"""main.py must stay small and export everything wrangler.toml names."""

import importlib
import re
import sys
from pathlib import Path

from tests.helpers import MockRequest, load_worker, make_env

LEARN = Path(__file__).resolve().parents[1]
worker = load_worker()


def test_entry_point_does_not_load_the_app_at_startup(monkeypatch):
    for name in ("worker", "main"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    importlib.import_module("main")
    assert "worker" not in sys.modules


def test_entry_point_exports_every_durable_object():
    config = (LEARN / "wrangler.toml").read_text()
    assert 'main = "src/main.py"' in config
    main = importlib.import_module("main")
    for name in re.findall(r'class_name = "(\w+)"', config):
        assert hasattr(main, name) and hasattr(worker, name)


async def test_entry_point_passes_requests_and_objects_on(monkeypatch):
    main = importlib.import_module("main")

    class Room:
        def __init__(self, ctx, env):
            self.ctx = ctx

        async def on_fetch(self, request):
            return self.ctx, request

    monkeypatch.setitem(sys.modules, "worker", worker)
    monkeypatch.setattr(worker, "ClassroomDO", Room)
    assert await main.ClassroomDO("ctx", "env").on_fetch("request") == ("ctx", "request")
    response = await main.on_fetch(MockRequest(url="http://localhost/api/nope"), make_env())
    assert response.status == 404
