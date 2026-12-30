"""Captcha solver adapters.

Every adapter normalises to:
    await balance(session, p) -> float
    await solve_recaptcha(session, p, sitekey, pageurl) -> token str
    await solve_image(session, p, image_b64) -> text   (optional -> NotImplementedError)

`p` is a dict: {"base_url": str, "api_key": str, "config": dict}
"""
import asyncio
import time

from .http_tpl import ProviderError, http_call, lookup, render, read_json

POLL_INTERVAL = 5.0  # seconds between solve polls


class CaptchaAdapter:
    adapter = "base"
    label = "Base"
    kind = "captcha"
    default_base = ""
    needs_key = True

    async def balance(self, session, p) -> float:
        raise ProviderError("balance not supported by this adapter")

    async def solve_recaptcha(self, session, p, sitekey: str, pageurl: str) -> str:
        raise ProviderError("recaptcha not supported by this adapter")

    async def solve_image(self, session, p, image_b64: str) -> str:
        raise ProviderError("image captcha not supported by this adapter")


# ---------------------------------------------------------------- 2Captcha-style
class TwoCaptchaAdapter(CaptchaAdapter):
    adapter = "twocaptcha"
    label = "2Captcha / RuCaptcha (in.php + res.php)"
    default_base = "https://2captcha.com"

    async def balance(self, session, p) -> float:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        params = {"key": p["api_key"], "action": "getbalance", "json": 1}
        try:
            async with session.get(base + "/res.php", params=params, timeout=20) as r:
                d = await read_json(r, "2captcha balance")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"balance request failed: {e}")
        if str(d.get("status")) != "1":
            raise ProviderError(str(d.get("request") or d)[:200])
        try:
            return float(d.get("request"))
        except Exception:
            raise ProviderError(f"unexpected balance response: {d}")

    async def _in_php(self, session, base, payload) -> str:
        try:
            async with session.post(base + "/in.php", data=payload, timeout=30) as r:
                d = await read_json(r, "2captcha in.php")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"in.php request failed: {e}")
        if str(d.get("status")) != "1":
            raise ProviderError(str(d.get("request") or d)[:200])
        return str(d.get("request"))

    async def _poll(self, session, base, api_key, task_id, timeout=180) -> str:
        deadline = time.time() + timeout
        while time.time() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            params = {"key": api_key, "action": "get", "id": task_id, "json": 1}
            async with session.get(base + "/res.php", params=params, timeout=30) as r:
                d = await read_json(r, "2captcha res.php")
            status = str(d.get("status"))
            if status == "1":
                return str(d.get("request"))
            req = str(d.get("request", ""))
            if "CAPCHA_NOT_READY" in req.upper() or "NOT_READY" in req.upper():
                continue
            raise ProviderError(req[:200] or "solve failed")
        raise ProviderError("solve timeout")

    async def solve_recaptcha(self, session, p, sitekey, pageurl) -> str:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        payload = {
            "key": p["api_key"], "method": "userrecaptcha",
            "googlekey": sitekey, "pageurl": pageurl, "json": 1,
        }
        task_id = await self._in_php(session, base, payload)
        return await self._poll(session, base, p["api_key"], task_id)

    async def solve_image(self, session, p, image_b64) -> str:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        payload = {"key": p["api_key"], "method": "base64", "body": image_b64, "json": 1}
        task_id = await self._in_php(session, base, payload)
        return await self._poll(session, base, p["api_key"], task_id, timeout=120)


# ---------------------------------------------------------------- createTask / getTaskResult
class TaskApiAdapter(CaptchaAdapter):
    adapter = "taskapi"
    label = "Task API (createTask + getTaskResult)"
    default_base = ""
    recaptcha_task_type = "ReCaptchaV2TaskProxyLess"
    token_field = "gRecaptchaResponse"
    supports_image = False

    async def balance(self, session, p) -> float:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        try:
            async with session.post(base + "/getBalance", json={"clientKey": p["api_key"]}, timeout=20) as r:
                d = await read_json(r, "getBalance")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"getBalance request failed: {e}")
        if d.get("errorId"):
            raise ProviderError(f"{d.get('errorCode', 'error')}: {d.get('errorDescription', '')}"[:200])
        if "balance" not in d:
            raise ProviderError(f"unexpected response: {str(d)[:200]}")
        return float(d["balance"])

    async def solve_recaptcha(self, session, p, sitekey, pageurl) -> str:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        payload = {
            "clientKey": p["api_key"],
            "task": {"type": self.recaptcha_task_type, "websiteURL": pageurl, "websiteKey": sitekey},
        }
        try:
            async with session.post(base + "/createTask", json=payload, timeout=30) as r:
                d = await read_json(r, "createTask")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"createTask request failed: {e}")
        if d.get("errorId"):
            raise ProviderError(f"{d.get('errorCode', 'error')}: {d.get('errorDescription', '')}"[:200])
        task_id = d.get("taskId")
        if not task_id:
            raise ProviderError(f"no taskId in response: {str(d)[:200]}")
        deadline = time.time() + 180
        while time.time() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            try:
                async with session.post(base + "/getTaskResult",
                                        json={"clientKey": p["api_key"], "taskId": task_id},
                                        timeout=30) as r:
                    d = await read_json(r, "getTaskResult")
            except ProviderError:
                raise
            except Exception as e:
                raise ProviderError(f"getTaskResult failed: {e}")
            if d.get("errorId"):
                raise ProviderError(f"{d.get('errorCode', 'error')}: {d.get('errorDescription', '')}"[:200])
            if str(d.get("status", "")).lower() == "ready":
                sol = d.get("solution") or {}
                tok = sol.get(self.token_field) or sol.get("gRecaptchaResponse") or sol.get("token")
                if not tok:
                    raise ProviderError(f"solution without token: {str(d)[:200]}")
                return str(tok)
        raise ProviderError("solve timeout")


