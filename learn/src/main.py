"""Entry point named in wrangler.toml.

Cloudflare refuses a deploy when a Worker needs more than about a second of CPU to start,
so this file stays tiny and loads worker.py on the first request instead. Keep top-level
imports of our own modules out.

Compiling our modules takes about half a second, and the Free plan allows a request 10 ms.
So scripts/compile_worker.py compiles them before a deploy, into compiled_modules.py. When
that file is missing or doesn't fit, worker.py is compiled here, one part at a time: doing it
in one go needs so much memory that Cloudflare fails some requests with error 1101.
"""

import base64
import marshal
import re
import sys
import zlib
from importlib import import_module
from importlib.util import MAGIC_NUMBER, find_spec, module_from_spec, source_hash, spec_from_loader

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


class CompiledModules:
    """Import hook for the modules in compiled_modules.py."""

    def __init__(self, modules):
        self.modules = modules  # {name: code object}

    def find_spec(self, name, path=None, target=None):
        return spec_from_loader(name, self, origin=f"{name}.py") if name in self.modules else None

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        exec(self.modules[module.__name__], module.__dict__)


def _compiled_modules():
    """The modules compiled before the deploy, or {} unless they fit this Python and our source."""
    try:
        import compiled_modules as saved
        if saved.MAGIC != MAGIC_NUMBER:
            return {}
        for name, expected in saved.HASHES.items():
            source = find_spec(name).loader.get_source(name)
            if source_hash(source.encode("utf-8")) != expected:
                return {}
        return marshal.loads(zlib.decompress(base64.b64decode(saved.DATA)))
    except Exception as exc:
        print(f"compiled_modules not used: {type(exc).__name__}: {exc}")
        return {}


def load_worker():
    """Like import_module("worker"), but without compiling it when possible."""
    module = sys.modules.get("worker")
    if module is not None:
        return module
    compiled = _compiled_modules()
    if "worker" in compiled:
        hook = CompiledModules(compiled)
        sys.meta_path.insert(0, hook)
        try:
            module = import_module("worker")
        except BaseException:
            sys.meta_path.remove(hook)  # so that the next request can try again
            raise
    else:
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
