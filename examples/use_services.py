"""Example: how a future feature (a real task bot) uses the provider stack.

Run with:  python examples/use_services.py            (needs a bot row in the DB)
The DB is the same data/manager.db created by main.py — pick an existing bot_id,
or create one first through the web panel.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import DB_PATH, DEFAULT_SETTINGS
from db import Database
from manager import ProviderManager
from services import Services


async def demo(bot_id: int = 1):
    db = Database(DB_PATH)
    await db.init()
    if not await db.get_bot(bot_id):
        print(f"No bot #{bot_id} in {DB_PATH}. Add one via the web panel first.")
        return

    mgr = ProviderManager(db, bot_id, alert_cb=lambda t: print("ALERT:", t))
    svc = Services(db, bot_id, mgr)

    # 1) a proxy from the rotating pool (None when the pool is empty)
    proxy = await svc.pick_proxy()
    print("proxy:", proxy)

    # 2) solve a reCAPTCHA (uses the rotation + failover of all enabled captcha providers)
    try:
        token = await svc.solve_recaptcha(
            pageurl=await db.get_setting(bot_id, "test_pageurl"),
            sitekey=await db.get_setting(bot_id, "test_sitekey"),
        )
        print("captcha token:", token[:32], "...")
    except Exception as e:
        print("captcha failed:", e)

    # 3) a disposable inbox + wait for the OTP code
    try:
        inbox = await svc.create_email()
        print("inbox:", inbox["address"])
        row = await db.get_inbox_by_id(inbox["id"])
        code = await svc.wait_code(row, timeout=60, poll=5)
        print("code:", code)
    except Exception as e:
        print("email failed:", e)

    await db.close()


if __name__ == "__main__":
    asyncio.run(demo(int(sys.argv[1]) if len(sys.argv) > 1 else 1))
