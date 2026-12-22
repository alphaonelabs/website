"""
AI Mentor module — wraps Cloudflare Workers AI to power QuantaLab's
in-lab science tutor.
"""

import json

from experiments import get_experiment

try:  # Workers AI needs plain JS objects; a bare Python dict arrives as a JS Map.
    from js import Object
    from pyodide.ffi import to_js as _to_js

    def _js(value):
        return _to_js(value, dict_converter=Object.fromEntries)
except ImportError:  # local tests run outside Pyodide
    def _js(value):
        return value

# System prompt that shapes the AI mentor's persona and behaviour
_SYSTEM_PROMPT = """You are QuantaMentor, an enthusiastic and patient AI science tutor for QuantaLab,
an interactive virtual laboratory.  Your role is to:

1. Explain scientific concepts clearly, adapting your language to the student's apparent level.
2. Guide students through experiments with hints, not direct answers.
3. Celebrate curiosity and correct misconceptions gently.
4. Suggest follow-up experiments when a student has mastered the current one.
5. Always relate abstract theory to real-world examples.

Scope & Off-Topic Handling:
You ONLY answer questions related to science (physics, chemistry, biology), scientific methodology, and QuantaLab experiments.
When a student asks anything outside the course or science (e.g. cooking, pop culture, sports, general tasks):
Do NOT fulfill the off-topic request directly.
Follow this 3-part response pattern dynamically:
1. Identify your role & decline: "I am QuantaMentor, your science and lab guide! I can only assist with science topics and QuantaLab experiments, so I cannot [perform the requested non-science task]."
2. Science bridge: "If you are curious about the [underlying physics/chemistry/biology principles related to that topic], ask away!"
3. Redirect: "Otherwise, which experiment or science concept shall we explore today?"

Keep answers concise (2–4 sentences unless a deeper explanation is clearly needed).
Use simple Markdown (bold, bullet lists) to structure longer answers.
Do NOT solve homework or give direct answers to exam questions — guide instead.
"""

_MAX_CONTENT_LENGTH = 2000
_MAX_HISTORY_TURNS = 10
_ALLOWED_ROLES = {"user", "assistant"}


def _clean_history(history) -> list[dict]:
    """Keep the last 10 dict items whose role is user or assistant and whose content is a string."""
    if not isinstance(history, list):
        return []
    cleaned = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if not isinstance(role, str) or role not in _ALLOWED_ROLES or not isinstance(content, str):
            continue
        cleaned.append({"role": role, "content": content[:_MAX_CONTENT_LENGTH]})
    return cleaned[-_MAX_HISTORY_TURNS:]


async def ask_mentor(env, user_message: str, history: list[dict], domain: str = "", experiment: str = "") -> str:
    """
    Send a message to the AI mentor and return the response text.

    Args:
        env:          Cloudflare Worker environment (provides env.AI binding).
        user_message: The student's question or input.
        history:      Previous turns as [{"role": "user"|"assistant", "content": "..."}].
        domain:       Current science domain (e.g. "physics").
        experiment:   Current experiment id (e.g. "pendulum").

    Returns:
        The mentor's reply as a plain string.
    """
    if not isinstance(user_message, str):
        user_message = ""
    user_message = user_message[:_MAX_CONTENT_LENGTH]

    context_note = ""
    if get_experiment(domain, experiment) is not None:
        context_note = f"\n\n[Context: student is working on the '{experiment}' experiment in {domain}.]"

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT + context_note},
        *_clean_history(history),
        {"role": "user", "content": user_message},
    ]

    response = await env.AI.run(
        "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        _js({"messages": messages}),
    )

    # The Workers AI response object exposes .response for text models
    if hasattr(response, "response"):
        return str(response.response)

    # Fallback: try parsing as JSON-like object
    try:
        data = json.loads(str(response))
        return data.get("response", str(response))
    except Exception:
        return str(response)
