import os
import sqlite3
import logging
import hashlib
import hmac
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_data_dir() -> str:
    """Persistent data dir: Railway volume > absolute VENTO_DATA_DIR > local data/."""
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if volume:
        return os.path.join(volume, "ventoapi")
    vdata = os.getenv("VENTO_DATA_DIR", "").strip()
    if vdata and os.path.isabs(vdata):
        return os.path.join(vdata, "ventoapi")
    return os.path.join(BASE_DIR, "data")


DATA_DIR = _resolve_data_dir()
DB_PATH = os.path.join(DATA_DIR, "ventoapi.db")

_volume_mount = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
BOT_SESSION_NAME = os.path.join(DATA_DIR, "ventoapi_session") if _volume_mount else "ventoapi_session"

os.makedirs(DATA_DIR, exist_ok=True)

# Inherit API_ID and API_HASH from parent Vento/.env if not set locally
# IMPORTANT: Do NOT inherit BOT_TOKEN from parent - VentoAPI must use its own token
vento_env_path = os.path.join(os.path.dirname(BASE_DIR), "Vento", ".env")
if os.path.exists(vento_env_path):
    from dotenv import dotenv_values
    parent_vars = dotenv_values(vento_env_path)
    for key, value in parent_vars.items():
        if key != "BOT_TOKEN":  # Never inherit main bot token
            # Railway env ALWAYS wins — .env is fallback only
            os.environ.setdefault(key, value)

# Load local .env (fallback only — never overrides real env vars)
load_dotenv(override=False)

# Main Vento uses bot_database.db, NOT vento.db
# Resolved AFTER dotenv so MAIN_VENTO_DB_PATH in .env is honored (relative to BASE_DIR)
_main_db_env = os.getenv("MAIN_VENTO_DB_PATH", "").strip()
if _main_db_env:
    MAIN_VENTO_DB_PATH = os.path.abspath(os.path.join(BASE_DIR, _main_db_env))
elif _volume_mount:
    MAIN_VENTO_DB_PATH = os.path.join(_volume_mount, "vento", "database", "bot_database.db")
else:
    MAIN_VENTO_DB_PATH = os.path.abspath(os.path.join(os.path.dirname(BASE_DIR), "Vento", "data", "database", "bot_database.db"))


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"VentoAPI konfiguratsiyasi yetishmayapti: {name}")
    return value.strip()


