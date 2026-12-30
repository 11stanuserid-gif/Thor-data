"""Tiny helpers for configurable (generic) HTTP JSON APIs.

Used by the 'custom' adapter so any provider whose endpoints differ can be
plugged in without writing code: paths / payloads / response fields are
described in JSON with {{placeholders}}.
"""
import json
import re
from typing import Any

TPL_RE = re.compile(r"\{\{\s*([\w\.]+)\s*\}\}")


class ProviderError(Exception):
    """Raised by adapters when a provider call fails (message is human readable)."""


def lookup(data: Any, path: str, default=None):
    """Resolve a dot path like 'data.items.0.token' inside nested JSON."""
    if path is None or path == "":
        return data
    cur = data
    for part in str(path).split("."):
        if part == "":
            continue
        if isinstance(cur, dict):
            if part in cur:
                cur = cur[part]
            else:
                return default
        elif isinstance(cur, (list, tuple)):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return default
        else:
            return default
    return cur


def render(obj: Any, ctx: dict) -> Any:
    """Replace {{name}} placeholders inside strings of a nested structure."""
    if isinstance(obj, str):
        def repl(m):
            val = lookup(ctx, m.group(1), "")
            if val is None:
                return ""
            if isinstance(val, (dict, list)):
                return json.dumps(val)
            return str(val)
        return TPL_RE.sub(repl, obj)
    if isinstance(obj, dict):
        return {k: render(v, ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [render(v, ctx) for v in obj]
    return obj


async def read_json(resp, context: str = "request") -> Any:
    text = await resp.text()
    try:
        data = json.loads(text)
    except Exception:
        raise ProviderError(f"{context}: HTTP {resp.status} non-JSON response: {text[:200]}")
    if resp.status >= 400:
        raise ProviderError(f"{context}: HTTP {resp.status}: {text[:200]}")
    return data


async def http_call(session, base_url: str, spec: dict, ctx: dict, timeout: float = 30):
    """Execute one configurable HTTP call described by `spec` and return parsed JSON."""
    method = str(spec.get("method", "GET")).upper()
    path = render(spec.get("path", ""), ctx)
    url = (base_url or "").rstrip("/") + (path if path.startswith("/") or path.startswith("?") else "/" + path)
    params = render(spec.get("params"), ctx) if spec.get("params") else None
    body = render(spec.get("json"), ctx) if spec.get("json") else None
    data = render(spec.get("data"), ctx) if spec.get("data") else None
    headers = render(spec.get("headers"), ctx) if spec.get("headers") else None
    try:
        async with session.request(method, url, params=params, json=body, data=data,
                                   headers=headers, timeout=timeout) as r:
            return await read_json(r, spec.get("name", path or url))
    except ProviderError:
        raise
    except Exception as e:  # network errors, timeouts...
        raise ProviderError(f"{method} {url}: {type(e).__name__}: {e}")
