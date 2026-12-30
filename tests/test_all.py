"""End-to-end tests for adapters + manager + database using a local mock provider server."""
import asyncio
import json
import os
import tempfile

import aiohttp
import pytest

import adapters.captcha as cap_mod
cap_mod.POLL_INTERVAL = 0.01
from aiohttp import web

from adapters import (CAPTCHA_ADAPTERS, EMAIL_ADAPTERS, autodetect_captcha,
                      autodetect_email, parse_proxy_line, parse_proxy_blob, mask_proxy)
from adapters.http_tpl import ProviderError
from db import Database
from manager import ProviderManager


# ---------------------------------------------------------------- mock server
class State:
    def __init__(self):
        self.poll_calls = 0
        self.in_calls = 0


async def make_mock_server():
    st = State()
    app = web.Application()

    # ---- 2captcha style
    async def res_php(request):
        action = request.query.get("action")
        if action == "getbalance":
            return web.json_response({"status": 1, "request": "12.34"})
        if action == "get":
            st.poll_calls += 1
            if st.poll_calls < 2:
                return web.json_response({"status": 0, "request": "CAPCHA_NOT_READY"})
            return web.json_response({"status": 1, "request": "TOKEN_2CAP"})
        return web.json_response({"status": 0, "request": "ERROR_WRONG_ACTION"})

    async def in_php(request):
        st.in_calls += 1
        data = await request.post()
        if not data.get("key") or not data.get("method"):
            return web.json_response({"status": 0, "request": "ERROR_WRONG_PARAMS"})
        return web.json_response({"status": 1, "request": f"task{st.in_calls}"})

    # ---- capsolver / anticaptcha / capmonster style
    async def get_balance(request):
        d = await request.json()
        if d.get("clientKey") != "GOOD_KEY":
            return web.json_response({"errorId": 1, "errorCode": "ERROR_KEY_DENIED",
                                      "errorDescription": "bad key"})
        return web.json_response({"errorId": 0, "balance": 5.5})

    async def create_task(request):
        d = await request.json()
        if d.get("clientKey") != "GOOD_KEY":
            return web.json_response({"errorId": 1, "errorCode": "ERROR_KEY_DENIED",
                                      "errorDescription": "bad key"})
        return web.json_response({"errorId": 0, "taskId": "task-abc"})

    async def get_task_result(request):
        d = await request.json()
        st.poll_calls += 1
        if st.poll_calls < 2:
            return web.json_response({"errorId": 0, "status": "processing"})
        return web.json_response({"errorId": 0, "status": "ready",
                                  "solution": {"gRecaptchaResponse": "TOKEN_TASKAPI"}})

    # ---- mail.tm style
    async def domains(request):
        return web.json_response({"hydra:member": [{"domain": "mail.test"}]})

    async def accounts(request):
        return web.json_response({"id": "acc1", "address": "x@mail.test"}, status=201)

    async def token(request):
        return web.json_response({"token": "MAILTOKEN"})

    async def messages(request):
        return web.json_response({"hydra:member": [
            {"id": "m1", "subject": "Your code", "from": {"address": "no@reply.test"},
             "createdAt": "2026-01-01T00:00:00Z"}]})

    async def message_detail(request):
        return web.json_response({"subject": "Your code", "text": "Your verification code is 482913",
                                  "from": {"address": "no@reply.test"}})

    # ---- 1secmail style
    async def one_sec(request):
        action = request.query.get("action")
        if action == "getDomainList":
            return web.json_response(["1sec.test"])
        if action == "genRandomMailbox":
            return web.json_response(["abc123@1sec.test"])
        if action == "getMessages":
            return web.json_response([{"id": 9, "subject": "OTP", "from": "a@b.c", "date": "now"}])
        if action == "readMessage":
            return web.json_response({"subject": "OTP", "textBody": "111222 is your code",
                                      "from": "a@b.c"})
        return web.json_response([])

    # ---- generic custom endpoints
    async def g_balance(request):
        return web.json_response({"balance": 7})

    async def g_solve(request):
        return web.json_response({"id": "gs1"})

    async def g_result(request):
        st.poll_calls += 1
        if st.poll_calls < 2:
            return web.json_response({"status": "pending"})
        return web.json_response({"status": "done", "token": "TOKEN_CUSTOM"})

    async def g_inbox(request):
        return web.json_response({"email": "gen@custom.test"})

    async def g_messages(request):
        return web.json_response({"messages": [{"id": 1, "subject": "hello", "from": "z@z.z"}]})

    app.router.add_get("/res.php", res_php)
    app.router.add_post("/in.php", in_php)
    app.router.add_post("/getBalance", get_balance)
    app.router.add_post("/createTask", create_task)
    app.router.add_post("/getTaskResult", get_task_result)
    app.router.add_get("/domains", domains)
    app.router.add_post("/accounts", accounts)
    app.router.add_post("/token", token)
    app.router.add_get("/messages", messages)
    app.router.add_get("/messages/{mid}", message_detail)
    app.router.add_get("/api/v1", one_sec)
    app.router.add_get("/api/v1/", one_sec)
    app.router.add_get("/g/balance", g_balance)
    app.router.add_post("/g/solve", g_solve)
    app.router.add_get("/g/result", g_result)
    app.router.add_post("/g/inbox", g_inbox)
    app.router.add_get("/g/messages", g_messages)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


