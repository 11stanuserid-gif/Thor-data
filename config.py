"""Global configuration for the Provider Manager Bot."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv():
    """Tiny .env / bot.env loader (no external dependency)."""
    for name in ("bot.env", ".env"):
        p = BASE_DIR / name
        if not p.exists():
            continue
        try:
            for raw in p.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip().strip('"').strip("'")
                if k and k not in os.environ:
                    os.environ[k] = v
        except Exception:
            pass


_load_dotenv()

DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = os.getenv("DB_PATH", str(DATA_DIR / "manager.db"))

# Web onboarding panel (the page where you paste bot token + admin id)
WEB_HOST = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT = int(os.getenv("WEB_PORT", "8080"))
# Optional simple password for the web panel (empty = open, safe when bound locally)
WEB_PASSWORD = os.getenv("WEB_PASSWORD", "")

# Optional quick-start single bot (used if you don't want to use the web panel)
ENV_BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ENV_ADMIN_ID = os.getenv("ADMIN_ID", "").strip()

# Defaults (per-bot, overridable from the admin panel)
DEFAULT_SETTINGS = {
    "rotation_mode": "priority",      # priority | round_robin | random | least_fail
    "cooldown_seconds": "60",         # how long a failing provider is skipped
    "max_retries": "2",               # how many providers to try before giving up
    "alert_on_fail": "1",             # notify the admin when a provider fails
    "alert_cooldown": "300",          # seconds between repeated alerts for the same provider
    "health_interval": "1800",        # background health-check interval (0 = off)
    "http_timeout": "30",
    "test_sitekey": "6LeIxAcTAAAAAJcZVRqyHh71UMIEGNQ_MXjiZKhI",
    "test_pageurl": "https://2captcha.com/demo/recaptcha-v2",
    "proxy_test_url": "https://api.ipify.org?format=json",
}

MASK = "••••••••"
