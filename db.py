"""Async SQLite storage for the Provider Manager Bot."""
import json
import time
from typing import Any, Optional

import aiosqlite

from config import DB_PATH, DEFAULT_SETTINGS

SCHEMA = """
CREATE TABLE IF NOT EXISTS bots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT UNIQUE NOT NULL,
    admin_id INTEGER NOT NULL,
    username TEXT DEFAULT '',
    enabled INTEGER DEFAULT 1,
    created_at REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER NOT NULL,
    type TEXT NOT NULL,              -- captcha | email
    adapter TEXT NOT NULL,
    name TEXT NOT NULL,
    base_url TEXT DEFAULT '',
    api_key TEXT DEFAULT '',
    config TEXT DEFAULT '{}',
    enabled INTEGER DEFAULT 1,
    priority INTEGER DEFAULT 100,
    status TEXT DEFAULT 'active',    -- active | cooldown
    cooldown_until REAL DEFAULT 0,
    success_count INTEGER DEFAULT 0,
    fail_count INTEGER DEFAULT 0,
    total_latency REAL DEFAULT 0,
    last_check REAL DEFAULT 0,
    last_error TEXT DEFAULT '',
    created_at REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS proxies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    enabled INTEGER DEFAULT 1,
    fail_count INTEGER DEFAULT 0,
    success_count INTEGER DEFAULT 0,
    last_ok REAL DEFAULT 0,
    last_error TEXT DEFAULT '',
    latency_ms INTEGER DEFAULT 0,
    created_at REAL DEFAULT 0,
    UNIQUE(bot_id, url)
);

CREATE TABLE IF NOT EXISTS settings (
    bot_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (bot_id, key)
);

CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER,
    ts REAL,
    level TEXT,
    message TEXT
);

CREATE TABLE IF NOT EXISTS inboxes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER,
    provider_id INTEGER,
    address TEXT,
    password TEXT DEFAULT '',
    token TEXT DEFAULT '',
    meta TEXT DEFAULT '{}',
    created_at REAL DEFAULT 0
);
"""


