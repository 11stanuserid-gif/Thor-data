"""Bot runtime (aiogram dispatcher per bot) + hub that manages all bots."""
import asyncio
import logging
import time

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage

from manager import ProviderManager
from services import Services

log = logging.getLogger("runtime")


class BotRuntime:
    """One running Telegram bot = its own Bot + Dispatcher + provider manager."""

    def __init__(self, db, record: dict, hub):
        self.db = db
        self.hub = hub
        self.bot_id = record["id"]
        self.token = record["token"]
        self.admin_id = int(record["admin_id"])
        self.username = record.get("username") or ""
        self.bot = Bot(token=self.token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        self.manager = ProviderManager(db, self.bot_id, alert_cb=self.send_alert)
        self.services = Services(db, self.bot_id, self.manager)
        self.dp = None
        self.http = None
        self._tasks = []
        self.msg_cache = {}
        self.running = False

    @property
    def name(self) -> str:
        return f"@{self.username}" if self.username else f"bot#{self.bot_id}"

    async def send_alert(self, text: str):
        try:
            await self.bot.send_message(self.admin_id, text)
        except Exception as e:
            log.warning("alert send failed for bot %s: %s", self.bot_id, e)

    async def start(self):
        if self.running:
            return
        from bot_app.handlers import build_public_router, build_router
        self.http = aiohttp.ClientSession()
        self.dp = Dispatcher(storage=MemoryStorage())
        self.dp["rt"] = self
        self.dp.include_router(build_router(self))
        # Non-admin diagnostic (admin ID galat ho to bot chup na rahe)
        self.dp.include_router(build_public_router(self))
        self.running = True
        self._tasks.append(asyncio.create_task(self._poll_loop()))
        self._tasks.append(asyncio.create_task(self._health_loop()))

    async def _poll_loop(self):
        try:
            await self.dp.start_polling(self.bot, handle_signals=False, close_bot_session=False)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("polling crashed bot %s: %s", self.bot_id, e)
            self.running = False
            try:
                await self.bot.send_message(self.admin_id, f"⚠️ Bot polling crashed: {type(e).__name__}: {e}")
            except Exception:
                pass

    async def _health_loop(self):
        while True:
            try:
                interval = int(float(await self.db.get_setting(self.bot_id, "health_interval", "1800")))
            except Exception:
                interval = 1800
            # wake up at least once an hour to re-read the setting
            sleep_for = interval if interval >= 60 else 3600
            await asyncio.sleep(sleep_for)
            if interval < 60:
                continue
            try:
                results = await self.manager.health_check_all(self.http)
                ok = sum(1 for _, o, _ in results if o)
                bad = [r.get("name") for r, o, _ in results if not o]
                if bad:
                    await self.manager.alert(
                        f"🩺 Health check: {ok}/{len(results)} providers OK.\n"
                        f"Failed: {', '.join(str(b) for b in bad[:10])}",
                        throttle_key="health",
                    )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("health check error: %s", e)

    async def stop(self):
        self.running = False
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        if self.dp:
            try:
                await self.dp.stop_polling()
            except Exception:
                pass
        try:
            await self.bot.session.close()
        except Exception:
            pass
        if self.http:
            try:
                await self.http.close()
            except Exception:
                pass


class BotHub:
    """Owns every bot runtime; used by web setup page and by the bots themselves."""

    def __init__(self, db):
        self.db = db
        self.runtimes: dict[int, BotRuntime] = {}
        self._lock = asyncio.Lock()

    async def load_all(self):
        for rec in await self.db.list_bots():
            if rec.get("enabled"):
                await self.start(rec["id"])

    async def start(self, bot_id: int):
        async with self._lock:
            rt = self.runtimes.get(bot_id)
            if rt and rt.running:
                return rt
            rec = await self.db.get_bot(bot_id)
            if not rec:
                return None
            await self.db.set_bot_enabled(bot_id, True)
            rt = BotRuntime(self.db, rec, self)
            self.runtimes[bot_id] = rt
            try:
                await rt.start()
            except Exception as e:
                log.warning("bot %s failed to start: %s", bot_id, e)
                await self.db.log(bot_id, "ERROR", f"start failed: {e}")
            return rt

    async def stop(self, bot_id: int, mark_disabled: bool = True):
        async with self._lock:
            rt = self.runtimes.pop(bot_id, None)
            if rt:
                await rt.stop()
            if mark_disabled:
                await self.db.set_bot_enabled(bot_id, False)

    async def shutdown_all(self):
        """Process band hone par runtimes roko, lekin enabled flag
        mat chhuo — warna har redeploy/restart ke baad bots DB me
        disabled padhe rehte aur khud start hi nahi hote the."""
        for bid in list(self.runtimes.keys()):
            try:
                await self.stop(bid, mark_disabled=False)
            except Exception:
                pass

    async def remove(self, bot_id: int):
        await self.stop(bot_id)
        await self.db.delete_bot(bot_id)

    async def validate_token(self, token: str):
        """Return (username, error_text)."""
        token = (token or "").strip()
        if not token or ":" not in token:
            return None, "That doesn't look like a Telegram bot token (it should be like 123456:ABC-DEF...)."
        bot = Bot(token=token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
        try:
            me = await bot.get_me()
            return me.username, None
        except Exception as e:
            return None, f"Telegram rejected the token: {type(e).__name__}: {str(e)[:200]}"
        finally:
            try:
                await bot.session.close()
            except Exception:
                pass

    async def add_bot(self, token: str, admin_id: int):
        """Validate token, save to DB and start polling. Returns (record, error)."""
        username, err = await self.validate_token(token)
        if err:
            return None, err
        bot_id = await self.db.add_bot(token.strip(), int(admin_id), username or "")
        rec = await self.db.get_bot(bot_id)
        await self.start(bot_id)
        return rec, None

    def status_of(self, bot_id: int) -> bool:
        rt = self.runtimes.get(bot_id)
        return bool(rt and rt.running)

    def all_status(self) -> list:
        return [{"id": bid, "running": self.status_of(bid)} for bid in self.runtimes]
