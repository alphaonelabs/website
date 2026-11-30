"""Check the browser's mentor requests against the Python model-prompt builder."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from ai_mentor import ask_mentor


@pytest.mark.parametrize(
    "questions",
    [
        pytest.param(["Why does the pendulum slow down?"], id="first-turn"),
        pytest.param(["What is a period?", "Why does length matter?"], id="follow-up"),
        pytest.param(["Why?", "Why?"], id="repeated-question"),
        pytest.param([f"Question {n}" for n in range(7)], id="ten-previous-turns"),
    ],
)
def test_current_question_is_not_part_of_previous_history(questions):
    """Send prior turns once and preserve repeated questions and the history limit."""
    result = subprocess.run(
        [
            "node",
            str(PROJECT / "tests" / "chat_client_harness.cjs"),
            str(PROJECT / "static" / "app.js"),
            json.dumps(questions),
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    requests = json.loads(result.stdout)
    assert len(requests) == len(questions)
    request = requests[-1]
    expected_history = [
        turn
        for question in questions[:-1]
        for turn in (
            {"role": "user", "content": question},
            {"role": "assistant", "content": "A hint."},
        )
    ][-10:]
    assert request["history"] == expected_history
    assert request["message"] == questions[-1]

    env = SimpleNamespace(
        AI=SimpleNamespace(
            run=AsyncMock(return_value=SimpleNamespace(response="A hint."))
        )
    )
    reply = asyncio.run(
        ask_mentor(
            env,
            request["message"],
            request["history"],
            request["domain"],
            request["experiment"],
        )
    )
    assert reply == "A hint."
    messages = env.AI.run.await_args.args[1]["messages"]
    assert messages[0]["role"] == "system"
    assert messages[1:] == expected_history + [
        {"role": "user", "content": questions[-1]}
    ]