class Database:
    def __init__(self, path: str = DB_PATH):
        self.path = path
        self.conn: Optional[aiosqlite.Connection] = None

    async def init(self):
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.executescript(SCHEMA)
        await self.conn.commit()

    async def close(self):
        if self.conn:
            await self.conn.close()
            self.conn = None

    async def _fetchall(self, sql, params=()):
        async with self.conn.execute(sql, params) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def _fetchone(self, sql, params=()):
        async with self.conn.execute(sql, params) as cur:
            r = await cur.fetchone()
            return dict(r) if r else None

    async def _exec(self, sql, params=()) -> int:
        cur = await self.conn.execute(sql, params)
        await self.conn.commit()
        return cur.lastrowid

    # ---------------- bots ----------------
    async def add_bot(self, token: str, admin_id: int, username: str = "") -> int:
        existing = await self._fetchone("SELECT * FROM bots WHERE token=?", (token,))
        if existing:
            await self._exec(
                "UPDATE bots SET admin_id=?, username=?, enabled=1 WHERE id=?",
                (admin_id, username, existing["id"]),
            )
            return existing["id"]
        return await self._exec(
            "INSERT INTO bots(token, admin_id, username, enabled, created_at) VALUES(?,?,?,1,?)",
            (token, admin_id, username, time.time()),
        )

    async def list_bots(self):
        return await self._fetchall("SELECT * FROM bots ORDER BY id")

    async def get_bot(self, bot_id: int):
        return await self._fetchone("SELECT * FROM bots WHERE id=?", (bot_id,))

    async def set_bot_enabled(self, bot_id: int, enabled: bool):
        await self._exec("UPDATE bots SET enabled=? WHERE id=?", (1 if enabled else 0, bot_id))

    async def set_bot_admin(self, bot_id: int, admin_id: int):
        await self._exec("UPDATE bots SET admin_id=? WHERE id=?", (admin_id, bot_id))

    async def delete_bot(self, bot_id: int):
        await self._exec("DELETE FROM bots WHERE id=?", (bot_id,))
        await self._exec("DELETE FROM providers WHERE bot_id=?", (bot_id,))
        await self._exec("DELETE FROM proxies WHERE bot_id=?", (bot_id,))
        await self._exec("DELETE FROM settings WHERE bot_id=?", (bot_id,))
        await self._exec("DELETE FROM inboxes WHERE bot_id=?", (bot_id,))

    # ---------------- providers ----------------
    async def add_provider(self, bot_id: int, ptype: str, adapter: str, name: str,
                           base_url: str = "", api_key: str = "", config: Optional[dict] = None) -> int:
        return await self._exec(
            """INSERT INTO providers(bot_id, type, adapter, name, base_url, api_key, config, created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (bot_id, ptype, adapter, name, base_url, api_key,
             json.dumps(config or {}), time.time()),
        )

    async def list_providers(self, bot_id: int, ptype: Optional[str] = None):
        if ptype:
            return await self._fetchall(
                "SELECT * FROM providers WHERE bot_id=? AND type=? ORDER BY priority, id",
                (bot_id, ptype),
            )
        return await self._fetchall(
            "SELECT * FROM providers WHERE bot_id=? ORDER BY type, priority, id", (bot_id,)
        )

    async def get_provider(self, provider_id: int):
        return await self._fetchone("SELECT * FROM providers WHERE id=?", (provider_id,))

    async def update_provider(self, provider_id: int, **fields):
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        await self._exec(f"UPDATE providers SET {cols} WHERE id=?",
                         (*fields.values(), provider_id))

    async def delete_provider(self, provider_id: int):
        await self._exec("DELETE FROM providers WHERE id=?", (provider_id,))

    # ---------------- proxies ----------------
    async def add_proxy(self, bot_id: int, url: str) -> bool:
        row = await self._fetchone("SELECT id FROM proxies WHERE bot_id=? AND url=?", (bot_id, url))
        if row:
            return False
        await self._exec("INSERT INTO proxies(bot_id, url, created_at) VALUES(?,?,?)",
                         (bot_id, url, time.time()))
        return True

    async def list_proxies(self, bot_id: int, only_enabled: bool = False):
        q = "SELECT * FROM proxies WHERE bot_id=?"
        if only_enabled:
            q += " AND enabled=1"
        return await self._fetchall(q + " ORDER BY id", (bot_id,))

    async def get_proxy(self, proxy_id: int):
        return await self._fetchone("SELECT * FROM proxies WHERE id=?", (proxy_id,))

    async def update_proxy(self, proxy_id: int, **fields):
        if not fields:
            return
        cols = ", ".join(f"{k}=?" for k in fields)
        await self._exec(f"UPDATE proxies SET {cols} WHERE id=?", (*fields.values(), proxy_id))

    async def delete_proxy(self, proxy_id: int):
        await self._exec("DELETE FROM proxies WHERE id=?", (proxy_id,))

    async def clear_dead_proxies(self, bot_id: int, min_fail: int = 3) -> int:
        rows = await self._fetchall(
            "SELECT id FROM proxies WHERE bot_id=? AND fail_count>=? AND success_count=0",
            (bot_id, min_fail),
        )
        for r in rows:
            await self.delete_proxy(r["id"])
        return len(rows)

    # ---------------- settings ----------------
    async def get_settings(self, bot_id: int) -> dict:
        merged = dict(DEFAULT_SETTINGS)
        rows = await self._fetchall("SELECT key, value FROM settings WHERE bot_id=?", (bot_id,))
        for r in rows:
            merged[r["key"]] = r["value"]
        return merged

    async def get_setting(self, bot_id: int, key: str, default: str = "") -> str:
        row = await self._fetchone(
            "SELECT value FROM settings WHERE bot_id=? AND key=?", (bot_id, key))
        if row:
            return row["value"]
        return DEFAULT_SETTINGS.get(key, default)

    async def set_setting(self, bot_id: int, key: str, value: Any):
        await self._exec(
            """INSERT INTO settings(bot_id, key, value) VALUES(?,?,?)
               ON CONFLICT(bot_id, key) DO UPDATE SET value=excluded.value""",
            (bot_id, key, str(value)),
        )

    # ---------------- logs ----------------
    async def log(self, bot_id: Optional[int], level: str, message: str):
        try:
            await self._exec("INSERT INTO logs(bot_id, ts, level, message) VALUES(?,?,?,?)",
                             (bot_id, time.time(), level, message[:2000]))
        except Exception:
            pass

    async def recent_logs(self, bot_id: int, limit: int = 20):
        return await self._fetchall(
            "SELECT * FROM logs WHERE bot_id=? ORDER BY id DESC LIMIT ?", (bot_id, limit))

    # ---------------- inboxes ----------------
    async def add_inbox(self, bot_id: int, provider_id: int, address: str,
                        password: str = "", token: str = "", meta: Optional[dict] = None) -> int:
        return await self._exec(
            """INSERT INTO inboxes(bot_id, provider_id, address, password, token, meta, created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (bot_id, provider_id, address, password, token, json.dumps(meta or {}), time.time()),
        )

    async def get_inbox(self, bot_id: int, address: str):
        return await self._fetchone(
            "SELECT * FROM inboxes WHERE bot_id=? AND address=? ORDER BY id DESC LIMIT 1",
            (bot_id, address))

    async def get_inbox_by_id(self, inbox_id: int):
        return await self._fetchone("SELECT * FROM inboxes WHERE id=?", (inbox_id,))

    async def list_inboxes(self, bot_id: int, limit: int = 10):
        return await self._fetchall(
            "SELECT * FROM inboxes WHERE bot_id=? ORDER BY id DESC LIMIT ?", (bot_id, limit))