@pytest.fixture
async def srv():
    runner, base = await make_mock_server()
    yield base
    await runner.cleanup()


# ---------------------------------------------------------------- tests
def test_proxy_parsing():
    assert parse_proxy_line("1.2.3.4:8080") == "http://1.2.3.4:8080"
    assert parse_proxy_line("1.2.3.4:8080:user:pass") == "http://user:pass@1.2.3.4:8080"
    assert parse_proxy_line("user:pass@1.2.3.4:8080") == "http://user:pass@1.2.3.4:8080"
    assert parse_proxy_line("socks5://1.2.3.4:1080") == "socks5://1.2.3.4:1080"
    assert parse_proxy_line("htp://x") is None
    assert parse_proxy_line("# comment") is None
    blob = "1.1.1.1:80\n2.2.2.2:81:u:p\nsocks5://3.3.3.3:1080\n1.1.1.1:80"
    assert len(parse_proxy_blob(blob)) == 3
    assert mask_proxy("http://user:pass@1.2.3.4:80") == "http://***@1.2.3.4:80"


async def test_twocaptcha_adapter(srv):
    ad = CAPTCHA_ADAPTERS["twocaptcha"]()
    p = {"base_url": srv, "api_key": "K", "config": {}}
    async with aiohttp.ClientSession() as s:
        bal = await ad.balance(s, p)
        assert bal == 12.34
        tok = await ad.solve_recaptcha(s, p, "sitekey", "https://x.test")
        assert tok == "TOKEN_2CAP"
        img = await ad.solve_image(s, p, "aGVsbG8=")
        assert img


async def test_capsolver_adapter(srv):
    ad = CAPTCHA_ADAPTERS["capsolver"]()
    p = {"base_url": srv, "api_key": "GOOD_KEY", "config": {}}
    async with aiohttp.ClientSession() as s:
        assert await ad.balance(s, p) == 5.5
        tok = await ad.solve_recaptcha(s, p, "sitekey", "https://x.test")
        assert tok == "TOKEN_TASKAPI"
    bad = {"base_url": srv, "api_key": "BAD", "config": {}}
    async with aiohttp.ClientSession() as s:
        with pytest.raises(ProviderError):
            await ad.balance(s, bad)


async def test_autodetect(srv):
    async with aiohttp.ClientSession() as s:
        name, val = await autodetect_captcha(s, srv, "GOOD_KEY")
        assert name in ("capsolver", "anticaptcha", "capmonster")
        name2, desc = await autodetect_email(s, srv, "")
        assert name2 == "mailtm" and "1" in desc


async def test_email_mailtm(srv):
    ad = EMAIL_ADAPTERS["mailtm"]()
    p = {"base_url": srv, "api_key": "", "config": {}}
    async with aiohttp.ClientSession() as s:
        desc = await ad.test_domains(s, p)
        assert "mail.test" in desc
        inbox = await ad.create_inbox(s, p)
        assert inbox["address"].endswith("@mail.test")
        assert inbox["token"] == "MAILTOKEN"
        msgs = await ad.list_messages(s, p, inbox)
        assert msgs[0]["subject"] == "Your code"
        detail = await ad.read_message(s, p, inbox, "m1")
        assert detail["code"] == "482913"


async def test_email_onesecmail(srv):
    ad = EMAIL_ADAPTERS["onesecmail"]()
    p = {"base_url": srv + "/api/v1/", "api_key": "", "config": {}}
    async with aiohttp.ClientSession() as s:
        desc = await ad.test_domains(s, p)
        assert "1sec.test" in desc
        inbox = await ad.create_inbox(s, p)
        assert inbox["address"] == "abc123@1sec.test"
        msgs = await ad.list_messages(s, p, inbox)
        assert msgs[0]["subject"] == "OTP"
        detail = await ad.read_message(s, p, inbox, 9)
        assert detail["code"] == "111222"


