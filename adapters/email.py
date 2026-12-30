"""Email (disposable inbox) adapters.

Every adapter normalises to:
    await test_domains(session, p) -> str               (short human description)
    await create_inbox(session, p) -> dict              {address, password, token, meta}
    await list_messages(session, p, inbox) -> list[dict]   [{id, subject, from, date}]
    await read_message(session, p, inbox, msg_id) -> dict  {subject, from, text, code}

`p` = {"base_url", "api_key", "config"}; `inbox` = row dict from DB (meta is JSON string).
"""
import asyncio
import json
import random
import re
import string
import time

from .http_tpl import ProviderError, http_call, lookup, read_json

CODE_RE = re.compile(r"(?<![0-9])(\d{4,8})(?![0-9])")


def extract_code(text: str) -> str:
    if not text:
        return ""
    m = CODE_RE.search(text)
    return m.group(1) if m else ""


def _rand(n=10):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def _inbox_meta(inbox) -> dict:
    meta = inbox.get("meta") or "{}"
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except Exception:
            meta = {}
    return meta


class EmailAdapter:
    adapter = "base"
    label = "Base"
    kind = "email"
    default_base = ""
    needs_key = False

    async def test_domains(self, session, p) -> str:
        raise ProviderError("not supported")

    async def create_inbox(self, session, p) -> dict:
        raise ProviderError("not supported")

    async def list_messages(self, session, p, inbox) -> list:
        raise ProviderError("not supported")

    async def read_message(self, session, p, inbox, msg_id) -> dict:
        raise ProviderError("not supported")


# ---------------------------------------------------------------- mail.tm / mail.gw
class MailTmAdapter(EmailAdapter):
    adapter = "mailtm"
    label = "mail.tm / mail.gw API (no key needed)"
    default_base = "https://api.mail.tm"

    async def _domains(self, session, base):
        async with session.get(base + "/domains", timeout=20) as r:
            d = await read_json(r, "domains")
        items = d.get("hydra:member") if isinstance(d, dict) else d
        if not items:
            raise ProviderError(f"no domains returned: {str(d)[:200]}")
        return [it.get("domain") for it in items if it.get("domain")]

    async def test_domains(self, session, p) -> str:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        try:
            domains = await self._domains(session, base)
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"domains request failed: {e}")
        return f"{len(domains)} domains, e.g. {domains[0]}"

    async def create_inbox(self, session, p) -> dict:
        base = (p.get("base_url") or self.default_base).rstrip("/")
        domains = await self._domains(session, base)
        address = f"{_rand(10)}@{random.choice(domains)}"
        password = _rand(14)
        async with session.post(base + "/accounts",
                                json={"address": address, "password": password},
                                timeout=20) as r:
            if r.status not in (200, 201):
                body = await r.text()
                raise ProviderError(f"create account HTTP {r.status}: {body[:200]}")
        async with session.post(base + "/token",
                                json={"address": address, "password": password},
                                timeout=20) as r:
            d = await read_json(r, "token")
        token = d.get("token") or d.get("id")
        if not token:
            raise ProviderError(f"no token in response: {str(d)[:200]}")
        return {"address": address, "password": password, "token": token, "meta": {"base": base}}

    async def list_messages(self, session, p, inbox) -> list:
        base = (p.get("base_url") or inbox.get("_base") or self.default_base).rstrip("/")
        token = inbox.get("token") or ""
        headers = {"Authorization": f"Bearer {token}"}
        async with session.get(base + "/messages", headers=headers, timeout=20) as r:
            d = await read_json(r, "messages")
        items = d.get("hydra:member") if isinstance(d, dict) else d
        out = []
        for it in items or []:
            out.append({
                "id": it.get("id"),
                "subject": it.get("subject") or "",
                "from": (it.get("from") or {}).get("address", ""),
                "date": it.get("createdAt", ""),
            })
        return out

    async def read_message(self, session, p, inbox, msg_id) -> dict:
        base = (p.get("base_url") or inbox.get("_base") or self.default_base).rstrip("/")
        headers = {"Authorization": f"Bearer {inbox.get('token') or ''}"}
        async with session.get(f"{base}/messages/{msg_id}", headers=headers, timeout=20) as r:
            d = await read_json(r, "message")
        text = d.get("text") or ""
        html = ""
        for part in d.get("html") or []:
            html += part if isinstance(part, str) else ""
        if not text and html:
            text = re.sub(r"<[^>]+>", " ", html)
        subject = d.get("subject") or ""
        body = text or html
        return {"subject": subject, "from": (d.get("from") or {}).get("address", ""),
                "text": body[:4000], "code": extract_code(subject + "\n" + body)}


