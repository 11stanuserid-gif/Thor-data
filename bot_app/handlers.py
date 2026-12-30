"""Telegram admin panel handlers (aiogram v3).

build_router(rt) returns a Router wired to one BotRuntime `rt`.
"""
import asyncio
import base64
import html
import io
import json
import random
import time

from aiogram import F, Router
from aiogram.filters import Command, Filter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import KeyboardButton, Message, ReplyKeyboardMarkup

from adapters import (CUSTOM_CAPTCHA_HELP, CUSTOM_EMAIL_HELP,
                      DEFAULT_CUSTOM_CAPTCHA_CONFIG, DEFAULT_CUSTOM_EMAIL_CONFIG,
                      autodetect_captcha, autodetect_email,
                      mask_proxy, parse_proxy_blob)
from adapters.captcha import CAPTCHA_ADAPTERS
from adapters.email import EMAIL_ADAPTERS


# --------------------------------------------------------------------- helpers
def esc(x) -> str:
    return html.escape(str(x if x is not None else ""))


# Reply-button design system (advanced developer look):
#   green  (success) = main action  (add / test / run / create / start)
#   blue   (primary) = secondary    (menus / lists / back / settings)
#   red    (danger)  = destructive  (delete / cancel / stop)
SEP = "━━━━━━━━━━━━━━━━━━━━━━"
FOOTER = "│ ✨ ᴘʀᴏᴠɪᴅᴇʀ ᴍᴀɴᴀɢᴇʀ"
_SC = str.maketrans("abcdefghijklmnopqrstuvwxyz",
                    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ")


def sc(text: str) -> str:
    """Latin -> small-caps unicode, baaki characters as-is."""
    return str(text).lower().translate(_SC)


def frame(text: str) -> str:
    """Premium small-caps frame: separator + footer (short screens only)."""
    if len(text) > 3400 or FOOTER in text:
        return text
    return f"{text}\n{SEP}\n{FOOTER}"


def _style(text: str, data: str) -> str:
    t = text.lower()
    if any(w in t for w in ("delete", "cancel", "stop")) or ":del" in data:
        return "danger"
    if any(w in t for w in ("add", "test", "run", "create", "start",
                            "yes", "auto-detect", "import", "toggle", "arkose solver")):
        return "success"
    return "primary"


class _Btn:
    """Ek reply button: label user ko dikhta hai, data routing ke liye."""
    __slots__ = ("text", "data")

    def __init__(self, text, data):
        self.text, self.data = text, data


def btn(text: str, data: str) -> _Btn:
    return _Btn(text, data)


# Label -> action data. Reply button dabane par Telegram sirf label
# bhejta hai, isliye har keyboard banne par mapping yahan save hoti hai.
BTN_MAP = {}


def kbd(*rows) -> ReplyKeyboardMarkup:
    out = []
    for r in rows:
        row = [r] if isinstance(r, _Btn) else list(r)
        kb_row = []
        for b in row:
            BTN_MAP[b.text] = b.data
            try:
                kb_row.append(KeyboardButton(text=b.text, style=_style(b.text, b.data)))
            except Exception:
                kb_row.append(KeyboardButton(text=b.text))
        out.append(kb_row)
    return ReplyKeyboardMarkup(keyboard=out, resize_keyboard=True,
                               is_persistent=True,
                               input_field_placeholder="Neeche button dabao")


def mask_key(k: str) -> str:
    if not k:
        return "—"
    if len(k) <= 8:
        return "••••"
    return f"{k[:3]}••••{k[-3:]}"


def fmt_ts(ts) -> str:
    if not ts:
        return "—"
    return time.strftime("%m-%d %H:%M", time.localtime(ts))


def default_base(ptype: str, adapter: str) -> str:
    cls = (CAPTCHA_ADAPTERS if ptype == "captcha" else EMAIL_ADAPTERS).get(adapter)
    return (getattr(cls, "default_base", "") or "") if cls else ""


def make_captcha_b64() -> str:
    """Generate a small random numeric captcha PNG and return raw base64."""
    from PIL import Image, ImageDraw, ImageFont
    w, h = 130, 46
    img = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype(
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
    except Exception:
        font = ImageFont.load_default()
    code = "".join(random.choice("0123456789") for _ in range(4))
    d.text((12, 5), code, fill="black", font=font)
    for _ in range(25):
        x1, y1 = random.randint(0, w), random.randint(0, h)
        d.line((x1, y1, x1 + random.randint(-20, 20), y1 + random.randint(-10, 10)),
               fill=(random.randint(0, 160),) * 3)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode()


class IsAdmin(Filter):
    def __init__(self, rt):
        self.rt = rt

    async def __call__(self, event) -> bool:
        u = getattr(event, "from_user", None)
        return bool(u and u.id == self.rt.admin_id)


class W(StatesGroup):
    add_name = State()
    add_base = State()
    add_key = State()
    add_custom = State()
    edit_field = State()
    edit_custom = State()
    setting_value = State()
    bot_token = State()
    bot_admin = State()
    proxy_paste = State()
    proxy_url = State()


# --------------------------------------------------------------------- router
def build_router(rt) -> Router:
    router = Router()
    router.message.filter(IsAdmin(rt))
    db, mgr, hub = rt.db, rt.manager, rt.hub

    async def reply(event, text: str, keyboard=None):
        msg = getattr(event, "message", event)
        await msg.answer(frame(text), reply_markup=keyboard)

    # ---------------------------------------------------------- common menus
    def main_kb():
        return kbd(
            [btn("📊 Status", "m:status"), btn("🧩 Captcha", "m:captcha")],
            [btn("📧 Email", "m:email"), btn("🌐 Proxies", "m:proxy")],
            [btn("🔄 Rotation", "m:rotation"), btn("🧪 Test all", "m:testall")],
            [btn("🤖 Bots", "m:bots"), btn("⚙️ Settings", "m:settings")],
            [btn("📜 Logs", "m:logs"), btn("❓ Help", "m:help")],
            [btn("🧪 Creation Test", "m:creation"), btn("🌍 Sites / Endpoints", "m:sites")],
        )

    async def main_text() -> str:
        provs = await db.list_providers(rt.bot_id)
        c = sum(1 for p in provs if p["type"] == "captcha")
        e = sum(1 for p in provs if p["type"] == "email")
        proxies = await db.list_proxies(rt.bot_id)
        return (
            f"🤖 <b>{sc('Provider Manager')}</b>\n{SEP}\n"
            f"• 🟢 {sc('status')}: {sc('connected')} — <b>{esc(rt.name)}</b>\n"
            f"• 👑 {sc('admin')}: <code>{rt.admin_id}</code>\n{SEP}\n"
            f"• 🧩 {c} {sc('captcha')} · 📧 {e} {sc('email')} · 🌐 {len(proxies)} {sc('proxies')}\n\n"
            f"{sc('Neeche button dabao, section choose karo.')}"
        )

    def adapter_kb(ptype: str) -> ReplyKeyboardMarkup:
        rows = []
        if ptype == "captcha":
            rows.append([btn("🧩 Arkose Solver", "p:new:captcha:arkose")])
        rows.append([btn("✨ Auto-detect", f"p:new:{ptype}:auto")])
        names = (["capsolver", "anticaptcha", "capmonster", "twocaptcha"]
                 if ptype == "captcha" else ["mailtm", "onesecmail"])
        for n in names:
            cls = (CAPTCHA_ADAPTERS if ptype == "captcha" else EMAIL_ADAPTERS).get(n)
            rows.append([btn(getattr(cls, "label", n) if cls else n, f"p:new:{ptype}:{n}")])
        rows.append([btn(f"🛠 Custom HTTP ({ptype})", f"p:new:{ptype}:custom")])
        rows.append([btn(f"⬅️ {ptype.title()}", f"m:{ptype}")])
        return kbd(*rows)

    async def provider_list_view(ptype: str):
        rows = await db.list_providers(rt.bot_id, ptype)
        icon = "🧩" if ptype == "captcha" else "📧"
        title = "Captcha providers" if ptype == "captcha" else "Email providers"
        if not rows:
            text = f"{icon} <b>{title}</b>\n\nNo providers yet. Tap ➕ Add to create one."
        else:
            text = f"{icon} <b>{title}</b> ({len(rows)})\n\nTap a provider to manage it."
        kb_rows = []
        for r in rows:
            st = "🟢" if (r["enabled"] and r["status"] == "active") else (
                "🟡" if r["enabled"] else "⚪")
            kb_rows.append([btn(f"{st} {r['name']} · {r['adapter']} #{r['id']}", f"p:view:{r['id']}")])
        if ptype == "captcha":
            kb_rows.append([btn("🧩 Arkose Solver", "p:new:captcha:arkose")])
        if ptype == "email":
            kb_rows.append([btn("📬 Create inbox", "inbox:new"), btn("📁 My inboxes", "inbox:list")])
        kb_rows.append([btn(f"➕ Add {ptype}", f"p:add:{ptype}")])
        kb_rows.append([btn("⬅️ Menu", "m:menu")])
        return text, kbd(*kb_rows)

    async def provider_detail(pid: int):
        r = await db.get_provider(pid)
        if not r:
            return "Provider not found.", kbd([btn("⬅️ Menu", "m:menu")])
        ad_cls = (CAPTCHA_ADAPTERS if r["type"] == "captcha" else EMAIL_ADAPTERS).get(r["adapter"])
        label = getattr(ad_cls, "label", r["adapter"])
        avg = (r["total_latency"] / r["success_count"]) if r["success_count"] else 0
        if r["enabled"] and r["status"] == "active":
            status = "🟢 active"
        elif r["enabled"] and r["status"] == "cooldown":
            left = max(0, int((r["cooldown_until"] or 0) - time.time()))
            status = f"🟡 cooldown ({left}s)"
        else:
            status = "⚪ disabled"
        lines = [
            f"{'🧩' if r['type'] == 'captcha' else '📧'} <b>{esc(r['name'])}</b>",
            f"ID: {r['id']} · {r['type']} · adapter: <code>{esc(r['adapter'])}</code>",
            f"<i>{esc(label)}</i>",
            "",
            f"🔗 Base URL: <code>{esc(r['base_url'] or '—')}</code>",
            f"🔑 API key: <code>{esc(mask_key(r['api_key']))}</code>",
            f"Status: {status} · priority {r['priority']}",
            f"Stats: {r['success_count']}✓ / {r['fail_count']}✗ · avg {avg:.1f}s",
            f"Last check: {fmt_ts(r['last_check'])}",
        ]
        if r["last_error"]:
            err = str(r["last_error"])
            if "{" in err or "hydra" in err:   # purana raw JSON user ko mat dikhao
                err = "Email service ne sahi jawab nahi diya — dobara try karo."
            lines.append(f"Last error: {esc(err[:200])}")
        rows = []
        if r["type"] == "captcha" and r["adapter"] == "arkose":
            rows.append([btn("🧪 Health (pool)", f"t:health:{pid}"),
                         btn("🧪 Solve test", f"t:recaptcha:{pid}")])
        elif r["type"] == "captcha":
            rows.append([btn("🧪 Balance", f"t:balance:{pid}"), btn("🧪 reCAPTCHA", f"t:recaptcha:{pid}"),
                         btn("🧪 Image", f"t:image:{pid}")])
        else:
            rows.append([btn("🧪 Domains", f"t:domains:{pid}"), btn("🧪 Create inbox", f"t:inbox:{pid}")])
        rows.append([btn("▶️ Run full test", f"t:full:{pid}")])
        url_label = "✏️ Solver URL" if r["adapter"] == "arkose" else "✏️ Base URL"
        rows.append([btn("✏️ Name", f"p:edit:{pid}:name"), btn(url_label, f"p:edit:{pid}:base_url"),
                     btn("✏️ API key", f"p:edit:{pid}:api_key")])
        if r["adapter"] == "custom":
            rows.append([btn("⚙️ Edit JSON config", f"p:editcfg:{pid}")])
        rows.append([btn("🔁 Toggle on/off", f"p:toggle:{pid}"), btn("⬆️", f"p:up:{pid}"),
                     btn("⬇️", f"p:down:{pid}")])
        rows.append([btn("🗑 Delete provider", f"p:del:{pid}")])
        rows.append([btn(f"⬅️ {r['type'].title()} list", f"m:{r['type']}")])
        return "\n".join(lines), kbd(*rows)

    # ---------------------------------------------------------- test batteries
    async def run_tests(row: dict):
        out = []
        if row["type"] == "captcha":
            ok, msg = await mgr.quick_test(row, rt.http)
            out.append(("Health (pool)" if row.get("adapter") == "arkose" else "Balance", ok, msg))
            sitekey = await db.get_setting(rt.bot_id, "test_sitekey", "")
            pageurl = await db.get_setting(rt.bot_id, "test_pageurl", "")
            ok, msg = await mgr.test_recaptcha(row, rt.http, sitekey, pageurl)
            out.append(("reCAPTCHA v2 solve", ok, msg))
        else:
            ok, msg = await mgr.quick_test(row, rt.http)
            out.append(("Domains", ok, msg))
            ok, res = await mgr.test_email_inbox(row, rt.http)
            if ok:
                out.append(("Create inbox", True, res["address"]))
            else:
                out.append(("Create inbox", False, res))
        return out

    def format_test_results(row: dict, results) -> str:
        lines = [f"🧪 <b>Test results — {esc(row['name'])}</b>", ""]
        for label, ok, msg in results:
            lines.append(f"{'✅' if ok else '❌'} {label}: {esc(str(msg)[:250])}")
        return "\n".join(lines)

    # ---------------------------------------------------------- commands
    @router.message(Command("start"))
    async def cmd_start(m: Message, state: FSMContext):
        await state.clear()
        await m.answer(await main_text(), reply_markup=main_kb())

    @router.message(Command("menu"))
    async def cmd_menu(m: Message, state: FSMContext):
        await state.clear()
        await m.answer(await main_text(), reply_markup=main_kb())

    @router.message(Command("help"))
    async def cmd_help(m: Message):
        await m.answer(
            "🤖 <b>Provider Manager — help</b>\n\n"
            "• 🧩 Captcha: Arkose Solver (apna) / 2Captcha / CapSolver / AntiCaptcha / CapMonster / custom — Arkose ke liye Captcha > Arkose Solver lagao, URL default bhara milega, API key khud daalo, Health button pool dikhayega\n"
            "• 📧 Email: add mail.tm / mail.gw / 1secmail / custom, create inboxes, read OTP codes\n"
            "• 🌐 Proxies: paste a list or import from URL, test them, remove dead ones\n"
            "• 🔄 Rotation: priority / round-robin / random / least-fail + failover cooldown + admin alerts\n"
            "• 🤖 Bots: add another bot with just its token + admin id\n\n"
            "Use /start to open the panel."
        )

    @router.message(Command("cancel"))
    async def cmd_cancel(m: Message, state: FSMContext):
        await state.clear()
        await m.answer(frame("Cancelled."), reply_markup=main_kb())

    # ---------------------------------------------------------- main menu
    async def cb_menu(call, state: FSMContext):
        await state.clear()
        await reply(call, await main_text(), main_kb())
        await call.answer()

    async def cb_status(call):
        provs = await db.list_providers(rt.bot_id)
        lines = ["📊 <b>Status</b>", ""]
        for ptype, icon in (("captcha", "🧩"), ("email", "📧")):
            rows = [p for p in provs if p["type"] == ptype]
            active = sum(1 for r in rows if r["enabled"] and r["status"] == "active")
            cool = sum(1 for r in rows if r["enabled"] and r["status"] == "cooldown")
            off = sum(1 for r in rows if not r["enabled"])
            lines.append(f"{icon} {ptype.title()}: {active} active · {cool} cooldown · {off} disabled")
            for r in rows[:8]:
                mark = "🟢" if (r["enabled"] and r["status"] == "active") else (
                    "🟡" if r["enabled"] else "⚪")
                lines.append(f"  {mark} {esc(r['name'])} ({r['adapter']}) · {r['success_count']}✓ {r['fail_count']}✗")
        pr = await db.list_proxies(rt.bot_id)
        okp = sum(1 for x in pr if (x["fail_count"] or 0) < 3)
        lines.append(f"\n🌐 Proxies: {len(pr)} total · {okp} healthy")
        mode = await db.get_setting(rt.bot_id, "rotation_mode", "priority")
        lines.append(f"🔄 Rotation: <b>{esc(mode)}</b>")
        await reply(call, "\n".join(lines), kbd([btn("🔁 Refresh status", "m:status")], [btn("⬅️ Menu", "m:menu")]))
        await call.answer()


    async def cb_sites(call):
        """Main kaam: kaunsi sites/endpoints lage hain, sab ek jagah."""
        provs = await db.list_providers(rt.bot_id)
        proxies = await db.list_proxies(rt.bot_id)
        test_page = await db.get_setting(rt.bot_id, "test_pageurl", "")
        proxy_url = await db.get_setting(rt.bot_id, "proxy_test_url", "")
        lines = ["🌍 <b>Sites / Endpoints</b>", "",
                 "<b>🧩 Captcha sites</b>",
                 "• Arkose Solver (apna): <code>front-door-production-8a1345e8.up.railway.app</code> — POST /solve · GET /health",
                 "• 2Captcha/RuCaptcha: <code>2captcha.com</code> — /in.php · /res.php",
                 "• CapSolver: <code>api.capsolver.com</code> — /createTask · /getTaskResult · /getBalance",
                 "• AntiCaptcha: <code>api.anti-captcha.com</code> — /createTask · /getTaskResult · /getBalance",
                 "• CapMonster: <code>api.capmonster.cloud</code> — /createTask · /getTaskResult · /getBalance",
                 "• Custom HTTP: apna JSON config (balance/solve/poll)",
                 "", "<b>📧 Email sites</b>",
                 "• mail.tm: <code>api.mail.tm</code> — /domains · /accounts · /token · /messages",
                 "• mail.gw: <code>api.mail.gw</code> — /domains · /accounts · /token · /messages",
                 "• 1secmail: <code>1secmail.com/api/v1</code> — getDomainList · genRandomMailbox · getMessages · readMessage",
                 "• Custom HTTP: apna JSON config (domains/create/messages/read)",
                 "", "<b>🌐 Proxy / test sites</b>",
                 f"• Proxy test: <code>{esc(proxy_url)}</code>",
                 f"• Captcha test page: <code>{esc(test_page)}</code>",
                 "", "<b>🖥 Web panel endpoints</b>",
                 "• GET / · GET /api/health · GET/POST /api/bots · start/stop/delete",
                 "", "<b>✅ Abhi configured</b>"]
        if provs:
            for r in provs:
                mark = "🟢" if r["enabled"] else "⚪"
                lines.append(f"{mark} {esc(r['type'])} · {esc(r['name'])} ({esc(r['adapter'])}) — <code>{esc(r['base_url'] or 'default')}</code>")
        else:
            lines.append("• Koi provider add nahi hai — Captcha/Email se add karo, endpoints upar ready hain.")
        lines.append(f"• 🌐 Proxies: {len(proxies)} configured")
        await reply(call, "\n".join(lines),
                    kbd([btn("🧪 Creation Test", "m:creation")], [btn("⬅️ Menu", "m:menu")]))
        await call.answer()

    async def cb_creation(call):
        """Ek tap par poora creation flow test, step-by-step result."""
        await call.answer("Creation test chal raha hai…")
        lines = ["🧪 <b>Creation Test</b>", ""]
        passed = failed = 0
        # 1) Random email
        try:
            inbox = await rt.services.create_email()
            lines.append(f"✅ 1. Random email bana: <code>{esc(inbox.get('address',''))}</code>")
            passed += 1
        except Exception:
            lines.append("❌ 1. Random email nahi bana — email services down lag rahi hain, thodi der baad try karo.")
            failed += 1
        # 2) Captcha solver health
        provs = await db.list_providers(rt.bot_id, "captcha")
        enabled = [r for r in provs if r["enabled"]]
        if not enabled:
            lines.append("⚠️ 2. Captcha provider add nahi hai — Captcha > 🧩 Arkose Solver se lagao, API key daalo.")
            failed += 1
        else:
            ok_any = False
            for r in enabled:
                ok, msg = await mgr.quick_test(r, rt.http)
                if ok:
                    lines.append(f"✅ 2. Captcha ({esc(r['name'])}): {esc(str(msg)[:120])}")
                    ok_any = True
                    break
            if ok_any:
                passed += 1
            else:
                lines.append("❌ 2. Captcha solver jawab nahi de raha — API key / pool check karo (Health button).")
                failed += 1
        # 3) Proxy check
        proxies = await db.list_proxies(rt.bot_id)
        if not proxies:
            lines.append("⚠️ 3. Proxy ek bhi add nahi hai — Proxies se add karo.")
            failed += 1
        else:
            test_url = await db.get_setting(rt.bot_id, "proxy_test_url", "https://api.ipify.org?format=json")
            res = await mgr.test_all_proxies(rt.http, test_url)
            mark = "✅" if res["ok"] else "❌"
            lines.append(f"{mark} 3. Proxy: {res['ok']} OK · {res['fail']} fail / {res['total']} total")
            if res["ok"]:
                passed += 1
            else:
                failed += 1
        # 4) Site endpoint check
        test_page = await db.get_setting(rt.bot_id, "test_pageurl", "")
        try:
            async with rt.http.get(test_page, timeout=20) as r:
                code = r.status
            if code < 500:
                lines.append(f"✅ 4. Site endpoint khula: <code>{esc(test_page)}</code> (HTTP {code})")
                passed += 1
            else:
                lines.append(f"❌ 4. Site endpoint HTTP {code} de raha hai: <code>{esc(test_page)}</code>")
                failed += 1
        except Exception:
            lines.append("❌ 4. Site endpoint se connect nahi ho paya — Settings me Test page URL check karo.")
            failed += 1
        lines.append("")
        lines.append(f"<b>Result: {passed} pass · {failed} fail / 4</b>")
        await call.message.answer(frame("\n".join(lines)),
                                  reply_markup=kbd([btn("🧪 Creation Test", "m:creation")],
                                                   [btn("⬅️ Menu", "m:menu")]))

    async def cb_list(call):
        ptype = "captcha" if call.data == "m:captcha" else "email"
        text, keyboard = await provider_list_view(ptype)
        await reply(call, text, keyboard)
        await call.answer()

    async def cb_logs(call):
        rows = await db.recent_logs(rt.bot_id, 15)
        if not rows:
            text = "📜 No logs yet."
        else:
            text = "📜 <b>Recent logs</b>\n\n" + "\n".join(
                f"<code>{fmt_ts(r['ts'])}</code> {esc(r['level'])}: {esc(str(r['message'])[:200])}"
                for r in rows
            )
        await reply(call, text, kbd([btn("🔁 Refresh logs", "m:logs")], [btn("⬅️ Menu", "m:menu")]))
        await call.answer()

    async def cb_testall(call):
        await call.answer("Testing all providers…")
        rows = await db.list_providers(rt.bot_id)
        enabled = [r for r in rows if r["enabled"]]
        if not enabled:
            await call.message.answer("No enabled providers to test.", reply_markup=kbd([btn("⬅️ Menu", "m:menu")]))
            return
        lines = ["🧪 <b>Test all providers</b>", ""]
        for r in enabled:
            ok, msg = await mgr.quick_test(r, rt.http)
            lines.append(f"{'✅' if ok else '❌'} {esc(r['name'])} ({r['adapter']}): {esc(str(msg)[:120])}")
        await call.message.answer("\n".join(lines), reply_markup=kbd([btn("⬅️ Menu", "m:menu")]))

    # ---------------------------------------------------------- providers: list/add
    async def cb_add(call):
        ptype = call.data.split(":")[2]
        await reply(call, "Select the adapter type:", adapter_kb(ptype))
        await call.answer()

    async def cb_new(call, state: FSMContext):
        parts = call.data.split(":", 3)
        ptype, adapter = parts[2], parts[3]
        await state.set_state(W.add_name)
        await state.update_data(ptype=ptype, adapter=adapter, config={})
        await reply(call, f"➕ New <b>{esc(ptype)}</b> provider — adapter <code>{esc(adapter)}</code>\n\n"
                          f"Send a short <b>name</b> for it.\n/cancel to cancel.")
        await call.answer()

    @router.message(W.add_name)
    async def w_add_name(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        name = (m.text or "").strip()[:64]
        if not name:
            await m.answer("Send a name please.")
            return
        await state.update_data(name=name)
        ptype, adapter = data.get("ptype"), data.get("adapter")
        dflt = default_base(ptype, adapter)
        hint = (f"\nDefault: <code>{esc(dflt)}</code> — send /skip to use it." if dflt
                else "\nRequired, e.g. <code>https://api.example.com</code>")
        await state.set_state(W.add_base)
        await m.answer(f"🔗 Send the <b>base URL</b>.{hint}")

    @router.message(W.add_base)
    async def w_add_base(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        txt = (m.text or "").strip()
        base = "" if txt.lower() in ("/skip", "skip", "-", "default") else txt
        if base and not base.startswith(("http://", "https://")):
            base = "https://" + base
        if not base:
            base = default_base(data.get("ptype"), data.get("adapter"))
        if not base:
            await m.answer("Base URL is required for this adapter. Send it, e.g. https://api.example.com")
            return
        await state.update_data(base_url=base)
        await state.set_state(W.add_key)
        no_key = data.get("ptype") == "email" and data.get("adapter") in ("mailtm", "onesecmail")
        await m.answer("🔑 Send the <b>API key</b>" + (" (not needed for this adapter — send /skip)."
                                                      if no_key else "."))

    @router.message(W.add_key)
    async def w_add_key(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        txt = (m.text or "").strip()
        api_key = "" if txt.lower() in ("/skip", "skip", "-") else txt
        await state.update_data(api_key=api_key)
        if data.get("adapter") == "custom":
            await state.set_state(W.add_custom)
            await m.answer(CUSTOM_CAPTCHA_HELP if data.get("ptype") == "captcha" else CUSTOM_EMAIL_HELP)
            return
        await finish_add(m, state)

    @router.message(W.add_custom)
    async def w_add_custom(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        txt = (m.text or "").strip()
        if txt.lower() in ("/skip", "skip"):
            cfg = (DEFAULT_CUSTOM_CAPTCHA_CONFIG if data.get("ptype") == "captcha"
                   else DEFAULT_CUSTOM_EMAIL_CONFIG)
        else:
            try:
                cfg = json.loads(txt)
            except Exception as e:
                await m.answer(f"❌ Invalid JSON: {esc(str(e)[:150])}\nFix it and resend, or /cancel.")
                return
            if not isinstance(cfg, dict):
                await m.answer("JSON must be an object. Try again or /cancel.")
                return
        await state.update_data(config=cfg)
        await finish_add(m, state)

    async def finish_add(event, state: FSMContext):
        data = await state.get_data()
        ptype = data.get("ptype")
        adapter = data.get("adapter")
        name = data.get("name") or "provider"
        base = data.get("base_url") or default_base(ptype, adapter)
        key = data.get("api_key") or ""
        cfg = data.get("config") or {}

        if adapter == "auto":
            try:
                if ptype == "captcha":
                    adapter, det = await autodetect_captcha(rt.http, base, key)
                else:
                    adapter, det = await autodetect_email(rt.http, base, key)
            except Exception as e:
                await state.clear()
                await reply(event, f"❌ Auto-detect failed: {esc(str(e)[:300])}\n\n"
                                   f"Pick the adapter manually:", adapter_kb(ptype))
                return

        pid = await db.add_provider(rt.bot_id, ptype, adapter, name, base, key, cfg)
        row = await db.get_provider(pid)
        await state.clear()
        await db.log(rt.bot_id, "INFO", f"provider added: {name} ({ptype}/{adapter})")
        await reply(event, f"💾 Saved <b>{esc(name)}</b> as <code>{esc(adapter)}</code>.\nRunning tests…")
        results = await run_tests(row)
        await reply(event, format_test_results(row, results),
                    kbd([btn("▶️ Test again", f"t:full:{pid}")],
                        [btn("⬅️ Open provider", f"p:view:{pid}")],
                        [btn("⬅️ Menu", "m:menu")]))

    # ---------------------------------------------------------- provider detail actions
    async def cb_view(call):
        pid = int(call.data.split(":")[2])
        text, keyboard = await provider_detail(pid)
        await reply(call, text, keyboard)
        await call.answer()

    async def cb_toggle(call):
        pid = int(call.data.split(":")[2])
        row = await db.get_provider(pid)
        if not row:
            await call.answer("Not found", show_alert=True)
            return
        new_enabled = 0 if row["enabled"] else 1
        await db.update_provider(pid, enabled=new_enabled, status="active", cooldown_until=0, fail_count=0)
        text, keyboard = await provider_detail(pid)
        await reply(call, text, keyboard)
        await call.answer("Enabled" if new_enabled else "Disabled")

    async def cb_up(call):
        pid = int(call.data.split(":")[2])
        row = await db.get_provider(pid)
        if row:
            await db.update_provider(pid, priority=max(0, (row["priority"] or 0) - 10))
        text, keyboard = await provider_detail(pid)
        await reply(call, text, keyboard)
        await call.answer()

    async def cb_down(call):
        pid = int(call.data.split(":")[2])
        row = await db.get_provider(pid)
        if row:
            await db.update_provider(pid, priority=(row["priority"] or 0) + 10)
        text, keyboard = await provider_detail(pid)
        await reply(call, text, keyboard)
        await call.answer()

    async def cb_del(call):
        pid = int(call.data.split(":")[2])
        row = await db.get_provider(pid)
        if not row:
            await call.answer("Not found", show_alert=True)
            return
        await reply(call, f"🗑 Delete <b>{esc(row['name'])}</b>? This cannot be undone.",
                    kbd([btn("✅ Yes, delete provider", f"p:delok:{pid}")], [btn("⬅️ Keep provider", f"p:view:{pid}")]))
        await call.answer()

    async def cb_delok(call):
        pid = int(call.data.split(":")[2])
        row = await db.get_provider(pid)
        ptype = row["type"] if row else "captcha"
        await db.delete_provider(pid)
        text, keyboard = await provider_list_view(ptype)
        await reply(call, "🗑 Deleted.\n\n" + text, keyboard)
        await call.answer()

    async def cb_edit(call, state: FSMContext):
        _, _, pid, field = call.data.split(":")
        await state.set_state(W.edit_field)
        await state.update_data(pid=int(pid), field=field)
        await reply(call, f"✏️ Send the new <b>{esc(field)}</b> value.\n/cancel to cancel.")
        await call.answer()

    @router.message(W.edit_field)
    async def w_edit_field(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        pid, field = data["pid"], data["field"]
        val = (m.text or "").strip()
        row = await db.get_provider(pid)
        if not row:
            await state.clear()
            await m.answer("Provider no longer exists.")
            return
        if field == "base_url":
            if val.lower() in ("/skip", "skip", "-", "default"):
                val = default_base(row["type"], row["adapter"])
            elif val and not val.startswith(("http://", "https://")):
                val = "https://" + val
        await db.update_provider(pid, **{field: val})
        await state.clear()
        text, keyboard = await provider_detail(pid)
        await m.answer("✅ Updated.\n\n" + text, reply_markup=keyboard)

    async def cb_editcfg(call, state: FSMContext):
        pid = int(call.data.split(":")[2])
        await state.set_state(W.edit_custom)
        await state.update_data(pid=pid)
        row = await db.get_provider(pid)
        cur = (row or {}).get("config") or "{}"
        await reply(call, "⚙️ Send the new JSON config (overwrites the old one).\n"
                          f"Current:\n<code>{esc(str(cur)[:800])}</code>\n\n/cancel to cancel.")
        await call.answer()

    @router.message(W.edit_custom)
    async def w_edit_custom(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        pid = data["pid"]
        try:
            cfg = json.loads((m.text or "").strip())
            if not isinstance(cfg, dict):
                raise ValueError("must be a JSON object")
        except Exception as e:
            await m.answer(f"❌ Invalid JSON: {esc(str(e)[:150])} — try again or /cancel.")
            return
        await db.update_provider(pid, config=json.dumps(cfg))
        await state.clear()
        text, keyboard = await provider_detail(pid)
        await m.answer("✅ Config updated.\n\n" + text, reply_markup=keyboard)

    # ---------------------------------------------------------- provider tests
    async def cb_test(call):
        parts = call.data.split(":")
        if len(parts) < 3:
            await call.answer()
            return
        op, pid = parts[1], int(parts[2])
        row = await db.get_provider(pid)
        if not row:
            await call.answer("Not found", show_alert=True)
            return
        await call.answer("Testing…")
        head = f"🧪 <b>{esc(row['name'])}</b> — "
        if op == "health":
            ok, msg = await mgr.test_health(row, rt.http)
            text = head + f"solver health\n{'✅' if ok else '❌'} {esc(str(msg)[:300])}"
        elif op in ("balance", "domains"):
            ok, msg = await mgr.quick_test(row, rt.http)
            text = head + f"balance/domains\n{'✅' if ok else '❌'} {esc(str(msg)[:300])}"
        elif op == "recaptcha":
            sitekey = await db.get_setting(rt.bot_id, "test_sitekey", "")
            pageurl = await db.get_setting(rt.bot_id, "test_pageurl", "")
            ok, msg = await mgr.test_recaptcha(row, rt.http, sitekey, pageurl)
            text = head + f"reCAPTCHA v2\n{'✅' if ok else '❌'} {esc(str(msg)[:300])}"
        elif op == "image":
            try:
                b64 = make_captcha_b64()
            except Exception as e:
                text = head + f"❌ could not generate test captcha: {esc(str(e)[:120])}"
                await call.message.answer(text)
                return
            ok, msg = await mgr.test_image(row, rt.http, b64)
            text = head + f"image captcha\n{'✅' if ok else '❌'} {esc(str(msg)[:300])}"
        elif op == "inbox":
            ok, res = await mgr.test_email_inbox(row, rt.http)
            text = head + "create inbox\n" + (f"✅ {esc(res['address'])}" if ok else f"❌ {esc(str(res)[:300])}")
        elif op == "full":
            results = await run_tests(row)
            text = format_test_results(row, results)
        else:
            text = "Unknown test."
        await call.message.answer(text, reply_markup=kbd([btn("⬅️ Provider", f"p:view:{pid}")]))

    # ---------------------------------------------------------- rotation menu
    async def rotation_menu():
        s = await db.get_settings(rt.bot_id)
        alert = "ON" if s.get("alert_on_fail") == "1" else "OFF"
        text = (
            f"🔄 <b>Rotation &amp; reliability</b>\n\n"
            f"Mode: <b>{esc(s['rotation_mode'])}</b>\n"
            f"Cooldown: {esc(s['cooldown_seconds'])}s · Max retries: {esc(s['max_retries'])}\n"
            f"Alert on fail: <b>{alert}</b> (cooldown {esc(s['alert_cooldown'])}s)\n"
            f"Health check every: {esc(s['health_interval'])}s\n\n"
            f"<b>priority</b> = lowest number first · <b>round_robin</b> · "
            f"<b>random</b> · <b>least_fail</b>"
        )
        kb = kbd(
            [btn("Priority", "rot:mode:priority"), btn("Round-robin", "rot:mode:round_robin")],
            [btn("Random", "rot:mode:random"), btn("Least-fail", "rot:mode:least_fail")],
            [btn("Cooldown", "rot:set:cooldown_seconds"), btn("Max retries", "rot:set:max_retries")],
            [btn("Alert cooldown", "rot:set:alert_cooldown"), btn("Health interval", "rot:set:health_interval")],
            [btn("🔔 Toggle alerts", "rot:toggle_alert")],
            [btn("⬅️ Menu", "m:menu")],
        )
        return text, kb

    async def cb_rotation(call):
        text, kb = await rotation_menu()
        await reply(call, text, kb)
        await call.answer()

    async def cb_rot_mode(call):
        mode = call.data.split(":")[2]
        if mode not in ("priority", "round_robin", "random", "least_fail"):
            await call.answer("Unknown mode", show_alert=True)
            return
        await db.set_setting(rt.bot_id, "rotation_mode", mode)
        text, kb = await rotation_menu()
        await reply(call, text, kb)
        await call.answer(f"Mode: {mode}")

    async def cb_rot_toggle_alert(call):
        cur = await db.get_setting(rt.bot_id, "alert_on_fail", "1")
        await db.set_setting(rt.bot_id, "alert_on_fail", "0" if cur == "1" else "1")
        text, kb = await rotation_menu()
        await reply(call, text, kb)
        await call.answer()

    # ---------------------------------------------------------- settings
    async def settings_menu():
        s = await db.get_settings(rt.bot_id)
        text = (f"⚙️ <b>Settings</b>\n\n"
                f"HTTP timeout: {esc(s['http_timeout'])}s\n"
                f"Test sitekey: <code>{esc(s['test_sitekey'])}</code>\n"
                f"Test page URL: {esc(s['test_pageurl'])}\n"
                f"Proxy test URL: {esc(s['proxy_test_url'])}")
        kb = kbd(
            [btn("HTTP timeout", "set:http_timeout"), btn("Test sitekey", "set:test_sitekey")],
            [btn("Test page URL", "set:test_pageurl"), btn("Proxy test URL", "set:proxy_test_url")],
            [btn("⬅️ Menu", "m:menu")],
        )
        return text, kb

    async def cb_settings(call):
        text, kb = await settings_menu()
        await reply(call, text, kb)
        await call.answer()

    async def cb_setting(call, state: FSMContext):
        if call.data.startswith("rot:set:"):
            key = call.data.split(":", 2)[2]
            back = "m:rotation"
        else:
            key = call.data.split(":", 1)[1]
            back = "m:settings"
        await state.set_state(W.setting_value)
        await state.update_data(key=key, back=back)
        await reply(call, f"✏️ Send the new value for <b>{esc(key)}</b>.\n/cancel to cancel.")
        await call.answer()

    @router.message(W.setting_value)
    async def w_setting(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        data = await state.get_data()
        key, back = data["key"], data.get("back", "m:settings")
        val = (m.text or "").strip()
        if key in ("cooldown_seconds", "max_retries", "alert_cooldown", "health_interval", "http_timeout"):
            if not val.isdigit():
                await m.answer("Please send a whole number (digits only).")
                return
        await db.set_setting(rt.bot_id, key, val)
        await state.clear()
        text, kb = (await rotation_menu()) if back == "m:rotation" else (await settings_menu())
        await m.answer("✅ Saved.\n\n" + text, reply_markup=kb)

    # ---------------------------------------------------------- proxies
    async def proxy_menu():
        prs = await db.list_proxies(rt.bot_id)
        healthy = sum(1 for x in prs if (x["fail_count"] or 0) < 3)
        text = (f"🌐 <b>Proxy pool</b>\n\n"
                f"Total: {len(prs)} · healthy: {healthy}\n\n"
                f"Add proxies by pasting lines or importing a list URL, then test them.")
        kb = kbd(
            [btn("➕ Add proxies", "proxy:add"), btn("🔗 Import URL", "proxy:url")],
            [btn("🧪 Test all", "proxy:test"), btn("🧹 Remove dead", "proxy:clean")],
            [btn("📋 Show list", "proxy:list:0")],
            [btn("⬅️ Menu", "m:menu")],
        )
        return text, kb

    async def cb_proxy(call):
        text, kb = await proxy_menu()
        await reply(call, text, kb)
        await call.answer()

    async def cb_proxy_add(call, state: FSMContext):
        await state.set_state(W.proxy_paste)
        await reply(call, "➕ Paste proxy lines, one per line:\n"
                          "<code>host:port</code>\n<code>host:port:user:pass</code>\n"
                          "<code>user:pass@host:port</code>\n<code>socks5://host:port</code>\n\n"
                          "/cancel to cancel.")
        await call.answer()

    @router.message(W.proxy_paste)
    async def w_proxy_paste(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        urls = parse_proxy_blob(m.text or "")
        if not urls:
            await m.answer("Couldn't parse any proxies. Example: host:port or user:pass@host:port\n"
                           "/cancel to cancel.")
            return
        added = 0
        for u in urls:
            if await db.add_proxy(rt.bot_id, u):
                added += 1
        await state.clear()
        await m.answer(f"💾 Added {added} new proxies ({len(urls) - added} duplicates). Testing now…")
        test_url = await db.get_setting(rt.bot_id, "proxy_test_url", "https://api.ipify.org?format=json")
        res = await mgr.test_all_proxies(rt.http, test_url)
        await m.answer(f"🧪 <b>Proxy test</b>\n✅ OK: {res['ok']} · ❌ Failed: {res['fail']} of {res['total']}",
                       reply_markup=kbd([btn("⬅️ Proxies", "m:proxy")]))

    async def cb_proxy_url(call, state: FSMContext):
        await state.set_state(W.proxy_url)
        await reply(call, "🔗 Send the URL of a proxy list (plain text, one proxy per line).\n/cancel to cancel.")
        await call.answer()

    @router.message(W.proxy_url)
    async def w_proxy_url(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        url = (m.text or "").strip()
        if not url.startswith(("http://", "https://")):
            await m.answer("Send a valid http(s) URL or /cancel.")
            return
        try:
            async with rt.http.get(url, timeout=25) as r:
                text = await r.text()
        except Exception as e:
            await m.answer(f"❌ Could not fetch that URL: {esc(str(e)[:200])}\nTry again or /cancel.")
            return
        urls = parse_proxy_blob(text)
        if not urls:
            await state.clear()
            await m.answer("No proxies found in that text.", reply_markup=kbd([btn("⬅️ Proxies", "m:proxy")]))
            return
        added = 0
        for u in urls:
            if await db.add_proxy(rt.bot_id, u):
                added += 1
        await state.clear()
        await m.answer(f"💾 Imported {added} new proxies ({len(urls) - added} duplicates). Testing now…")
        test_url = await db.get_setting(rt.bot_id, "proxy_test_url", "https://api.ipify.org?format=json")
        res = await mgr.test_all_proxies(rt.http, test_url)
        await m.answer(f"🧪 <b>Proxy test</b>\n✅ OK: {res['ok']} · ❌ Failed: {res['fail']} of {res['total']}",
                       reply_markup=kbd([btn("⬅️ Proxies", "m:proxy")]))

    async def cb_proxy_test(call):
        await call.answer("Testing proxies…")
        test_url = await db.get_setting(rt.bot_id, "proxy_test_url", "https://api.ipify.org?format=json")
        res = await mgr.test_all_proxies(rt.http, test_url)
        await call.message.answer(f"🧪 <b>Proxy test</b>\n✅ OK: {res['ok']} · ❌ Failed: {res['fail']} of {res['total']}",
                                  reply_markup=kbd([btn("⬅️ Proxies", "m:proxy")]))

    async def cb_proxy_clean(call):
        n = await db.clear_dead_proxies(rt.bot_id, 3)
        await call.answer(f"Removed {n} dead proxies", show_alert=True)
        text, kb = await proxy_menu()
        await reply(call, text, kb)

    async def cb_proxy_list(call):
        page = int(call.data.split(":")[2] or 0)
        prs = await db.list_proxies(rt.bot_id)
        per = 10
        chunk = prs[page * per:(page + 1) * per]
        lines = [f"📋 <b>Proxies</b> ({page * per + 1}-{page * per + len(chunk)} of {len(prs)})", ""]
        for r in chunk:
            st = "🟢" if (r["fail_count"] or 0) == 0 else ("🟡" if r["fail_count"] < 3 else "🔴")
            lines.append(f"{st} <code>{esc(mask_proxy(r['url']))}</code> · {r['latency_ms']}ms · "
                         f"{r['success_count']}✓/{r['fail_count']}✗")
        if not prs:
            lines.append("No proxies yet.")
        nav = []
        if page > 0:
            nav.append(btn("⬅️ Prev", f"proxy:list:{page - 1}"))
        if (page + 1) * per < len(prs):
            nav.append(btn("Next ➡️", f"proxy:list:{page + 1}"))
        kbrows = ([nav] if nav else []) + [[btn("⬅️ Proxies", "m:proxy")]]
        await reply(call, "\n".join(lines), kbd(*kbrows))
        await call.answer()

    # ---------------------------------------------------------- email inbox
    async def cb_inbox_new(call):
        await call.answer("Creating inbox…")
        try:
            inbox = await rt.services.create_email()
        except Exception as e:
            await call.message.answer(f"❌ Could not create inbox: {esc(str(e)[:250])}",
                                      reply_markup=kbd([btn("⬅️ Email", "m:email")]))
            return
        await call.message.answer(
            f"📬 <b>New inbox</b>\n<code>{esc(inbox['address'])}</code>\n\n"
            f"Tap “Check inbox” to look for messages.", reply_markup=kbd([btn("⬅️ Email", "m:email")]))

    async def cb_inbox_list(call):
        rows = await db.list_inboxes(rt.bot_id, 10)
        if not rows:
            await reply(call, "📁 No saved inboxes yet.", kbd([btn("📬 Create inbox", "inbox:new")],
                                                               [btn("⬅️ Email", "m:email")]))
            await call.answer()
            return
        kbrows = [[btn(f"📬 {r['address']} #{r['id']}", f"inbox:view:{r['id']}")] for r in rows]
        kbrows.append([btn("⬅️ Email", "m:email")])
        await reply(call, "📁 <b>Recent inboxes</b>", kbd(*kbrows))
        await call.answer()

    async def show_inbox(inbox_id: int):
        inbox = await db.get_inbox_by_id(inbox_id)
        if not inbox:
            return "Inbox not found.", kbd([btn("⬅️ Email", "m:email")])
        try:
            msgs = await rt.services.list_messages(inbox)
        except Exception as e:
            return (f"📬 <code>{esc(inbox['address'])}</code>\n❌ Could not fetch messages: "
                    f"{esc(str(e)[:200])}"), kbd([btn("🔁 Retry", f"inbox:view:{inbox_id}")],
                                                 [btn("⬅️ Email", "m:email")])
        rt.msg_cache[str(inbox_id)] = [m["id"] for m in msgs]
        lines = [f"📬 <code>{esc(inbox['address'])}</code> — {len(msgs)} message(s)", ""]
        kbrows = []
        for i, m in enumerate(msgs[:10]):
            lines.append(f"{i + 1}. {esc(str(m.get('subject') or '(no subject)')[:80])} — "
                         f"{esc(str(m.get('from') or '')[:40])}")
            kbrows.append([btn(f"📩 {i + 1}. {str(m.get('subject') or '(no subject)')[:36]}",
                               f"inbox:msg:{inbox_id}:{i}")])
        if not msgs:
            lines.append("No messages yet.")
        kbrows.append([btn("🔁 Refresh inbox", f"inbox:view:{inbox_id}"), btn("⬅️ Email", "m:email")])
        return "\n".join(lines), kbd(*kbrows)

    async def cb_inbox_view(call):
        inbox_id = int(call.data.split(":")[2])
        text, kb = await show_inbox(inbox_id)
        await reply(call, text, kb)
        await call.answer()

    async def cb_inbox_msg(call):
        _, _, inbox_id, idx = call.data.split(":")
        inbox_id, idx = int(inbox_id), int(idx)
        ids = rt.msg_cache.get(str(inbox_id), [])
        if idx >= len(ids):
            await call.answer("Message list expired — refresh the inbox.", show_alert=True)
            return
        inbox = await db.get_inbox_by_id(inbox_id)
        try:
            detail = await rt.services.read_message(inbox, ids[idx])
        except Exception as e:
            await call.answer(f"Failed: {str(e)[:120]}", show_alert=True)
            return
        text = (f"📩 <b>{esc(detail.get('subject') or '(no subject)')}</b>\n"
                f"From: {esc(detail.get('from') or '')}\n\n"
                f"<b>Code: <code>{esc(detail.get('code') or '—')}</code></b>\n\n"
                f"<pre>{esc(str(detail.get('text') or '')[:3000])}</pre>")
        await call.message.answer(text, reply_markup=kbd([btn("⬅️ Inbox", f"inbox:view:{inbox_id}")]))
        await call.answer()

    # ---------------------------------------------------------- bots
    async def bots_menu():
        bots = await db.list_bots()
        lines = ["🤖 <b>Bots</b>", ""]
        kbrows = []
        for rec in bots:
            running = hub.status_of(rec["id"])
            uname = f"@{rec['username']}" if rec["username"] else f"bot #{rec['id']}"
            mark = "🟢" if running else "⚪"
            lines.append(f"{mark} {esc(uname)} · admin <code>{rec['admin_id']}</code> · #{rec['id']}")
            kbrows.append([btn(f"{mark} {uname} #{rec['id']}", f"bots:view:{rec['id']}")])
        if not bots:
            lines.append("No bots yet.")
        lines.append("\nAdd another bot with just its token + admin id.")
        kbrows.append([btn("➕ Add another bot", "bots:add")])
        kbrows.append([btn("⬅️ Menu", "m:menu")])
        return "\n".join(lines), kbd(*kbrows)

    async def cb_bots(call):
        text, kb = await bots_menu()
        await reply(call, text, kb)
        await call.answer()

    async def cb_bots_add(call, state: FSMContext):
        await state.set_state(W.bot_token)
        await reply(call, "➕ Send the <b>bot token</b> from @BotFather\n(e.g. <code>1234567:AA...</code>)\n\n"
                          "/cancel to cancel.")
        await call.answer()

    @router.message(W.bot_token)
    async def w_bot_token(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        token = (m.text or "").strip()
        username, err = await hub.validate_token(token)
        if err:
            await m.answer(f"❌ {esc(err)}\nTry again or /cancel.")
            return
        await state.update_data(token=token, username=username)
        await state.set_state(W.bot_admin)
        await m.answer(f"✅ Token OK — bot is @{esc(username)}.\n\n"
                       f"Now send the <b>admin user ID</b> (numbers only — your Telegram user id).\n"
                       f"/cancel to cancel.")

    @router.message(W.bot_admin)
    async def w_bot_admin(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        txt = (m.text or "").strip()
        if not txt.isdigit():
            await m.answer("Admin id must be a number. Try again or /cancel.")
            return
        data = await state.get_data()
        token = data.get("token")
        rec, err = await hub.add_bot(token, int(txt))
        await state.clear()
        if err:
            await m.answer(f"❌ {esc(err)}")
            return
        await m.answer(f"✅ Bot @{esc(rec.get('username') or '')} is live with admin id <code>{rec['admin_id']}</code>.\n"
                       f"Open it in Telegram and send /start.", reply_markup=kbd([btn("⬅️ Bots", "m:bots")],
                                                                                [btn("⬅️ Menu", "m:menu")]))

    async def cb_bot_view(call):
        bid = int(call.data.split(":")[2])
        rec = await db.get_bot(bid)
        if not rec:
            await call.answer("Bot not found", show_alert=True)
            return
        running = hub.status_of(bid)
        text = (f"🤖 <b>{esc('@' + rec['username'] if rec['username'] else 'bot #' + str(bid))}</b>\n"
                f"ID: {bid} · admin: <code>{rec['admin_id']}</code>\n"
                f"Status: {'🟢 running' if running else '⚪ stopped'}\n"
                f"Provider counts: captcha {sum(1 for p in await db.list_providers(bid, 'captcha'))} · "
                f"email {sum(1 for p in await db.list_providers(bid, 'email'))}")
        kb = kbd([btn("⏹ Stop" if running else "▶️ Start", f"bots:toggle:{bid}")],
                 [btn("🗑 Delete bot", f"bots:del:{bid}")],
                 [btn("⬅️ Bots", "m:bots")])
        await reply(call, text, kb)
        await call.answer()

    async def delayed_stop(bid: int):
        await asyncio.sleep(0.7)
        await hub.stop(bid)

    async def delayed_remove(bid: int):
        await asyncio.sleep(0.7)
        await hub.remove(bid)

    async def cb_bot_toggle(call):
        bid = int(call.data.split(":")[2])
        rec = await db.get_bot(bid)
        if not rec:
            await call.answer("Bot not found", show_alert=True)
            return
        if hub.status_of(bid):
            await call.answer("Stopping…")
            await call.message.answer(f"⏹ Stopping @{esc(rec.get('username') or bid)}…",
                                      reply_markup=kbd([btn("⬅️ Bots", "m:bots")]))
            asyncio.create_task(delayed_stop(bid))
        else:
            await hub.start(bid)
            await call.answer("Started")
            await call.message.answer(f"▶️ Started @{esc(rec.get('username') or bid)}.",
                                      reply_markup=kbd([btn("⬅️ Bots", "m:bots")]))

    async def cb_bot_del(call):
        bid = int(call.data.split(":")[2])
        rec = await db.get_bot(bid)
        if not rec:
            await call.answer("Bot not found", show_alert=True)
            return
        await reply(call, f"🗑 Delete bot @{esc(rec.get('username') or bid)} and all its providers?",
                    kbd([btn("✅ Yes, delete bot", f"bots:delok:{bid}")], [btn("⬅️ Keep bot", f"bots:view:{bid}")]))
        await call.answer()

    async def cb_bot_delok(call):
        bid = int(call.data.split(":")[2])
        await call.answer("Deleted")
        if bid == rt.bot_id:
            await call.message.answer("🗑 This bot is being deleted. Goodbye.")
            asyncio.create_task(delayed_remove(bid))
        else:
            await hub.remove(bid)
            text, kb = await bots_menu()
            await call.message.answer("🗑 Deleted.\n\n" + text, reply_markup=kb)

    # ---------------------------------------------------------- reply-button routing
    class _Call:
        """Reply-button tap ko purane callback jaisa interface deta hai."""

        def __init__(self, m: Message, data: str):
            self.message = m
            self.data = data
            self.from_user = m.from_user

        async def answer(self, text: str = "", show_alert: bool = False):
            if text:
                await self.message.answer(frame(text))

    async def nav_dispatch(m: Message, state: FSMContext) -> bool:
        """Button label -> action. True matlab message handle ho gaya."""
        data = BTN_MAP.get((m.text or "").strip())
        if not data:
            return False
        call = _Call(m, data)
        exact = {
            "m:menu": lambda: cb_menu(call, state),
            "m:status": lambda: cb_status(call),
            "m:captcha": lambda: cb_list(call),
            "m:email": lambda: cb_list(call),
            "m:logs": lambda: cb_logs(call),
            "m:testall": lambda: cb_testall(call),
            "m:sites": lambda: cb_sites(call),
            "m:creation": lambda: cb_creation(call),
            "m:rotation": lambda: cb_rotation(call),
            "m:settings": lambda: cb_settings(call),
            "m:proxy": lambda: cb_proxy(call),
            "m:bots": lambda: cb_bots(call),
            "m:help": lambda: cmd_help(m),
            "rot:toggle_alert": lambda: cb_rot_toggle_alert(call),
            "proxy:add": lambda: cb_proxy_add(call, state),
            "proxy:url": lambda: cb_proxy_url(call, state),
            "proxy:test": lambda: cb_proxy_test(call),
            "proxy:clean": lambda: cb_proxy_clean(call),
            "inbox:new": lambda: cb_inbox_new(call),
            "inbox:list": lambda: cb_inbox_list(call),
            "bots:add": lambda: cb_bots_add(call, state),
        }
        if data in exact:
            await exact[data]()
            return True
        prefix = [
            ("p:add:", lambda: cb_add(call)),
            ("p:new:", lambda: cb_new(call, state)),
            ("p:view:", lambda: cb_view(call)),
            ("p:toggle:", lambda: cb_toggle(call)),
            ("p:up:", lambda: cb_up(call)),
            ("p:down:", lambda: cb_down(call)),
            ("p:delok:", lambda: cb_delok(call)),
            ("p:del:", lambda: cb_del(call)),
            ("p:editcfg:", lambda: cb_editcfg(call, state)),
            ("p:edit:", lambda: cb_edit(call, state)),
            ("t:", lambda: cb_test(call)),
            ("rot:mode:", lambda: cb_rot_mode(call)),
            ("rot:set:", lambda: cb_setting(call, state)),
            ("set:", lambda: cb_setting(call, state)),
            ("proxy:list:", lambda: cb_proxy_list(call)),
            ("inbox:msg:", lambda: cb_inbox_msg(call)),
            ("inbox:view:", lambda: cb_inbox_view(call)),
            ("bots:view:", lambda: cb_bot_view(call)),
            ("bots:toggle:", lambda: cb_bot_toggle(call)),
            ("bots:delok:", lambda: cb_bot_delok(call)),
            ("bots:del:", lambda: cb_bot_del(call)),
        ]
        for pre, fn in prefix:
            if data.startswith(pre):
                await fn()
                return True
        return False

    @router.message()
    async def msg_fallback(m: Message, state: FSMContext):
        if await nav_dispatch(m, state):
            return
        await m.answer(frame("Use /start to open the panel."), reply_markup=main_kb())

    return router


def build_public_router(rt) -> Router:
    """Non-admin ke liye diagnostic router.

    Admin router IsAdmin filter se band hai; agar admin_id galat dala
    gaya ho to bot pehle bilkul chup rehta tha aur user ko wajah hi
    nahi milti thi. Ye router admin router ke BAAD lagta hai, isliye
    sirf non-admin messages yahan aate hain — bot wajah + sahi ID
    bata deta hai, panel ka koi data nahi khulta.
    """
    router = Router()

    @router.message()
    async def not_admin(m: Message):
        uid = m.from_user.id if m.from_user else "?"
        await m.answer(frame(
            "⛔ <b>Admin ID match nahi ho raha</b>\n"
            f"• {sc('tumhari telegram id')}: <code>{uid}</code>\n"
            f"• {sc('bot me saved admin id')}: <code>{rt.admin_id}</code>\n\n"
            "Web panel me is bot ki admin ID apni upar wali ID se "
            "badlo, phir /start bhejo — panel khul jayega."
        ))

    return router