def _int_env(name: str, required: bool = True, default: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        if required:
            raise RuntimeError(f"VentoAPI konfiguratsiyasi yetishmayapti: {name}")
        return default
    try:
        return int(raw.strip())
    except ValueError:
        if required:
            raise RuntimeError(f"{name} butun son bo'lishi kerak")
        return default


def _db_setting(key: str):
    """Read a value from the main Vento bot_settings table (read-only)."""
    try:
        if not os.path.exists(MAIN_VENTO_DB_PATH):
            return None
        conn = sqlite3.connect(MAIN_VENTO_DB_PATH)
        try:
            cur = conn.execute("SELECT value FROM bot_settings WHERE key = ?", (key,))
            row = cur.fetchone()
            return row[0] if row else None
        finally:
            conn.close()
    except Exception as e:
        logger.warning(f"VentoAPI: bot_settings read failed for '{key}': {e}")
        return None


def _credential(env_name: str, db_key: str = None) -> str:
    """Resolve a credential: bot_settings DB first, then env chain (Vento/.env -> local .env)."""
    if db_key:
        val = _db_setting(db_key)
        if val and str(val).strip():
            return str(val).strip()
    return os.getenv(env_name) or ""


def _int_credential(env_name: str, db_key: str, required: bool = True, default: int = 0) -> int:
    raw = _credential(env_name, db_key)
    if not raw.strip():
        if required:
            raise RuntimeError(f"VentoAPI konfiguratsiyasi yetishmayapti: {env_name}")
        return default
    try:
        return int(raw.strip())
    except ValueError:
        if required:
            raise RuntimeError(f"{env_name} butun son bo'lishi kerak")
        return default


def _str_credential(env_name: str, db_key: str = None, required: bool = True) -> str:
    raw = _credential(env_name, db_key)
    if not raw.strip():
        if required:
            raise RuntimeError(f"VentoAPI konfiguratsiyasi yetishmayapti: {env_name}")
        return ""
    return raw.strip()


def get_main_vento_bot_token():
    """Read Main Vento bot token: bot_settings 'bot_token' -> Vento/.env BOT_TOKEN."""
    token = None
    vento_path = os.path.abspath(MAIN_VENTO_DB_PATH)
    if os.path.exists(vento_path):
        try:
            conn = sqlite3.connect(vento_path)
            conn.execute("PRAGMA journal_mode=WAL")
            cur = conn.execute("SELECT value FROM bot_settings WHERE key = 'bot_token'")
            row = cur.fetchone()
            conn.close()
            token = row[0] if row else None
        except Exception:
            token = None
    if token and str(token).strip():
        return str(token).strip()
    # Fallback: Vento/.env
    if os.path.exists(vento_env_path):
        try:
            from dotenv import dotenv_values
            parent_vars = dotenv_values(vento_env_path)
            val = (parent_vars.get("BOT_TOKEN") or "").strip()
            return val or None
        except Exception:
            pass
    return None


_main_bot_username_cache = {"v": "", "ts": 0.0}


def get_main_vento_bot_username() -> str:
    """Live main Vento bot username: bot_settings 'main_bot_username' → getMe(main_token) → env.
    Cached for 1h; safe to call from sync code."""
    import time as _t
    now = _t.time()
    if _main_bot_username_cache["v"] and now - _main_bot_username_cache["ts"] < 3600:
        return _main_bot_username_cache["v"]
    uname = (_db_setting("main_bot_username") or "").strip().lstrip("@")
    if not uname:
        token = get_main_vento_bot_token()
        if token:
            try:
                import json
                import urllib.request
                with urllib.request.urlopen(
                    f"https://api.telegram.org/bot{token}/getMe", timeout=8
                ) as r:
                    uname = (json.loads(r.read().decode())
                             .get("result", {}).get("username", "") or "")
            except Exception:
                uname = ""
    uname = (uname or "").strip().lstrip("@")
    if uname:
        _main_bot_username_cache.update({"v": uname, "ts": now})
    return uname


def get_bot_token_from_db():
    """Read BOT_TOKEN from main Vento database bot_settings first, then fallback to local .env."""
    vento_path = MAIN_VENTO_DB_PATH
    main_vento_token = get_main_vento_bot_token()
    
    # Try DB first
    if os.path.exists(vento_path):
        try:
            conn = sqlite3.connect(vento_path)
            conn.execute("PRAGMA journal_mode=WAL")
            # Ensure bot_settings table exists
            conn.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT)")
            cur = conn.execute("SELECT value FROM bot_settings WHERE key = 'ventoapi_bot_token'")
            row = cur.fetchone()
            conn.close()
            token = row[0] if row else None
            if token:
                logger.info(f"VentoAPI: Loaded bot token from DB (length: {len(token)})")
                return token
            else:
                logger.warning("VentoAPI: No ventoapi_bot_token found in DB")
        except Exception as e:
            logger.error(f"VentoAPI: Error reading bot token from DB: {e}")
    else:
        logger.warning(f"VentoAPI: Main Vento DB not found at {vento_path}")
    
    # Fallback: environment variables (Railway / deployment secrets)
    placeholders = ("your_ventoapi_bot_token_here", "")
    env_token = (os.getenv("API_BOT_TOKEN") or os.getenv("VENTOAPI_BOT_TOKEN") or "").strip()
    if env_token and env_token not in placeholders:
        if main_vento_token and env_token == main_vento_token:
            logger.error("❌ VentoAPI CRITICAL: Env token matches main Vento bot token!")
            logger.error("VentoAPI MUST use a SEPARATE bot token.")
            return None
        logger.info(f"VentoAPI: Loaded bot token from env (length: {len(env_token)})")
        return env_token

    # Fallback to local .env (API_BOT_TOKEN only - never BOT_TOKEN)
    # Load from local .env file ONLY (not from environment variables inherited from parent)
    local_env_path = os.path.join(BASE_DIR, ".env")
    local_token = ""
    if os.path.exists(local_env_path):
        from dotenv import dotenv_values
        local_vars = dotenv_values(local_env_path)
        local_token = local_vars.get("API_BOT_TOKEN", "")
    
    # Reject empty strings, placeholders, and tokens equal to main Vento BOT_TOKEN
    if local_token and local_token.strip() and local_token not in placeholders:
        if main_vento_token and local_token == main_vento_token:
            logger.error("❌ VentoAPI CRITICAL: Local .env token matches main Vento bot token!")
            logger.error("VentoAPI MUST use a SEPARATE bot token.")
            return None
        logger.info(f"VentoAPI: Loaded bot token from local .env (length: {len(local_token)})")
        # Upsert to DB for Admin Panel management
        if os.path.exists(vento_path):
            try:
                conn = sqlite3.connect(vento_path)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("INSERT OR REPLACE INTO bot_settings (key, value) VALUES (?, ?)",
                           ("ventoapi_bot_token", local_token.strip()))
                conn.commit()
                conn.close()
                logger.info("VentoAPI: Upserted token to bot_settings table")
            except Exception as e:
                logger.error(f"VentoAPI: Failed to upsert token to DB: {e}")
        return local_token.strip()
    
    return None


API_ID = _int_credential("API_ID", "api_id")
API_HASH = _str_credential("API_HASH", "api_hash")
# VentoAPI MUST use its own token from DB, NOT the main Vento BOT_TOKEN
BOT_TOKEN = ""  # Placeholder - actual token loaded from DB via get_bot_token_from_db()
ADMIN_ID = _int_env("ADMIN_ID", required=False) or _int_env("SUPER_ADMIN_ID", required=False, default=0)
VENTOAPI_PORT = _int_env("VENTOAPI_PORT", required=False, default=8095)
WEBAPP_URL = os.getenv("WEBAPP_URL", "http://localhost:8095")
# Public HTTPS URL used for Telegram inline keyboard buttons (Telegram rejects http://localhost)
DEFAULT_WEBAPP_URL = "https://ventouz.duckdns.org"

# AI Provider Configuration
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()

# VenCoin Pricing (fractional rates, displayed via db.fmt_vc)
AI_MODEL_DEFAULT_COST = 0.5      # fallback per-request price for AI models
AI_MODEL_PRICE_MIN = 0.5         # default AI model price range
AI_MODEL_PRICE_MAX = 2.0
GHOST_STORY_COST = 1.5
GHOST_POST_COST = 1.5
CORE_API_COST = 0.5

# API key creation: free (0 VC net) but requires >= 5.0 VC balance
# (5.0 VC is temporarily held for verification and immediately refunded)
MIN_KEY_CREATE_BALANCE = 5.0

# Server-internal secret for bot-only endpoints (derived from API_HASH, never hardcoded)
INTERNAL_PING_SECRET = hmac.new(
    (API_HASH or "ventoapi").encode("utf-8"),
    b"ventoapi-internal-ping-v1",
    hashlib.sha256,
).hexdigest()
