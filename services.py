"""High-level service facade used by bot handlers and by any future bot logic.

Everything goes through the ProviderManager so rotation / failover / cooldown
/ alerts work automatically:

    svc = Services(db, bot_id, manager)
    token = await svc.solve_recaptcha(pageurl, sitekey)
    inbox = await svc.create_email()
    code  = await svc.wait_code(inbox, timeout=120)
    proxy = await svc.pick_proxy()
"""
import asyncio
import json
import time
from typing import Optional

import aiohttp

from adapters import EMAIL_ADAPTERS, ProviderError, extract_code
from manager import ProviderManager, parse_provider_row, get_adapter


class Services:
    def __init__(self, db, bot_id: int, manager: ProviderManager):
        self.db = db
        self.bot_id = bot_id
        self.manager = manager

    async def _timeout(self) -> float:
        try:
            return float(await self.db.get_setting(self.bot_id, "http_timeout", "30"))
        except Exception:
            return 30.0

    # ------------------------------------------------------------------ captcha
    async def solve_recaptcha(self, pageurl: Optional[str] = None,
                              sitekey: Optional[str] = None) -> str:
        if not pageurl:
            pageurl = await self.db.get_setting(self.bot_id, "test_pageurl", "")
        if not sitekey:
            sitekey = await self.db.get_setting(self.bot_id, "test_sitekey", "")
        timeout = await self._timeout()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async def call(adapter, p, row):
                return await adapter.solve_recaptcha(session, p, sitekey, pageurl)
            token, _row = await self.manager.execute("captcha", call, op="solve_recaptcha")
            return token

    async def solve_captcha(self, captcha_type: str = "turnstile",
                            pageurl: Optional[str] = None,
                            sitekey: Optional[str] = None) -> str:
        """Generic solve (Arkose solver: type/pageurl/sitekey/sync).

        Jo adapter solve_captcha rakhta hai wahi use hoga, baaki ke liye
        purana solve_recaptcha flow.
        """
        if not pageurl:
            pageurl = await self.db.get_setting(self.bot_id, "test_pageurl", "")
        if not sitekey:
            sitekey = await self.db.get_setting(self.bot_id, "test_sitekey", "")
        # Solve 65s tak ja sakta hai, timeout usse kam na rakho.
        timeout = max(await self._timeout(), 70.0)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async def call(adapter, p, row):
                if hasattr(adapter, "solve_captcha"):
                    return await adapter.solve_captcha(session, p, captcha_type,
                                                       pageurl, sitekey)
                return await adapter.solve_recaptcha(session, p, sitekey, pageurl)
            token, _row = await self.manager.execute("captcha", call, op="solve_captcha")
            return token

    # ------------------------------------------------------------------ email
    async def create_email(self) -> dict:
        """Random email khud banao — user ko provider/domain nahi chunna.

        Pehle configured providers (rotation/failover), phir built-in free
        adapters (mail.tm -> mail.gw -> 1secmail) auto-failover. Jo adapter
        kaam kare, usi ka provider row inbox ke saath jud jata hai taaki
        OTP/message polling usi inbox se continue ho.
        """
        timeout = max(await self._timeout(), 45.0)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            inbox = row = None
            try:
                async def call(adapter, p, r):
                    box = await adapter.create_inbox(session, p)
                    box["provider_id"] = r["id"]
                    return box
                inbox, row = await self.manager.execute("email", call, op="create_inbox")
            except Exception:
                inbox = None
            if inbox is None:
                errors = []
                for name in ("mailtm", "onesecmail"):
                    adapter = EMAIL_ADAPTERS[name]()
                    p = {"base_url": adapter.default_base, "api_key": "", "config": {}}
                    try:
                        inbox = await adapter.create_inbox(session, p)
                    except Exception as e:
                        errors.append(str(e))
                        continue
                    row = await self._ensure_email_provider(name, adapter)
                    inbox["provider_id"] = row["id"]
                    break
                if inbox is None:
                    raise ProviderError(
                        "Random email abhi nahi ban paya — email services "
                        "down lag rahi hain, thodi der baad dobara try karo.")
            db_id = await self.db.add_inbox(
                self.bot_id, row["id"], inbox["address"],
                inbox.get("password", ""), inbox.get("token", ""), inbox.get("meta", {}),
            )
            inbox["id"] = db_id
            return inbox

    async def _ensure_email_provider(self, name: str, adapter) -> dict:
        for r in await self.db.list_providers(self.bot_id, "email"):
            if r.get("adapter") == name:
                return r
        pid = await self.db.add_provider(
            self.bot_id, "email", name,
            "Auto email" if name == "mailtm" else "Auto email (1secmail)",
            adapter.default_base, "", {})
        return await self.db.get_provider(pid)

    async def list_messages(self, inbox_row: dict) -> list:
        provider = await self.db.get_provider(inbox_row["provider_id"])
        if not provider:
            raise ProviderError("email provider for this inbox no longer exists")
        adapter = get_adapter(provider)
        timeout = await self._timeout()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            return await adapter.list_messages(session, parse_provider_row(provider), inbox_row)

    async def read_message(self, inbox_row: dict, msg_id) -> dict:
        provider = await self.db.get_provider(inbox_row["provider_id"])
        if not provider:
            raise ProviderError("email provider for this inbox no longer exists")
        adapter = get_adapter(provider)
        timeout = await self._timeout()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            return await adapter.read_message(session, parse_provider_row(provider), inbox_row, msg_id)

    async def wait_code(self, inbox_row: dict, timeout: int = 120, poll: int = 5) -> Optional[str]:
        """Poll the inbox until an OTP code appears, return the code or None."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                msgs = await self.list_messages(inbox_row)
                for m in msgs[:5]:
                    detail = await self.read_message(inbox_row, m["id"])
                    if detail.get("code"):
                        return detail["code"]
            except Exception:
                pass
            await asyncio.sleep(poll)
        return None

    # ------------------------------------------------------------------ proxy
    async def pick_proxy(self) -> Optional[str]:
        timeout = await self._timeout()
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            return await self.manager.pick_proxy(session)
