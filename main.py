#!/usr/bin/env python3
"""Entry point: starts the web setup panel and every enabled bot.

Usage:
    python main.py                 # web panel on :8080 + all bots from the database
    WEB_PORT=0 python main.py      # no web panel (headless)

Environment (optional):
    BOT_TOKEN + ADMIN_ID  -> quick-add this bot on startup
    WEB_PORT / WEB_HOST / WEB_PASSWORD
    DATA_DIR / DB_PATH
"""
import asyncio
import logging
import sys

from config import (DB_PATH, ENV_ADMIN_ID, ENV_BOT_TOKEN, WEB_HOST, WEB_PASSWORD,
                    WEB_PORT)
from db import Database
from runtime import BotHub

log = logging.getLogger("main")


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    db = Database(DB_PATH)
    await db.init()
    hub = BotHub(db)
    await hub.load_all()

    # Optional quick-add from environment (nice when you don't want the web panel)
    if ENV_BOT_TOKEN and ENV_ADMIN_ID.isdigit():
        rec, err = await hub.add_bot(ENV_BOT_TOKEN, int(ENV_ADMIN_ID))
        if err:
            log.warning("env bot add failed: %s", err)
        else:
            log.info("env bot @%s is running", rec.get("username") or rec["id"])

    try:
        if WEB_PORT > 0:
            import uvicorn
            from web.app import create_app
            app = create_app(hub, db)
            config = uvicorn.Config(app, host=WEB_HOST, port=WEB_PORT, log_level="warning")
            server = uvicorn.Server(config)
            print(f"🌐 Web setup panel: http://{WEB_HOST}:{WEB_PORT}"
                  + ("  (password protected)" if WEB_PASSWORD else ""))
            print("   Open it, paste your bot token + admin user id, and the bot starts instantly.")
            await server.serve()
        else:
            print("Headless mode — bots are running. Ctrl+C to stop.")
            await asyncio.Event().wait()
    finally:
        for bid in list(hub.runtimes.keys()):
            try:
                await hub.stop(bid)
            except Exception:
                pass
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nbye")
        sys.exit(0)
