"""
Tests for the EarthMind AI analysis service.
"""

import asyncio
import logging
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from services.ai_service import analyze_trends_with_ai


class _FailingAI:
    async def run(self, *_args, **_kwargs):
        raise RuntimeError("internal backend credential error: secret-key-123")


def test_ai_failure_does_not_leak_exception_and_logs_server_side(caplog):
    env = SimpleNamespace(AI=_FailingAI())
    with caplog.at_level(logging.ERROR, logger="services.ai_service"):
        result = asyncio.run(analyze_trends_with_ai(env, "pm2_5", {}))

    assert result == "AI analysis unavailable"
    assert "secret-key-123" not in result
    assert any("secret-key-123" in record.getMessage() for record in caplog.records)
