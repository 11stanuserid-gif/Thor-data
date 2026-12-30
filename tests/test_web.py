"""Tests for the FastAPI onboarding panel using a fake hub (no Telegram network)."""
import httpx

from db import Database
from web.app import create_app


class FakeHub:
    def __init__(self, db):
        self.db = db
        self.running = set()

    def status_of(self, bot_id):
        return bot_id in self.running

    async def add_bot(self, token, admin_id):
        if ":" not in token:
            return None, "bad token"
        bid = await self.db.add_bot(token, admin_id, "demo_bot")
        rec = await self.db.get_bot(bid)
        self.running.add(bid)
        return rec, None

    async def start(self, bot_id):
        self.running.add(bot_id)

    async def stop(self, bot_id):
        self.running.discard(bot_id)
        await self.db.set_bot_enabled(bot_id, False)

    async def remove(self, bot_id):
        self.running.discard(bot_id)
        await self.db.delete_bot(bot_id)


async def test_index_and_api(tmp_path):
    db = Database(str(tmp_path / "web.db"))
    await db.init()
    hub = FakeHub(db)
    app = create_app(hub, db)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/")
        assert r.status_code == 200
        assert "Provider Manager" in r.text

        assert (await c.get("/api/health")).json()["ok"] is True

        r = await c.post("/api/bots", json={"token": "123:ABC", "admin_id": "42"})
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] and data["bot"]["username"] == "demo_bot" and data["bot"]["running"] is True

        bots = (await c.get("/api/bots")).json()["bots"]
        assert len(bots) == 1 and bots[0]["admin_id"] == 42

        bid = bots[0]["id"]
        assert (await c.post(f"/api/bots/{bid}/stop")).json()["ok"]
        assert (await c.get("/api/bots")).json()["bots"][0]["running"] is False
        assert (await c.post(f"/api/bots/{bid}/start")).json()["ok"]
        assert (await c.get("/api/bots")).json()["bots"][0]["running"] is True

        r = await c.post("/api/bots", json={"token": "123:ABC", "admin_id": "notnum"})
        assert r.status_code == 400

        assert (await c.delete(f"/api/bots/{bid}")).json()["ok"]
        assert (await c.get("/api/bots")).json()["bots"] == []

    await db.close()