class CapsolverAdapter(TaskApiAdapter):
    adapter = "capsolver"
    label = "CapSolver (createTask / getTaskResult)"
    default_base = "https://api.capsolver.com"
    recaptcha_task_type = "ReCaptchaV2TaskProxyLess"


class AntiCaptchaAdapter(TaskApiAdapter):
    adapter = "anticaptcha"
    label = "AntiCaptcha (createTask / getTaskResult)"
    default_base = "https://api.anti-captcha.com"
    recaptcha_task_type = "RecaptchaV2TaskProxyless"


class CapMonsterAdapter(TaskApiAdapter):
    adapter = "capmonster"
    label = "CapMonster Cloud (createTask / getTaskResult)"
    default_base = "https://api.capmonster.cloud"
    recaptcha_task_type = "RecaptchaV2TaskProxyless"


# ---------------------------------------------------------------- generic configurable
DEFAULT_CUSTOM_CAPTCHA_CONFIG = {
    "balance": {
        "method": "GET", "path": "/balance",
        "params": {"key": "{{api_key}}"},
        "value_path": "balance",
    },
    "solve": {
        "method": "POST", "path": "/solve",
        "json": {"key": "{{api_key}}", "sitekey": "{{sitekey}}", "pageurl": "{{pageurl}}"},
        "id_path": "id",
    },
    "poll": {
        "method": "GET", "path": "/result",
        "params": {"key": "{{api_key}}", "id": "{{task_id}}"},
        "token_path": "token",
        "status_path": "status",
        "done_value": "done",
        "error_path": "error",
    },
}

CUSTOM_CAPTCHA_HELP = """Custom captcha JSON — paste a JSON like:

{
  "balance": {"method":"GET","path":"/balance","params":{"key":"{{api_key}}"},"value_path":"balance"},
  "solve": {"method":"POST","path":"/solve","json":{"key":"{{api_key}}","sitekey":"{{sitekey}}","pageurl":"{{pageurl}}"},"id_path":"id"},
  "poll":  {"method":"GET","path":"/result","params":{"key":"{{api_key}}","id":"{{task_id}}"},"token_path":"token","status_path":"status","done_value":"done"}
}

Placeholders: {{api_key}} {{sitekey}} {{pageurl}} {{task_id}}
Send /skip to create with the default template."""


class CustomCaptchaAdapter(CaptchaAdapter):
    adapter = "custom"
    label = "Custom HTTP (your own JSON config)"
    default_base = ""

    def _cfg(self, p):
        cfg = p.get("config") or {}
        if not cfg:
            cfg = DEFAULT_CUSTOM_CAPTCHA_CONFIG
        return cfg

    async def balance(self, session, p):
        cfg = self._cfg(p).get("balance")
        if not cfg:
            raise ProviderError("custom config has no 'balance' block")
        d = await http_call(session, p.get("base_url", ""), cfg,
                            {"api_key": p.get("api_key", "")})
        val = lookup(d, cfg.get("value_path", "balance"))
        if val is None:
            raise ProviderError(f"balance value not found: {str(d)[:200]}")
        try:
            return float(val)
        except Exception:
            raise ProviderError(f"bad balance value: {val}")

    async def solve_recaptcha(self, session, p, sitekey, pageurl):
        cfg = self._cfg(p)
        solve = cfg.get("solve")
        if not solve:
            raise ProviderError("custom config has no 'solve' block")
        ctx = {"api_key": p.get("api_key", ""), "sitekey": sitekey, "pageurl": pageurl}
        d = await http_call(session, p.get("base_url", ""), solve, ctx)
        task_id = lookup(d, solve.get("id_path", "id"))
        token_direct = lookup(d, solve.get("token_path", "token")) if solve.get("token_path") else None
        if token_direct:
            return str(token_direct)
        if not task_id:
            raise ProviderError(f"no task id in response: {str(d)[:200]}")
        poll = cfg.get("poll")
        if not poll:
            raise ProviderError("custom config has no 'poll' block")
        deadline = time.time() + 180
        while time.time() < deadline:
            await asyncio.sleep(POLL_INTERVAL)
            ctx2 = dict(ctx, task_id=task_id)
            d2 = await http_call(session, p.get("base_url", ""), poll, ctx2)
            err = lookup(d2, poll.get("error_path", "error")) if poll.get("error_path") else None
            if err:
                raise ProviderError(str(err)[:200])
            status = lookup(d2, poll.get("status_path", "status")) if poll.get("status_path") else None
            if status is not None and str(status).lower() == str(poll.get("done_value", "done")).lower():
                tok = lookup(d2, poll.get("token_path", "token"))
                if tok:
                    return str(tok)
                raise ProviderError(f"done but no token: {str(d2)[:200]}")
            if status is None:
                tok = lookup(d2, poll.get("token_path", "token"))
                if tok:
                    return str(tok)
        raise ProviderError("solve timeout")


