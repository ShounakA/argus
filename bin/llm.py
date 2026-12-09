"""OpenRouter client: chat completions (tool calling) and the Decisions API. No agent logic here."""
import json
import os
import time
import urllib.error
import urllib.request

DEFAULT_MODELS = {"main": "anthropic/claude-sonnet-5.5",   # System 2: real work
                  "fast": "typesafe/jev-router",             # System 1 chat: simple turns, summaries, search
                  "decide": "cloudflare/clef-flash"}         # System 1 decisions API: triage


class LLMError(Exception):
    pass


def models(cfg):
    m = dict(DEFAULT_MODELS)
    m.update(cfg.get("models", {}))
    return m


def _key():
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        raise LLMError("OPENROUTER_API_KEY is not set (put it in config/argus.env)")
    return key


def chat(cfg, model, messages, tools=None, plugins=None, json_mode=False, max_tokens=None, timeout=120,
         last_usage=None, session_id=None):
    """One chat completion. Returns the assistant message dict (and stashes usage in last_usage)."""
    key = _key()
    body = {"model": model, "messages": messages, "max_tokens": max_tokens or cfg.get("max_tokens", 8192),
            "usage": {"include": True}}
    if session_id:  # sticky routing: repeat requests go to the same provider so its prompt cache stays warm
        body["session_id"] = session_id[:256]
    if cfg.get("cache", True) and model.startswith("anthropic/"):
        # Automatic prompt caching (tools + system + history up to the last block; the breakpoint advances
        # as the conversation grows). Default TTL 5 min; "1h" costs more to write but survives idle gaps.
        body["cache_control"] = {"type": "ephemeral"}
        if cfg.get("cache_ttl") == "1h":
            body["cache_control"]["ttl"] = "1h"
    if tools:
        body["tools"], body["tool_choice"] = tools, "auto"
    if plugins:
        body["plugins"] = plugins
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    url = cfg.get("base_url", "https://openrouter.ai/api/v1").rstrip("/") + "/chat/completions"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-Title": "Argus"})
    last = None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
            if data.get("choices"):
                if last_usage is not None:
                    last_usage.update(data.get("usage") or {})
                return data["choices"][0]["message"]
            last = LLMError(f"no choices in response: {str(data.get('error') or data)[:300]}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            last = LLMError(f"HTTP {exc.code}: {detail}")
            if exc.code not in (408, 429, 500, 502, 503, 504):
                raise last
        except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
            last = LLMError(f"request failed: {exc}")
        time.sleep(2 ** attempt)
    raise last


def decide(cfg, model, state, questions, timeout=15, last_usage=None):
    """OpenRouter Decisions API (System One models like Clef): typed answers instead of free text.
    Returns the answers dict. Callers must treat a refusal/missing answer as 'not answered' and fail closed."""
    key = _key()
    url = cfg.get("decisions_url", "https://openrouter.ai/api/alpha/decisions")
    req = urllib.request.Request(url, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-Title": "Argus"},
        data=json.dumps({"model": model, "state": state, "questions": questions}).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
        if last_usage is not None and isinstance(data, dict):
            last_usage.update(data.get("usage") or {})
        return data.get("answers") or {}
    except urllib.error.HTTPError as exc:
        raise LLMError(f"decisions HTTP {exc.code}: {exc.read().decode(errors='replace')[:200]}")
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise LLMError(f"decisions request failed: {exc}")
