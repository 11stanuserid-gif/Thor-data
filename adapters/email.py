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
_MAIL_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36",
    "Accept": "application/ld+json, application/json",
}
# Ek service domain khali de / down ho to dusri khud try hogi —
# user ko provider/domain ka jhanjhat nahi, script khud sambhalega.
_MAILTM_BASES = ["https://api.mail.tm", "https://api.mail.gw"]
_domain_cache: dict = {}   # base -> last good domain list (known-domain fallback)


class MailTmAdapter(EmailAdapter):
    adapter = "mailtm"
    label = "mail.tm / mail.gw API (no key needed)"
    default_base = "https://api.mail.tm"

    def _bases(self, p):
        first = (p.get("base_url") or self.default_base).rstrip("/")
        out = [first]
        # Sirf asal mail.tm/mail.gw par hi dusri service fallback hai;
        # custom/test base par wahi ek try hoga.
        if first in _MAILTM_BASES:
            out += [b for b in _MAILTM_BASES if b != first]
        return out

    async def _domains(self, session, base):
        async with session.get(base + "/domains", headers=_MAIL_HEADERS,
                               timeout=20) as r:
            if r.status != 200:
                raise ProviderError(f"domain service HTTP {r.status}")
            d = await read_json(r, "domains")
        items = d.get("hydra:member") if isinstance(d, dict) else d
        domains = [it.get("domain") for it in (items or [])
                   if isinstance(it, dict) and it.get("domain")]
        if domains:
            _domain_cache[base] = domains
            return domains
        # Domain list khali aayi — pehle mili hui known domains se kaam chalao.
        if _domain_cache.get(base):
            return _domain_cache[base]
        raise ProviderError("domain list khali aayi")

    async def test_domains(self, session, p) -> str:
        last = ""
        for base in self._bases(p):
            try:
                domains = await self._domains(session, base)
                return f"{len(domains)} domains, e.g. {domains[0]} ({base})"
            except Exception as e:
                last = str(e)
        raise ProviderError(
            "Email service abhi domain nahi de raha — thodi der baad "
            f"dobara try karo. ({last})" if last else
            "Email service abhi domain nahi de raha — thodi der baad dobara try karo.")

    async def _create_on(self, session, base) -> dict:
        domains = await self._domains(session, base)
        # Random username + password script khud banata hai.
        address = f"{_rand(10)}@{random.choice(domains)}"
        password = _rand(14)
        async with session.post(base + "/accounts", headers=_MAIL_HEADERS,
                                json={"address": address, "password": password},
                                timeout=20) as r:
            if r.status not in (200, 201):
                raise ProviderError(f"inbox create HTTP {r.status}")
        async with session.post(base + "/token", headers=_MAIL_HEADERS,
                                json={"address": address, "password": password},
                                timeout=20) as r:
            d = await read_json(r, "token")
        token = d.get("token") or d.get("id")
        if not token:
            raise ProviderError("inbox token nahi mila")
        return {"address": address, "password": password, "token": token,
                "meta": {"base": base}}

    async def create_inbox(self, session, p) -> dict:
        last = ""
        for base in self._bases(p):
            try:
                return await self._create_on(session, base)
            except Exception as e:
                last = str(e)
        raise ProviderError(
            "Random email abhi nahi ban paya — email service down lag raha "
            f"hai, thodi der baad dobara try karo. ({last})" if last else
            "Random email abhi nahi ban paya — thodi der baad dobara try karo.")

    def _inbox_base(self, p, inbox):
        # Inbox jis service par bana tha, messages bhi wahi se padho —
        # warna mail.gw wala inbox mail.tm par khali dikhega.
        meta = _inbox_meta(inbox)
        return (meta.get("base") or inbox.get("_base")
                or p.get("base_url") or self.default_base).rstrip("/")

    async def list_messages(self, session, p, inbox) -> list:
        base = self._inbox_base(p, inbox)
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
        base = self._inbox_base(p, inbox)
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
    # 1secmail par registration nahi hota — known domain par random
    # username hi inbox hai, isliye API down ho tab bhi email ban jata hai.
    known_domains = ["1secmail.com", "1secmail.org", "1secmail.net",
                     "wwjmp.com", "esiix.com", "xojxe.com", "yoggm.com"]

    def _base(self, p, inbox=None):
        meta = _inbox_meta(inbox) if inbox else {}
        return (meta.get("base") or p.get("base_url")
                or self.default_base).rstrip("/")

    async def test_domains(self, session, p) -> str:
        base = self._base(p)
        try:
            async with session.get(base, params={"action": "getDomainList"},
                                   headers=_MAIL_HEADERS, timeout=20) as r:
                d = await read_json(r, "domains")
        except Exception:
            d = None
        if isinstance(d, list) and d:
            return f"{len(d)} domains, e.g. {d[0]}"
        if base == self.default_base.rstrip("/"):
            return (f"{len(self.known_domains)} known domains, "
                    f"e.g. {self.known_domains[0]} (fallback)")
        raise ProviderError(
            "Email service abhi domain nahi de raha — thodi der baad dobara try karo.")

    async def create_inbox(self, session, p) -> dict:
        base = self._base(p)
        addr = ""
        try:
            async with session.get(base, params={"action": "genRandomMailbox", "count": 1},
                                   headers=_MAIL_HEADERS, timeout=20) as r:
                d = await read_json(r, "genRandomMailbox")
            if isinstance(d, list) and d:
                addr = str(d[0])
            elif isinstance(d, dict) and d.get("email"):
                addr = str(d["email"])
        except Exception:
            addr = ""
        if "@" not in addr:
            if base != self.default_base.rstrip("/"):
                raise ProviderError(
                    "Random email abhi nahi ban paya — thodi der baad dobara try karo.")
            # API jawab na de to khud random username + known domain.
            addr = f"{_rand(10)}@{random.choice(self.known_domains)}"
        login, _, domain = addr.partition("@")
        return {"address": addr, "password": "", "token": "",
                "meta": {"login": login, "domain": domain, "base": base}}

    async def list_messages(self, session, p, inbox) -> list:
        meta = _inbox_meta(inbox)
        base = self._base(p, inbox)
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
        base = self._base(p, inbox)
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
            raise ProviderError("Email service abhi domain nahi de raha — thodi der baad dobara try karo.")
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
            raise ProviderError("Random email abhi nahi ban paya — thodi der baad dobara try karo.")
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
