# Provider Manager Bot

A single Python project that gives you a Telegram bot to manage **captcha solvers**,
**email providers** and **proxies** — with rotation, automatic failover, self-tests
and admin alerts. One process can run **many bots** (each with only a bot token +
admin user id).

---

## 1. Quick start

```bash
cd zaka-provider-manager
pip install -r requirements.txt
python main.py
```

You'll see:

```
🌐 Web setup panel: http://0.0.0.0:8080
```

Open that URL in your browser, paste:

1. **Telegram bot token** (from @BotFather)
2. **Admin user ID** (your numeric Telegram id — message @userinfobot to get it)

→ press **Start bot**. The bot starts polling immediately. Then open your bot in
Telegram and send `/start`.

> Prefer no web panel? Put `BOT_TOKEN=...` and `ADMIN_ID=...` in the environment,
> or copy `.env.example` to `bot.env` next to `main.py` and fill it in — the bot
> starts directly. `WEB_PORT=0 python main.py` disables the web panel entirely.

Mode options (environment variables):

| variable       | default   | meaning                                        |
|----------------|-----------|------------------------------------------------|
| `WEB_HOST`     | `0.0.0.0` | web panel bind address                         |
| `WEB_PORT`     | `8080`    | web panel port (`0` = off)                     |
| `WEB_PASSWORD` | *(empty)* | optional password for the web panel            |
| `DATA_DIR`     | `./data`  | where `manager.db` (SQLite) lives              |
| `BOT_TOKEN`    |           | optional quick-start single bot                |
| `ADMIN_ID`     |           | admin id for the quick-start bot               |

---

## 2. What the bot does

Send `/start` to the bot — you get an inline button menu:

| Menu          | What's inside                                                                 |
|---------------|--------------------------------------------------------------------------------|
| 📊 Status     | providers counts, active/cooldown, proxy health, current rotation mode        |
| 🧩 Captcha    | add / edit / enable / test / delete captcha provider                          |
| 📧 Email      | add / edit / test / delete email provider + create inboxes + read OTP codes   |
| 🌐 Proxies    | paste proxies, import a list URL, test all, remove dead, paginated list        |
| 🔄 Rotation   | priority / round-robin / random / least-fail, cooldown, retries, alert toggle  |
| 🧪 Test all   | quick-test every enabled provider                                              |
| 🤖 Bots       | add another bot (token + admin id), start/stop/delete                          |
| ⚙️ Settings   | HTTP timeout, test sitekey/pageurl, proxy test URL                            |
| 📜 Logs       | recent provider errors                                                         |

### Adding a captcha provider

`🧩 Captcha → ➕ Add captcha` → pick adapter (or **✨ Auto-detect**) → send name →
send base URL (or `/skip` for the default) → send API key.

After saving, the bot **self-tests automatically**:

1. `balance` check
2. `reCAPTCHA v2` solve (using a test sitekey — you can change it in ⚙️ Settings)
3. `🧪 Image` button = solves a freshly generated image captcha

Built-in adapters:

| adapter     | default base                        |
|-------------|-------------------------------------|
| `twocaptcha`| `https://2captcha.com` (in.php + res.php style, also RuCaptcha) |
| `capsolver` | `https://api.capsolver.com`         |
| `anticaptcha` | `https://api.anti-captcha.com`    |
| `capmonster`| `https://api.capmonster.cloud`      |
| `custom`    | any HTTP JSON API (JSON config — see below) |
| `auto`      | probes every adapter's balance endpoint and picks the one that works |

### Adding an email provider

`📧 Email → ➕ Add email` → adapter (auto-detected or explicit) → name → base URL →
API key (`/skip` when the provider needs none).

Adapters: `mailtm` (works for **mail.tm** and **mail.gw**), `onesecmail`,
`custom`, `auto`.

Self-tests after saving: `domains` + `create inbox`.

Buttons on the Email page:
- **📬 Create inbox** — creates a real inbox through the rotating email pool
- **📁 My inboxes** — lists recent inboxes → tap one → message list → tap a message → shows text + extracted OTP code

### Adding proxies

`🌐 Proxies → ➕ Add proxies` — paste lines in any of these formats:

```
1.2.3.4:8080
1.2.3.4:8080:user:pass
user:pass@1.2.3.4:8080
socks5://user:pass@1.2.3.4:1080
```

or **🔗 Import URL** to fetch a plain-text proxy list. Added proxies are tested
immediately; `🧪 Test all` re-tests, `🧹 Remove dead` deletes those with 3+ fails
and zero successes.

### Rotation / failover / alerts

- Modes: `priority` (lowest priority number first), `round_robin`, `random`, `least_fail`.
- When a provider errors: it is put in **cooldown** (default 60s) and the next
  provider is tried automatically (up to `max_retries`, default 2).