async def test_custom_adapters(srv):
    cap = CAPTCHA_ADAPTERS["custom"]()
    cfg = {
        "balance": {"method": "GET", "path": "/g/balance", "value_path": "balance"},
        "solve": {"method": "POST", "path": "/g/solve", "json": {"k": "{{api_key}}"}, "id_path": "id"},
        "poll": {"method": "GET", "path": "/g/result", "params": {"id": "{{task_id}}"},
                 "token_path": "token", "status_path": "status", "done_value": "done"},
    }
    p = {"base_url": srv, "api_key": "K", "config": cfg}
    async with aiohttp.ClientSession() as s:
        assert await cap.balance(s, p) == 7
        assert await cap.solve_recaptcha(s, p, "sk", "pg") == "TOKEN_CUSTOM"

    em = EMAIL_ADAPTERS["custom"]()
    ecfg = {
        "create": {"method": "POST", "path": "/g/inbox", "json": {"key": "{{api_key}}"},
                   "address_path": "email"},
        "messages": {"method": "GET", "path": "/g/messages", "list_path": "messages"},
    }
    ep = {"base_url": srv, "api_key": "K", "config": ecfg}
    async with aiohttp.ClientSession() as s:
        inbox = await em.create_inbox(s, ep)
        assert inbox["address"] == "gen@custom.test"
        msgs = await em.list_messages(s, ep, inbox)
        assert msgs[0]["subject"] == "hello"


async def test_manager_rotation_failover_alerts(srv, tmp_path):
    db = Database(str(tmp_path / "t.db"))
    await db.init()
    bot_id = await db.add_bot("111:TEST", 42, "testbot")
    alerts = []

    async def alert_cb(text):
        alerts.append(text)

    mgr = ProviderManager(db, bot_id, alert_cb=alert_cb)
    # bad provider first (priority 10), good provider second (priority 20)
    bad_id = await db.add_provider(bot_id, "captcha", "capsolver", "bad", srv, "BAD_KEY", {})
    good_id = await db.add_provider(bot_id, "captcha", "capsolver", "good", srv, "GOOD_KEY", {})
    await db.update_provider(bad_id, priority=10)
    await db.update_provider(good_id, priority=20)

    async with aiohttp.ClientSession() as s:
        async def call(adapter, p, row):
            return await adapter.balance(s, p)

        result, row = await mgr.execute("captcha", call)
        assert result == 5.5
        assert row["id"] == good_id
        bad = await db.get_provider(bad_id)
        assert bad["status"] == "cooldown"
        assert bad["fail_count"] == 1
        assert alerts, "failure should alert the admin"

        # bad provider is now in cooldown -> candidates exclude it
        cands = await mgr.candidates("captcha")
        assert [c["id"] for c in cands] == [good_id]

        # health check
        res = await mgr.health_check_all(s)
        assert len(res) == 2
        assert any(r[1] for r in res) and any(not r[1] for r in res)

    # rotation modes
    await db.set_setting(bot_id, "rotation_mode", "round_robin")
    rows = await db.list_providers(bot_id, "captcha")
    a = await mgr.ordered("captcha", rows)
    b = await mgr.ordered("captcha", rows)
    assert [r["id"] for r in a] != [r["id"] for r in b]

    await db.close()


async def test_services_flow(srv, tmp_path):
    from services import Services
    db = Database(str(tmp_path / "t2.db"))
    await db.init()
    bot_id = await db.add_bot("222:TEST", 42, "testbot2")
    await db.add_provider(bot_id, "email", "mailtm", "m", srv, "", {})
    await db.add_provider(bot_id, "captcha", "capsolver", "c", srv, "GOOD_KEY", {})
    mgr = ProviderManager(db, bot_id)
    svc = Services(db, bot_id, mgr)

    inbox = await svc.create_email()
    assert inbox["address"].endswith("@mail.test")
    row = await db.get_inbox_by_id(inbox["id"])
    code = await svc.wait_code(row, timeout=10, poll=1)
    assert code == "482913"
    token = await svc.solve_recaptcha("https://x.test", "sitekey")
    assert token == "TOKEN_TASKAPI"
    await db.close()