# ---------------------------------------------------------------- 1secmail
class OneSecMailAdapter(EmailAdapter):
    adapter = "onesecmail"
    label = "1secmail.com API (no key needed)"
    default_base = "https://www.1secmail.com/api/v1/"

    def _base(self, p):
        return (p.get("base_url") or self.default_base).rstrip("/")

    async def test_domains(self, session, p) -> str:
        base = self._base(p)
        try:
            async with session.get(base, params={"action": "getDomainList"}, timeout=20) as r:
                d = await read_json(r, "domains")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"domains request failed: {e}")
        if not isinstance(d, list) or not d:
            raise ProviderError(f"no domains returned: {str(d)[:200]}")
        return f"{len(d)} domains, e.g. {d[0]}"

    async def create_inbox(self, session, p) -> dict:
        base = self._base(p)
        try:
            async with session.get(base, params={"action": "genRandomMailbox", "count": 1},
                                   timeout=20) as r:
                d = await read_json(r, "genRandomMailbox")
        except ProviderError:
            raise
        except Exception as e:
            raise ProviderError(f"mailbox request failed: {e}")
        if isinstance(d, list) and d:
            addr = str(d[0])
        elif isinstance(d, dict) and d.get("email"):
            addr = str(d["email"])
        else:
            raise ProviderError(f"unexpected mailbox response: {str(d)[:200]}")
        login, _, domain = addr.partition("@")
        return {"address": addr, "password": "", "token": "",
                "meta": {"login": login, "domain": domain}}

    async def list_messages(self, session, p, inbox) -> list:
        meta = _inbox_meta(inbox)
        base = self._base(p)
        params = {"action": "getMessages", "login": meta.get("login", ""),
                  "domain": meta.get("domain", "")}
        async with session.get(base, params=params, timeout=20) as r:
            d = await read_json(r, "messages")
        out = []
        for it in d or []:
            out.append({"id": it.get("id"), "subject": it.get("subject") or "",
                        "from": it.get("from") or "", "date": it.get("date") or ""})
        return out

    async def read_message(self, session, p, inbox, msg_id) -> dict:
        meta = _inbox_meta(inbox)
        base = self._base(p)
        params = {"action": "readMessage", "login": meta.get("login", ""),
                  "domain": meta.get("domain", ""), "id": msg_id}
        async with session.get(base, params=params, timeout=20) as r:
            d = await read_json(r, "message")
        text = d.get("textBody") or ""
        html = "\n".join(d.get("htmlBody") or []) if isinstance(d.get("htmlBody"), list) else (d.get("htmlBody") or "")
        subject = d.get("subject") or ""
        body = text or re.sub(r"<[^>]+>", " ", html)
        return {"subject": subject, "from": d.get("from") or "",
                "text": body[:4000], "code": extract_code(subject + "\n" + body)}


# ---------------------------------------------------------------- generic configurable
DEFAULT_CUSTOM_EMAIL_CONFIG = {
    "domains": {"method": "GET", "path": "/domains", "params": {"key": "{{api_key}}"},
                "list_path": "domains"},
    "create": {"method": "POST", "path": "/inbox", "json": {"key": "{{api_key}}"},
               "address_path": "address", "token_path": "token", "password_path": "password"},
    "messages": {"method": "GET", "path": "/messages",
                 "params": {"key": "{{api_key}}", "address": "{{address}}"},
                 "list_path": "messages", "id_path": "id", "subject_path": "subject",
                 "from_path": "from", "date_path": "date"},
    "read": {"method": "GET", "path": "/message",
             "params": {"key": "{{api_key}}", "address": "{{address}}", "id": "{{msg_id}}"},
             "text_path": "text", "subject_path": "subject", "from_path": "from"},
}

