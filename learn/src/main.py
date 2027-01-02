"""Entry point named in wrangler.toml.

Cloudflare refuses a deploy when a Worker needs more than about a second of CPU to start,
and compiling worker.py alone can take that long. So this file stays tiny and loads
worker.py on the first request instead. Keep top-level imports of our own modules out.

worker.py is also too big to compile in one go: that needs so much memory that Cloudflare
fails some requests with error 1101. So it is compiled and run one part at a time.
"""

import re
import sys
from importlib.util import find_spec, module_from_spec

from workers import DurableObject

PART_SIZE = 50_000  # characters


def _parts(source):
    """Split source before top-level functions and classes, into parts of about PART_SIZE."""
    start = 0
    for match in re.finditer(r"^(?:async def|def|class) ", source, re.MULTILINE):
        if match.start() - start >= PART_SIZE:
            yield source[start:match.start()]
            start = match.start()
    yield source[start:]


def _run_in_parts(source, filename, namespace):
    line = 0
    pending = ""
    error = None
    for part in _parts(source):
        pending += part
        try:
            # The blank lines keep line numbers in tracebacks right.
            code = compile("\n" * line + pending, filename, "exec", dont_inherit=True)
        except SyntaxError as exc:
            # Cut inside a string or after a decorator: try again with the next part added.
            error = exc
            continue
        line += pending.count("\n")
        pending = ""
        exec(code, namespace)
    if pending:
        raise error


def load_worker():
    """Like import_module("worker"), with a much lower memory peak."""
    module = sys.modules.get("worker")
    if module is None:
        spec = find_spec("worker")
        module = module_from_spec(spec)
        sys.modules["worker"] = module
        try:
            _run_in_parts(spec.loader.get_source("worker"), spec.origin, module.__dict__)
        except BaseException:
            sys.modules.pop("worker", None)
            raise
    return module


async def on_fetch(request, env):
    return await load_worker().on_fetch(request, env)


async def on_scheduled(event, env, ctx):
    return await load_worker().on_scheduled(event, env, ctx)


def _lazy(name):
    """A Durable Object class that hands everything to the class of that name in worker.py."""

    class Lazy(DurableObject):
        def __init__(self, ctx, env):
            super().__init__(ctx, env)
            self._object = getattr(load_worker(), name)(ctx, env)

        def __getattr__(self, attribute):  # only called for what this class lacks
            if attribute == "_object":
                raise AttributeError(attribute)
            return getattr(self._object, attribute)

    Lazy.__name__ = Lazy.__qualname__ = name
    return Lazy


ClassroomDO = _lazy("ClassroomDO")
PresenceDO = _lazy("PresenceDO")
RateLimiterDO = _lazy("RateLimiterDO")  # its class arrives with the shared login limits (#1207)
