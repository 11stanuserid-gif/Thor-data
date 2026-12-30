"""Provider manager: rotation, failover, cooldowns, alerts and health checks."""
import asyncio
import json
import random
import time
from typing import Any, Callable, Optional

from adapters import CAPTCHA_ADAPTERS, EMAIL_ADAPTERS, ProviderError
from adapters.proxy import test_proxy


def parse_provider_row(row: dict) -> dict:
    """Turn a DB provider row into the dict adapters expect."""
    cfg = row.get("config") or "{}"
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except Exception:
            cfg = {}
    return {
        "base_url": row.get("base_url") or "",
        "api_key": row.get("api_key") or "",
        "config": cfg,
    }


def get_adapter(row: dict):
    """Return the adapter instance for a provider row (or None)."""
    ptype = row.get("type")
    name = row.get("adapter")
    if ptype == "captcha":
        cls = CAPTCHA_ADAPTERS.get(name)
    elif ptype == "email":
        cls = EMAIL_ADAPTERS.get(name)
    else:
        cls = None
    return cls() if cls else None


class ProviderManager:
    """Rotation + failover + cooldowns for one bot."""

    def __init__(self, db, bot_id: int, alert_cb: Optional[Callable] = None):
        self.db = db
        self.bot_id = bot_id
        self.alert_cb = alert_cb
        self._alert_times: dict = {}
        self._rr: dict = {}

    # ------------------------------------------------------------------ settings
    async def settings(self) -> dict:
        return await self.db.get_settings(self.bot_id)

    async def _setting_int(self, key: str, default: int) -> int:
        try:
            return int(float(await self.db.get_setting(self.bot_id, key, str(default))))
        except Exception:
            return default

    # ------------------------------------------------------------------ alerts
    async def alert(self, text: str, throttle_key: Optional[str] = None):
        """Send an alert to the bot admin (rate limited per throttle_key)."""
        if not self.alert_cb:
            return
        if throttle_key:
            cooldown = await self._setting_int("alert_cooldown", 300)
            last = self._alert_times.get(throttle_key, 0)
            if time.time() - last < cooldown:
                return
            self._alert_times[throttle_key] = time.time()
        try:
            await self.alert_cb(text)
        except Exception:
            pass

    # ------------------------------------------------------------------ candidates
    async def candidates(self, ptype: str) -> list:
        rows = await self.db.list_providers(self.bot_id, ptype)
        now = time.time()
        out = []
        for r in rows:
            if not r.get("enabled"):
                continue
            if r.get("status") == "cooldown" and (r.get("cooldown_until") or 0) > now:
                continue
            if r.get("status") == "cooldown":  # cooldown expired -> back to active
                await self.db.update_provider(r["id"], status="active", cooldown_until=0)
                r["status"] = "active"
            out.append(r)
        return out

    async def ordered(self, ptype: str, rows: list) -> list:
        """Order candidate providers according to the rotation setting."""
        if not rows:
            return []
        mode = (await self.self_setting("rotation_mode")) or "priority"
        if mode == "priority":
            return sorted(rows, key=lambda r: (r.get("priority") or 100, r["id"]))
        if mode == "least_fail":
            return sorted(rows, key=lambda r: (r.get("fail_count") or 0, r.get("priority") or 100, r["id"]))
        if mode == "random":
            shuffled = list(rows)
            random.shuffle(shuffled)
            return shuffled
        if mode == "round_robin":
            idx = self._rr.get(ptype, 0) % len(rows)
            self._rr[ptype] = idx + 1
            return rows[idx:] + rows[:idx]
        return sorted(rows, key=lambda r: (r.get("priority") or 100, r["id"]))

    async def self_setting(self, key: str) -> str:
        return await self.db.get_setting(self.bot_id, key, "")

    # ------------------------------------------------------------------ results
    async def record_success(self, row: dict, latency: float = 0):
        await self.db.update_provider(
            row["id"],
            success_count=(row.get("success_count") or 0) + 1,
            fail_count=0,
            status="active",
            cooldown_until=0,
            last_error="",
            last_check=time.time(),
            total_latency=(row.get("total_latency") or 0) + max(0.0, latency),
        )

    async def record_fail(self, row: dict, error: str, notify: bool = True):
        cooldown = await self._setting_int("cooldown_seconds", 60)
        fails = (row.get("fail_count") or 0) + 1
        await self.db.update_provider(
            row["id"],
            fail_count=fails,
            status="cooldown",
            cooldown_until=time.time() + cooldown,
            last_error=str(error)[:500],
            last_check=time.time(),
        )
        await self.db.log(self.bot_id, "ERROR",
                          f"provider {row.get('name')} ({row.get('adapter')}) failed: {str(error)[:300]}")
        if notify and (await self.db.get_setting(self.bot_id, "alert_on_fail", "1")) == "1":
            await self.alert(
                f"⚠️ Provider failed\n"
                f"• {row.get('name')} [{row.get('type')}/{row.get('adapter')}]\n"
                f"• Error: {str(error)[:300]}\n"
                f"• Cooldown: {cooldown}s",
                throttle_key=f"fail:{row['id']}",
            )

    # ------------------------------------------------------------------ execution
    async def execute(self, ptype: str, fn: Callable, op: str = "op"):
        """Run fn(adapter, provider_dict, row) with rotation + failover.

        Returns (result, row). Raises ProviderError when every candidate fails.
        """
        rows = await self.ordered(ptype, await self.candidates(ptype))
        if not rows:
            raise ProviderError(f"no active {ptype} provider (add one or wait for cooldown)")
        max_tries = max(1, await self._setting_int("max_retries", 2))
        tried, errors = 0, []
        for row in rows:
            if tried >= max_tries:
                break
            adapter = get_adapter(row)
            if adapter is None:
                continue
            tried += 1
            t0 = time.time()
            try:
                result = await fn(adapter, parse_provider_row(row), row)
                await self.record_success(row, time.time() - t0)
                return result, row
            except Exception as e:
                err = str(e)[:300]
                errors.append(f"{row.get('name')}: {err}")
                await self.record_fail(row, err)
        raise ProviderError("all providers failed -> " + " | ".join(errors))

    # ------------------------------------------------------------------ quick tests

    async def _test_email_fallback(self, row, adapter, p, session) -> str:
        """Email test asal fallback flow se: configured adapter fail ho
        (domain khali / SSL) to built-in mailtm -> onesecmail known-domain
        fallback try karo, jo kaam kare usi se pass dikhao. Raw error
        user ko kabhi nahi."""
        try:
            return await adapter.test_domains(session, p)
        except Exception:
            pass
        # Configured provider custom hai to usi ki galti chhupao mat —
        # sirf built-in free services par fallback hai.
        if row.get("adapter") not in ("mailtm", "onesecmail"):
            raise ProviderError(
                "Email service abhi jawab nahi de raha — thodi der baad dobara try karo.")
        for name in ("mailtm", "onesecmail"):
            if name == row.get("adapter"):
                continue
            ad = EMAIL_ADAPTERS[name]()
            try:
                desc = await ad.test_domains(
                    session, {"base_url": ad.default_base, "api_key": "", "config": {}})
                return f"{desc} · fallback {name} se pass"
            except Exception:
                continue
        # 1secmail known-domain fallback hamesha email bana sakta hai.
        ad = EMAIL_ADAPTERS["onesecmail"]()
        desc = await ad.test_domains(
            session, {"base_url": ad.default_base, "api_key": "", "config": {}})
        return f"{desc} · fallback onesecmail se pass"

    async def quick_test(self, row: dict, session) -> tuple:
        """Balance for captcha, domains for email. Returns (ok, description)."""
        adapter = get_adapter(row)
        if adapter is None:
            return False, f"unknown adapter {row.get('adapter')}"
        p = parse_provider_row(row)
        try:
            if row.get("type") == "captcha" and hasattr(adapter, "health"):
                ok, desc = await self.test_health(row, session)
                return ok, desc
            elif row.get("type") == "captcha":
                bal = await adapter.balance(session, p)
                desc = f"balance: {bal}"
            elif row.get("type") == "email":
                desc = await self._test_email_fallback(row, adapter, p, session)
            else:
                return False, "unsupported type"
            await self.record_success(row)
            return True, desc
        except Exception as e:
            await self.record_fail(row, str(e), notify=False)
            msg = str(e)
            if row.get("type") == "email" and ("ssl" in msg.lower() or "connect" in msg.lower()):
                msg = "Email service se connect nahi ho paya — thodi der baad dobara try karo."
            return False, msg[:300]

    async def test_health(self, row: dict, session) -> tuple:
        """Solver health: pool_ready/pool_target dikhao (Arkose adapter)."""
        adapter = get_adapter(row)
        if adapter is None or not hasattr(adapter, "health"):
            return False, f"health not supported by {row.get('adapter')}"
        try:
            d = await adapter.health(session, parse_provider_row(row))
            ready = d.get("pool_ready", "?")
            target = d.get("pool_target", "?")
            status = d.get("status", "ok")
            await self.record_success(row)
            return True, f"solver {status} · pool_ready {ready}/{target} token ready"
        except Exception as e:
            await self.record_fail(row, str(e), notify=False)
            return False, str(e)[:300]

    async def test_recaptcha(self, row: dict, session, sitekey: str, pageurl: str) -> tuple:
        adapter = get_adapter(row)
        if adapter is None:
            return False, f"unknown adapter {row.get('adapter')}"
        t0 = time.time()
        try:
            token = await adapter.solve_recaptcha(session, parse_provider_row(row), sitekey, pageurl)
            await self.record_success(row, time.time() - t0)
            return True, f"solved in {time.time() - t0:.1f}s, token: {str(token)[:24]}…"
        except Exception as e:
            await self.record_fail(row, str(e), notify=False)
            return False, str(e)[:300]

    async def test_image(self, row: dict, session, image_b64: str) -> tuple:
        adapter = get_adapter(row)
        if adapter is None:
            return False, f"unknown adapter {row.get('adapter')}"
        t0 = time.time()
        try:
            text = await adapter.solve_image(session, parse_provider_row(row), image_b64)
            await self.record_success(row, time.time() - t0)
            return True, f"solved in {time.time() - t0:.1f}s: {str(text)[:32]}"
        except Exception as e:
            await self.record_fail(row, str(e), notify=False)
            return False, str(e)[:300]

    async def test_email_inbox(self, row: dict, session) -> tuple:
        adapter = get_adapter(row)
        if adapter is None:
            return False, f"unknown adapter {row.get('adapter')}"
        try:
            inbox = await adapter.create_inbox(session, parse_provider_row(row))
            await self.record_success(row)
            return True, inbox
        except Exception as e:
            await self.record_fail(row, str(e), notify=False)
            return False, str(e)[:300]

    # ------------------------------------------------------------------ proxies
    async def pick_proxy(self, session) -> Optional[str]:
        """Return a working proxy from the pool (random among enabled)."""
        rows = await self.db.list_proxies(self.bot_id, only_enabled=True)
        if not rows:
            return None
        # prefer proxies that worked before / have low fail count
        rows.sort(key=lambda r: (r.get("fail_count") or 0, -(r.get("last_ok") or 0)))
        top = rows[: max(1, min(5, len(rows)))]
        chosen = random.choice(top)
        return chosen["url"]

    async def test_all_proxies(self, session, test_url: str, concurrency: int = 5) -> dict:
        rows = await self.db.list_proxies(self.bot_id)
        sem = asyncio.Semaphore(concurrency)
        results = {"total": len(rows), "ok": 0, "fail": 0, "dead": []}

        async def one(r):
            async with sem:
                ok, latency, info = await test_proxy(session, r["url"], test_url)
                if ok:
                    results["ok"] += 1
                    await self.db.update_proxy(r["id"], fail_count=0, success_count=(r.get("success_count") or 0) + 1,
                                               last_ok=time.time(), last_error="", latency_ms=latency)
                else:
                    results["fail"] += 1
                    await self.db.update_proxy(r["id"], fail_count=(r.get("fail_count") or 0) + 1,
                                               last_error=info[:300], latency_ms=0)
                    if (r.get("fail_count") or 0) + 1 >= 3:
                        results["dead"].append(r["url"])
        await asyncio.gather(*(one(r) for r in rows))
        return results

    # ------------------------------------------------------------------ health loop
    async def health_check_all(self, session) -> list:
        """Quick-test every enabled provider, return list of (row, ok, desc)."""
        rows = await self.db.list_providers(self.bot_id)
        out = []
        for r in rows:
            if not r.get("enabled"):
                continue
            if r.get("type") in ("captcha", "email"):
                ok, desc = await self.quick_test(r, session)
                out.append((r, ok, desc))
        return out