# ---------------------------------------------------------------- Arkose solver (apna)
class ArkoseSolverAdapter(CaptchaAdapter):
    """Apna Arkose solver: POST /solve (X-API-Key), GET /health pool_ready.

    Default base customer Railway route hai; user panel se base URL aur
    API key khud daalta hai — key code me kabhi hardcode nahi hoti.
    Config (optional): {"captcha_type": "turnstile"} — default turnstile.
    """
    adapter = "arkose"
    label = "🧩 Arkose Solver (apna solver)"
    default_base = "https://front-door-production-8a1345e8.up.railway.app"

    def _base(self, p):
        return (p.get("base_url") or self.default_base).rstrip("/")

    def _headers(self, p):
        return {"X-API-Key": p.get("api_key") or "",
                "Content-Type": "application/json"}

    async def health(self, session, p) -> dict:
        """GET /health -> dict (pool_ready, pool_target, status...)."""
        try:
            async with session.get(self._base(p) + "/health", timeout=20) as r:
                d = await read_json(r, "arkose health")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"health request failed: {e}")
        if not isinstance(d, dict):
            raise ProviderError(f"unexpected health response: {str(d)[:200]}")
        return d

    async def balance(self, session, p) -> float:
        # Is solver me balance nahi, ready token pool hai — wahi number.
        d = await self.health(session, p)
        try:
            return float(d.get("pool_ready", 0))
        except Exception:
            return 0.0

    async def solve_captcha(self, session, p, captcha_type, pageurl, sitekey) -> str:
        if not (p.get("api_key") or ""):
            raise ProviderError("API key nahi dali — panel me Captcha > provider > API key se daalo")
        payload = {"type": captcha_type or "turnstile", "pageurl": pageurl,
                   "sitekey": sitekey, "sync": True}
        last_err = "solve failed"
        for attempt in range(3):  # 502 par 5s ruk ke retry, max 3
            try:
                async with session.post(self._base(p) + "/solve", json=payload,
                                        headers=self._headers(p), timeout=65) as r:
                    status = r.status
                    d = await read_json(r, "arkose solve")
            except ProviderError:
                raise
            except Exception as e:
                last_err = f"solve request failed: {e}"
                if attempt < 2:
                    await asyncio.sleep(5)
                    continue
                raise ProviderError(last_err)
            if isinstance(d, dict) and d.get("token"):
                return str(d["token"])
            last_err = str((d or {}).get("error") or (d or {}).get("detail")
                           or d)[:200]
            if status in (401, 403):
                raise ProviderError(f"API key galat hai ({status}): {last_err}")
            if status == 502 and attempt < 2:
                await asyncio.sleep(5)
                continue
            raise ProviderError(last_err)
        raise ProviderError(last_err)

    async def solve_recaptcha(self, session, p, sitekey, pageurl) -> str:
        cfg = p.get("config") or {}
        ctype = cfg.get("captcha_type") or "turnstile"
        return await self.solve_captcha(session, p, ctype, pageurl, sitekey)


CAPTCHA_ADAPTERS = {
    a.adapter: a for a in (ArkoseSolverAdapter, TwoCaptchaAdapter, CapsolverAdapter,
                           AntiCaptchaAdapter, CapMonsterAdapter, CustomCaptchaAdapter)
}

# order matters for auto detection (cheapest / least ambiguous first)
AUTODETECT_CAPTCHA_ORDER = ["capsolver", "anticaptcha", "capmonster", "twocaptcha"]


async def autodetect_captcha(session, base_url: str, api_key: str):
    """Try every known adapter's balance endpoint; return (adapter_name, balance)."""
    errors = []
    for name in AUTODETECT_CAPTCHA_ORDER:
        ad = CAPTCHA_ADAPTERS[name]()
        p = {"base_url": base_url, "api_key": api_key, "config": {}}
        try:
            bal = await ad.balance(session, p)
            return name, bal
        except Exception as e:
            errors.append(f"{name}: {str(e)[:120]}")
    raise ProviderError("auto-detect failed -> " + " | ".join(errors))