CUSTOM_EMAIL_HELP = """Custom email JSON — paste a JSON like:

{
  "domains": {"method":"GET","path":"/domains","params":{"key":"{{api_key}}"},"list_path":"domains"},
  "create": {"method":"POST","path":"/inbox","json":{"key":"{{api_key}}"},"address_path":"address"},
  "messages": {"method":"GET","path":"/messages","params":{"key":"{{api_key}}","address":"{{address}}"},"list_path":"messages"},
  "read": {"method":"GET","path":"/message","params":{"key":"{{api_key}}","address":"{{address}}","id":"{{msg_id}}"},"text_path":"text"}
}

Placeholders: {{api_key}} {{address}} {{msg_id}}
Send /skip to create with the default template."""


class CustomEmailAdapter(EmailAdapter):
    adapter = "custom"
    label = "Custom HTTP (your own JSON config)"
    default_base = ""

    def _cfg(self, p):
        cfg = p.get("config") or {}
        return cfg if cfg else DEFAULT_CUSTOM_EMAIL_CONFIG

    async def test_domains(self, session, p) -> str:
        cfg = self._cfg(p).get("domains")
        if not cfg:
            raise ProviderError("custom config has no 'domains' block")
        d = await http_call(session, p.get("base_url", ""), cfg,
                            {"api_key": p.get("api_key", "")})
        items = lookup(d, cfg.get("list_path", "domains"))
        if not items:
            raise ProviderError(f"no domains returned: {str(d)[:200]}")
        first = items[0]
        if isinstance(first, dict):
            first = first.get("domain") or first.get("name") or str(first)
        return f"{len(items)} domains, e.g. {first}"

    async def create_inbox(self, session, p) -> dict:
        cfg = self._cfg(p).get("create")
        if not cfg:
            raise ProviderError("custom config has no 'create' block")
        d = await http_call(session, p.get("base_url", ""), cfg,
                            {"api_key": p.get("api_key", "")})
        address = lookup(d, cfg.get("address_path", "address"))
        if not address:
            raise ProviderError(f"no address in response: {str(d)[:200]}")
        return {
            "address": str(address),
            "password": str(lookup(d, cfg.get("password_path", "password"), "") or ""),
            "token": str(lookup(d, cfg.get("token_path", "token"), "") or ""),
            "meta": {},
        }

    async def list_messages(self, session, p, inbox) -> list:
        cfg = self._cfg(p).get("messages")
        if not cfg:
            raise ProviderError("custom config has no 'messages' block")
        d = await http_call(session, p.get("base_url", ""), cfg,
                            {"api_key": p.get("api_key", ""), "address": inbox.get("address", "")})
        items = lookup(d, cfg.get("list_path", "messages")) or []
        out = []
        for it in items:
            out.append({
                "id": lookup(it, cfg.get("id_path", "id")),
                "subject": str(lookup(it, cfg.get("subject_path", "subject"), "") or ""),
                "from": str(lookup(it, cfg.get("from_path", "from"), "") or ""),
                "date": str(lookup(it, cfg.get("date_path", "date"), "") or ""),
            })
        return out

    async def read_message(self, session, p, inbox, msg_id) -> dict:
        cfg = self._cfg(p).get("read")
        if not cfg:
            raise ProviderError("custom config has no 'read' block")
        d = await http_call(session, p.get("base_url", ""), cfg,
                            {"api_key": p.get("api_key", ""),
                             "address": inbox.get("address", ""), "msg_id": msg_id})
        text = str(lookup(d, cfg.get("text_path", "text"), "") or "")
        subject = str(lookup(d, cfg.get("subject_path", "subject"), "") or "")
        return {"subject": subject, "from": str(lookup(d, cfg.get("from_path", "from"), "") or ""),
                "text": text[:4000], "code": extract_code(subject + "\n" + text)}


EMAIL_ADAPTERS = {
    a.adapter: a for a in (MailTmAdapter, OneSecMailAdapter, CustomEmailAdapter)
}

AUTODETECT_EMAIL_ORDER = ["mailtm", "onesecmail"]


async def autodetect_email(session, base_url: str, api_key: str = ""):
    errors = []
    for name in AUTODETECT_EMAIL_ORDER:
        ad = EMAIL_ADAPTERS[name]()
        p = {"base_url": base_url, "api_key": api_key, "config": {}}
        try:
            desc = await ad.test_domains(session, p)
            return name, desc
        except Exception as e:
            errors.append(f"{name}: {str(e)[:120]}")
    raise ProviderError("auto-detect failed -> " + " | ".join(errors))