- The admin (the admin id of that bot) gets a message: `⚠️ Provider failed ...`.
  Repeat alerts for the same provider are throttled (`alert_cooldown`, default 300s).
- Background health check runs every `health_interval` seconds (default 1800, 0 = off).
- `⬆️/⬇️` buttons on a provider change its priority by ±10.

### Multiple bots

`🤖 Bots → ➕ Add another bot` → send token → send admin id → done.
It starts polling instantly and has its own separate providers/settings/proxies
(stored in the same SQLite DB, separated by `bot_id`).
You can also remove/stop/start bots there.

---

## 3. Custom HTTP providers (any provider, no code changes)

If a provider isn't in the list, pick **Custom HTTP** and send a JSON config.
`{{api_key}}`, `{{sitekey}}`, `{{pageurl}}`, `{{task_id}}`, `{{address}}`,
`{{msg_id}}` are placeholders. Dot paths (`data.0.token`) are supported.

**Captcha:**

```json
{
  "balance": {"method": "GET", "path": "/balance",
              "params": {"key": "{{api_key}}"}, "value_path": "balance"},
  "solve":   {"method": "POST", "path": "/solve",
              "json": {"key": "{{api_key}}", "sitekey": "{{sitekey}}", "pageurl": "{{pageurl}}"},
              "id_path": "id"},
  "poll":    {"method": "GET", "path": "/result",
              "params": {"key": "{{api_key}}", "id": "{{task_id}}"},
              "token_path": "token", "status_path": "status", "done_value": "done",
              "error_path": "error"}
}
```

**Email:**

```json
{
  "domains":  {"method": "GET", "path": "/domains",
               "params": {"key": "{{api_key}}"}, "list_path": "domains"},
  "create":   {"method": "POST", "path": "/inbox", "json": {"key": "{{api_key}}"},
               "address_path": "address", "token_path": "token"},
  "messages": {"method": "GET", "path": "/messages",
               "params": {"key": "{{api_key}}", "address": "{{address}}"},
               "list_path": "messages"},
  "read":     {"method": "GET", "path": "/message",
               "params": {"key": "{{api_key}}", "address": "{{address}}", "id": "{{msg_id}}"},
               "text_path": "text"}
}
```

You can edit the JSON later with the **⚙️ Edit JSON config** button on the provider page.

---

## 4. Using the services from your own code

```python
from services import Services

svc = Services(db, bot_id, provider_manager)

token = await svc.solve_recaptcha(pageurl="https://site.test/login", sitekey="6Le...")
inbox = await svc.create_email()
row = await db.get_inbox_by_id(inbox["id"])
code = await svc.wait_code(row, timeout=120)     # extracts a 4-8 digit OTP
proxy = await svc.pick_proxy()                    # from the rotating proxy pool
```

Everything goes through `ProviderManager.execute()` so you automatically get
rotation, failover, cooldowns and admin alerts.

See `examples/use_services.py`.

---

## 5. Project map

```
main.py                 entry point — web panel + starts all bots
config.py               env settings, DB path, default per-bot settings
db.py                   aiosqlite storage (bots / providers / proxies / settings / logs / inboxes)
manager.py              ProviderManager: rotation, failover, cooldown, alerts, health, proxy pool
services.py             high-level facade: solve_recaptcha / create_email / wait_code / pick_proxy
runtime.py              BotRuntime (aiogram Bot+Dispatcher per bot) + BotHub (all bots)
adapters/
  http_tpl.py           {{placeholder}} rendering + dot path lookup + http_call
  captcha.py            2captcha, capsolver, anticaptcha, capmonster, custom, autodetect
  email.py              mailtm (mail.tm/mail.gw), onesecmail, custom, autodetect, OTP extractor
  proxy.py              proxy line parsing, masking, connectivity test
bot_app/handlers.py     the entire Telegram admin panel (aiogram v3 FSM)
web/app.py              FastAPI setup panel API
web/index.html          the onboarding page (token + admin id → start bot)
tests/                  pytest (mock provider server, 10 tests)
```

---

## 6. Run it 24/7 on a VPS

```bash
# systemd example
[Unit]
Description=Provider Manager Bot
After=network.target

[Service]
WorkingDirectory=/opt/zaka-provider-manager
ExecStart=/usr/bin/python3 main.py
Restart=always
Environment=WEB_PORT=8080
Environment=WEB_PASSWORD=change-me

[Install]
WantedBy=multi-user.target
```

Or simply keep `python main.py` running in `tmux`/`screen`.

---

## 7. Tests

```bash
python -m pytest -q
```

10 tests cover: all captcha adapters, email adapters (mail.tm, 1secmail, custom),
autodetect, proxy parsing, rotation/failover/cooldown/alerts, services flow and
the web API.
