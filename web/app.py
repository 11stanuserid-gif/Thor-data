"""Web onboarding panel: enter bot token + admin id -> bot starts immediately."""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse

from config import WEB_PASSWORD


def create_app(hub, db):
    app = FastAPI(title="Provider Manager Setup", docs_url=None, redoc_url=None)
    index_file = Path(__file__).parent / "index.html"

    def authorized(request: Request) -> bool:
        if not WEB_PASSWORD:
            return True
        key = request.headers.get("X-Web-Key", "") or request.query_params.get("key", "")
        return key == WEB_PASSWORD

    def deny():
        return JSONResponse({"ok": False, "error": "Wrong panel password."}, status_code=401)

    @app.get("/", response_class=HTMLResponse)
    async def index():
        return index_file.read_text(encoding="utf-8")

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.get("/api/bots")
    async def list_bots(request: Request):
        if not authorized(request):
            return deny()
        bots = await db.list_bots()
        out = []
        for b in bots:
            out.append({
                "id": b["id"],
                "username": b.get("username") or "",
                "admin_id": b["admin_id"],
                "enabled": bool(b.get("enabled")),
                "running": hub.status_of(b["id"]),
            })
        return {"ok": True, "bots": out}

    @app.post("/api/bots")
    async def add_bot(request: Request):
        if not authorized(request):
            return deny()
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid JSON body."}, status_code=400)
        token = str(body.get("token") or "").strip()
        admin = str(body.get("admin_id") or "").strip()
        if not token or not admin.isdigit():
            return JSONResponse(
                {"ok": False, "error": "Token and numeric admin id are required."}, status_code=400)
        rec, err = await hub.add_bot(token, int(admin))
        if err:
            return JSONResponse({"ok": False, "error": err}, status_code=400)
        return {"ok": True, "bot": {
            "id": rec["id"], "username": rec.get("username") or "",
            "admin_id": rec["admin_id"], "running": hub.status_of(rec["id"]),
        }}

    @app.post("/api/bots/{bot_id}/start")
    async def start_bot(bot_id: int, request: Request):
        if not authorized(request):
            return deny()
        rec = await db.get_bot(bot_id)
        if not rec:
            return JSONResponse({"ok": False, "error": "Bot not found."}, status_code=404)
        await hub.start(bot_id)
        return {"ok": True}

    @app.post("/api/bots/{bot_id}/stop")
    async def stop_bot(bot_id: int, request: Request):
        if not authorized(request):
            return deny()
        rec = await db.get_bot(bot_id)
        if not rec:
            return JSONResponse({"ok": False, "error": "Bot not found."}, status_code=404)
        await hub.stop(bot_id)
        return {"ok": True}

    @app.patch("/api/bots/{bot_id}/admin")
    async def set_admin(bot_id: int, request: Request):
        """Galat admin ID fix karo — bot restart hoke nayi ID se chalega."""
        if not authorized(request):
            return deny()
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"ok": False, "error": "Invalid JSON body."}, status_code=400)
        admin = str(body.get("admin_id") or "").strip()
        if not admin.isdigit():
            return JSONResponse(
                {"ok": False, "error": "Numeric admin id is required."}, status_code=400)
        rec = await db.get_bot(bot_id)
        if not rec:
            return JSONResponse({"ok": False, "error": "Bot not found."}, status_code=404)
        await db.set_bot_admin(bot_id, int(admin))
        if hub.status_of(bot_id):
            await hub.stop(bot_id)
            await hub.start(bot_id)
        rec = await db.get_bot(bot_id)
        return {"ok": True, "bot": {
            "id": rec["id"], "username": rec.get("username") or "",
            "admin_id": rec["admin_id"], "running": hub.status_of(rec["id"]),
        }}

    @app.delete("/api/bots/{bot_id}")
    async def delete_bot(bot_id: int, request: Request):
        if not authorized(request):
            return deny()
        await hub.remove(bot_id)
        return {"ok": True}

    return app
