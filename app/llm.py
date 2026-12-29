"""Optional local language model through Ollama. Off unless CELLTRACE_LLM=ollama.

The model only selects tools and phrases text. It never computes scores, and
everything it returns is validated by the caller.
"""
import json
import os

import httpx

URL = os.environ.get("CELLTRACE_LLM_URL", "http://127.0.0.1:11434")
MODEL = os.environ.get("CELLTRACE_LLM_MODEL", "llama3.1:8b")


def enabled():
    return os.environ.get("CELLTRACE_LLM") == "ollama"


def ask(system, user, schema):
    """Return parsed JSON, or None if the model is off or fails."""
    if not enabled():
        return None
    try:
        r = httpx.post(f"{URL}/api/chat", timeout=120, json={
            "model": MODEL, "stream": False, "format": schema, "options": {"temperature": 0},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        r.raise_for_status()
        out = json.loads(r.json()["message"]["content"])
        return out if isinstance(out, dict) else None
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None
