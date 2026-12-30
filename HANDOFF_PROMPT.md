# HANDOFF PROMPT — paste this to the next AI to continue this project

You are continuing a working project called **Provider Manager Bot** (folder
`zaka-provider-manager/`). The previous session built it and all 10 tests pass
(`python -m pytest -q`). Read this file, then read `README.md`, then continue.

## What the user wants (original request, Hinglish)

> Poora ready-to-use script dedo. Push karke deploy turant ho jaaye aur URL mile
> jispar main Telegram bot token + admin user id daalun, uske baad bot chalu ho
> jaaye. Phir admin panel se captcha solver ka base URL + API key daalun, proxies
> button se proxies daalun, email ka API key + base URL daalun. Daalne ke baad
> khud testing kare — multiple types ka testing (kyunki har provider ke endpoints
> alag hote hain), captcha ke liye bhi wahi. Multiple providers rakh saku, rotating
> par laga saku, fail hone par admin id par alert jaaye. Emails bhi aise hi handle
> ho jaaye. Doosra bot bhi yahin se live ho sake — sirf bot token + admin id daal
> ke. Aur poore project ka zip bana ke dena, usme ye prompt likh dena taaki koi
> aur AI isi se aage kaam complete kar sake.

## Current state (DONE)

- Python 3.10+ project, deps in `requirements.txt`:
  `aiogram>=3.13`, `aiohttp`, `aiosqlite`, `fastapi`, `uvicorn`, `pillow`.
- Entry `main.py`: starts FastAPI onboarding panel on `WEB_PORT` (default 8080)
  plus every enabled bot from SQLite (`data/manager.db`).
- Web panel (`web/app.py` + `web/index.html`):
  - `GET /` — page with "Bot token + Admin user ID → Start bot"
  - `POST /api/bots`, `GET /api/bots`, `POST /api/bots/{id}/start|stop`, `DELETE /api/bots/{id}`
  - validates token via Telegram `getMe` before saving
- Multi-bot: `runtime.py` → `BotRuntime` (one aiogram Bot+Dispatcher per row) + `BotHub`.
  Adding another bot from inside the bot: `🤖 Bots → ➕ Add another bot` (token → admin id).
- Admin panel (`bot_app/handlers.py`, aiogram v3 FSM + inline callbacks):
  - 📊 Status, 🧩 Captcha, 📧 Email, 🌐 Proxies, 🔄 Rotation, 🧪 Test all,
    🤖 Bots, ⚙️ Settings, 📜 Logs
  - Provider add wizard: type → adapter (auto / twocaptcha / capsolver /
    anticaptcha / capmonster / custom) → name → base URL → API key →
    saves → runs full self-test battery (balance + reCAPTCHA v2 solve for captcha;
    domains + create inbox for email) → also manual buttons (balance, reCAPTCHA,
    image captcha generated locally, domains, create inbox, full test)
  - Email: 📬 Create inbox / 📁 My inboxes → message list → message view with
    extracted 4-8 digit OTP code (`adapters/email.py: extract_code`)
  - Proxies: paste lines (`host:port`, `host:port:user:pass`, `user:pass@host:port`,
    `socks5://...`), import from URL, test all, remove dead (fail>=3 & success==0),
    paginated list
  - Rotation: priority / round_robin / random / least_fail; cooldown seconds;
    max_retries; alert_on_fail toggle; alert_cooldown; health_interval
  - Failure alerts go to that bot's admin id via `ProviderManager.alert()`
- `manager.py`: ProviderManager — rotation ordering, `execute()` failover,
  `record_success/record_fail` (cooldown + alert), `quick_test`, `test_recaptcha`,
  `test_image`, `test_email_inbox`, `test_all_proxies`, `health_check_all`.
- `services.py`: `Services` facade — `solve_recaptcha(pageurl, sitekey)`,
  `create_email()`, `list_messages(inbox)`, `read_message(inbox, msg_id)`,
  `wait_code(inbox, timeout)`, `pick_proxy()`.
- Adapters (`adapters/`): captcha (twocaptcha-style in.php/res.php,
  createTask/getTaskResult for capsolver+anticaptcha+capmonster, custom JSON HTTP,
  auto-detect via balance endpoint), email (mail.tm/mail.gw hydra JSON, 1secmail,
  custom JSON HTTP, auto-detect), proxy parsing/test.
- Tests: `python -m pytest -q` → 10 passed (mock aiohttp provider server).

## Files

```
main.py  config.py  db.py  manager.py  services.py  runtime.py
adapters/{__init__,http_tpl,captcha,email,proxy}.py
bot_app/handlers.py
web/{app.py,index.html}
tests/{test_all.py,test_web.py}
examples/use_services.py
requirements.txt  .env.example  run.sh  README.md  HANDOFF_PROMPT.md  pytest.ini
```

## NOT done yet / next steps (in priority order)

1. **Real-world verification of the admin bot UI** — we could not run a real bot
   (no token in the sandbox). Start `python main.py`, open the web panel, add a
   real test bot token + admin id, then smoke-test in Telegram: /start → add a
   captcha provider with a real key → confirm self-tests work and alerts arrive.
2. **Deployment** — the user asked "push + deploy → get a URL". The platform's
   deploy scripts only host websites/PocketBase and single-token bots without a
   web panel; this project runs on the user's own server: `python main.py` then
   open `http://<server-ip>:8080`. If the user provides a server IP + login,
   deploy there (install deps, run in systemd/tmux, open WEB_PORT in firewall /
   reverse proxy). If the user prefers the platform bot-host, note the web panel
   is not available there: use `BOT_TOKEN`/`ADMIN_ID` env instead
   (`WEB_PORT=0 python main.py`).
3. **Optional polish** (only if asked):
   - more captcha adapters (e.g. deathbycaptcha, 2captcha-like services with
     different paths) — add a class to `adapters/captcha.py` and register it in
     `CAPTCHA_ADAPTERS`; autodetect list `AUTODETECT_CAPTCHA_ORDER`
   - per-bot "default export" config (export/import provider configs JSON)
   - webhook mode for bots (currently polling only)
   - admin panel `🤖 Bots → view` could also show last-error summary

## Conventions / invariants

- Keep Python (existing project language). Do not rewrite in another language.
- All provider calls must go through `ProviderManager` so rotation/cooldown/alerts work.
- Never log full API keys to chat; `mask_key()` masks them in the UI.
- Settings are per-bot rows in `settings` table (`config.DEFAULT_SETTINGS` holds defaults).
- Callback data format: `m:*` menu, `p:*` provider, `t:*` test, `rot:*`, `set:*`,
  `proxy:*`, `inbox:*`, `bots:*` — all handled in `bot_app/handlers.py`.
- After any change run `python -m pytest -q` (must stay green) and re-zip the folder.
- User speaks Hinglish; keep UI text in simple English (current state) unless asked.
