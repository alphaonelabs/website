"""Entry point named in wrangler.toml.

Cloudflare refuses a deploy when a Worker needs more than about a second of CPU to start,
and compiling worker.py alone can take that long. So this file stays tiny and loads
worker.py on the first request instead. Keep top-level imports of our own modules out.
"""

from importlib import import_module

from workers import DurableObject


async def on_fetch(request, env):
    return await import_module("worker").on_fetch(request, env)


async def on_scheduled(event, env, ctx):
    return await import_module("worker").on_scheduled(event, env, ctx)


def _lazy(name):
    """A Durable Object class that hands everything to the class of that name in worker.py."""

    class Lazy(DurableObject):
        def __init__(self, ctx, env):
            super().__init__(ctx, env)
            self._object = getattr(import_module("worker"), name)(ctx, env)

        def __getattr__(self, attribute):  # only called for what this class lacks
            if attribute == "_object":
                raise AttributeError(attribute)
            return getattr(self._object, attribute)

    Lazy.__name__ = Lazy.__qualname__ = name
    return Lazy


ClassroomDO = _lazy("ClassroomDO")
PresenceDO = _lazy("PresenceDO")
RateLimiterDO = _lazy("RateLimiterDO")  # its class arrives with the shared login limits (#1207)