async def test_arkose_adapter():
    """Arkose solver adapter: health pool + POST /solve X-API-Key, key user deta hai."""
    import json as _json

    class Resp:
        def __init__(s, status, data):
            s.status, s._d = status, data
        async def text(s):
            return _json.dumps(s._d)
        async def __aenter__(s):
            return s
        async def __aexit__(s, *a):
            return False

    class Sess:
        def __init__(s):
            s.calls = []
        def get(s, url, timeout=None):
            s.calls.append(("GET", url))
            return Resp(200, {"status": "ok", "pool_ready": 2, "pool_target": 3})
        def post(s, url, json=None, headers=None, timeout=None):
            s.calls.append(("POST", url, json, (headers or {}).get("X-API-Key")))
            return Resp(200, {"token": "TOK_ARKOSE", "status": "success"})

    ad = CAPTCHA_ADAPTERS["arkose"]()
    assert ad.default_base == "https://front-door-production-8a1345e8.up.railway.app"
    sess = Sess()
    p = {"base_url": "", "api_key": "USER_KEY", "config": {}}
    health = await ad.health(sess, p)
    assert health["pool_ready"] == 2
    tok = await ad.solve_recaptcha(sess, p, "SK", "https://x.test/register")
    assert tok == "TOK_ARKOSE"
    post = [c for c in sess.calls if c[0] == "POST"][0]
    assert post[1].endswith("/solve") and post[3] == "USER_KEY"
    assert post[2] == {"type": "turnstile", "pageurl": "https://x.test/register",
                       "sitekey": "SK", "sync": True}
    # bina key solve nahi hoga, saaf error
    try:
        await ad.solve_captcha(sess, {"base_url": "", "api_key": "", "config": {}},
                               "turnstile", "u", "k")
        raise AssertionError("bina key solve ho gaya")
    except ProviderError:
        pass


async def test_email_empty_domains_fallback_and_clean_error():
    """mail.tm domain khali de to mail.gw try ho; dono fail to saaf error, raw JSON nahi."""
    import adapters.email as em

    class Resp:
        def __init__(self, status, data):
            self.status, self._data = status, data
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def json(self, content_type=None): return self._data
        async def text(self): return json.dumps(self._data)

    class FakeSession:
        def get(self, url, **kw):
            if url.startswith("https://api.mail.tm"):
                return Resp(200, {"hydra:member": [], "hydra:totalItems": 0})
            return Resp(200, {"hydra:member": [{"domain": "gw.test"}]})
        def post(self, url, **kw):
            if url.endswith("/accounts"):
                return Resp(201, {"id": "a1"})
            return Resp(200, {"token": "GWTOKEN"})

    em._domain_cache.clear()
    ad = EMAIL_ADAPTERS["mailtm"]()
    p = {"base_url": "https://api.mail.tm", "api_key": "", "config": {}}
    inbox = await ad.create_inbox(FakeSession(), p)
    assert inbox["address"].endswith("@gw.test")
    assert inbox["meta"]["base"] == "https://api.mail.gw"
    assert inbox["password"]

    class DeadSession:
        def get(self, url, **kw):
            return Resp(200, {"hydra:member": []})
        def post(self, url, **kw):
            return Resp(500, {})

    em._domain_cache.clear()
    try:
        await ad.create_inbox(DeadSession(), p)
        assert False, "error aana chahiye tha"
    except ProviderError as e:
        assert "hydra" not in str(e) and "{" not in str(e)
        assert "dobara try" in str(e)

    # 1secmail API down ho to known domain par random email khud bane
    class DownSession:
        def get(self, url, **kw):
            raise ConnectionError("down")
    one = EMAIL_ADAPTERS["onesecmail"]()
    box = await one.create_inbox(DownSession(),
                                 {"base_url": one.default_base, "api_key": "", "config": {}})
    assert box["address"].split("@")[1] in one.known_domains
    assert box["meta"]["login"] == box["address"].split("@")[0]


async def test_email_quick_test_ssl_fallback(tmp_path):
    """Test all: mail.tm/mail.gw SSL fail ho to 1secmail fallback se pass,
    raw ssl error user ko nahi dikhega."""
    import adapters.email as em
    from db import Database
    from manager import ProviderManager

    class Resp:
        def __init__(self, status, data):
            self.status, self._data = status, data
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def json(self, content_type=None): return self._data
        async def text(self): return json.dumps(self._data)

    class SslSession:
        def get(self, url, **kw):
            if "mail.tm" in url or "mail.gw" in url:
                raise ConnectionError("Cannot connect to host api.mail.gw:443 ssl:default")
            return Resp(200, ["1secmail.com", "esiix.com"])

    em._domain_cache.clear()
    db = Database(str(tmp_path / "t.db"))
    await db.init()
    bot_id = await db.add_bot("123:TEST", 111, "testbot")
    pid = await db.add_provider(bot_id, "email", "mailtm", "Hsbs",
                                "https://api.mail.tm", "", {})
    mgr = ProviderManager(db, bot_id)
    row = await db.get_provider(pid)
    ok, msg = await mgr.quick_test(row, SslSession())
    assert ok, msg
    assert "fallback" in msg and "ssl" not in msg.lower()
    await db.close()
