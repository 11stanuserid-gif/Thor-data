"""Proxy parsing + connectivity testing."""
import re
import time
from typing import Optional

from .http_tpl import ProviderError

SCHEME_RE = re.compile(r"^(https?|socks4|socks5)://", re.I)


def parse_proxy_line(line: str, default_scheme: str = "http") -> Optional[str]:
    """Normalise one proxy line into scheme://user:pass@host:port form.

    Accepts:
        host:port
        host:port:user:pass
        user:pass@host:port
        scheme://user:pass@host:port
        scheme://host:port
    """
    line = (line or "").strip()
    if not line or line.startswith("#"):
        return None
    if "://" in line:
        scheme, _, rest = line.partition("://")
        scheme = scheme.lower()
        if scheme not in ("http", "https", "socks4", "socks5"):
            return None
        if "@" in rest:
            creds, _, hostport = rest.rpartition("@")
            if ":" not in hostport:
                return None
            return f"{scheme}://{creds}@{hostport}"
        parts = rest.split(":")
        if len(parts) == 4:  # host:port:user:pass after scheme
            host, port, user, pwd = parts
            return f"{scheme}://{user}:{pwd}@{host}:{port}"
        if len(parts) == 2:
            return f"{scheme}://{rest}"
        return None
    if "@" in line:
        creds, _, hostport = line.rpartition("@")
        if ":" not in hostport:
            return None
        return f"{default_scheme}://{creds}@{hostport}"
    parts = line.split(":")
    if len(parts) == 2:
        host, port = parts
        if port.isdigit():
            return f"{default_scheme}://{host}:{port}"
        return None
    if len(parts) == 4:
        host, port, user, pwd = parts
        if port.isdigit():
            return f"{default_scheme}://{user}:{pwd}@{host}:{port}"
        return None
    return None


def parse_proxy_blob(text: str, default_scheme: str = "http") -> list:
    out, seen = [], set()
    for raw in (text or "").replace(",", "\n").splitlines():
        # also split whitespace-separated lines
        for token in raw.split():
            url = parse_proxy_line(token, default_scheme)
            if url and url not in seen:
                seen.add(url)
                out.append(url)
    return out


def mask_proxy(url: str) -> str:
    if "@" in url:
        scheme, _, rest = url.partition("://")
        _, _, hostport = rest.rpartition("@")
        return f"{scheme}://***@{hostport}" if scheme else f"***@{hostport}"
    return url


async def test_proxy(session, proxy_url: str, test_url: str = "https://api.ipify.org?format=json",
                     timeout: float = 15) -> tuple:
    """Return (ok: bool, latency_ms: int, info: str)."""
    t0 = time.time()
    try:
        async with session.get(test_url, proxy=proxy_url, timeout=timeout) as r:
            text = await r.text()
            if r.status != 200:
                return False, 0, f"HTTP {r.status}: {text[:120]}"
            latency = int((time.time() - t0) * 1000)
            return True, latency, text.strip()[:200]
    except Exception as e:
        return False, 0, f"{type(e).__name__}: {str(e)[:160]}"


async def check_ip_without(session, test_url: str = "https://api.ipify.org?format=json") -> str:
    try:
        async with session.get(test_url, timeout=15) as r:
            return (await r.text()).strip()[:200]
    except Exception as e:
        return f"error: {e}"
