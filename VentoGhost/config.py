import os
import sqlite3
import time
import logging
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_data_dir() -> str:
    """Persistent data dir: Railway volume > absolute VENTO_DATA_DIR > local data/."""
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if volume:
        return os.path.join(volume, "ventoghost")
    vdata = os.getenv("VENTO_DATA_DIR", "").strip()
    if vdata and os.path.isabs(vdata):
        return os.path.join(vdata, "ventoghost")
    return os.path.join(BASE_DIR, "data")


DATA_DIR = _resolve_data_dir()
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
DB_PATH = os.path.join(DATA_DIR, "ghost.db")

_volume_mount = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
BOT_SESSION_NAME = os.path.join(DATA_DIR, "ventoghost_session") if _volume_mount else "ventoghost_session"

os.makedirs(SESSIONS_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

# Inherit API_ID and API_HASH from parent Vento/.env if not set locally
# IMPORTANT: Do NOT inherit BOT_TOKEN from parent - VentoGhost must use its own token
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
        raise RuntimeError(f"VentoGhost konfiguratsiyasi yetishmayapti: {name}")
    return value.strip()


def _int_env(name: str, required: bool = True, default: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        if required:
            raise RuntimeError(f"VentoGhost konfiguratsiyasi yetishmayapti: {name}")
        return default
    try:
        return int(raw.strip())
    except ValueError:
        raise RuntimeError(f"{name} butun son bo'lishi kerak")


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
        logger.warning(f"VentoGhost: bot_settings read failed for '{key}': {e}")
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
            raise RuntimeError(f"VentoGhost konfiguratsiyasi yetishmayapti: {env_name}")
        return default
    try:
        return int(raw.strip())
    except ValueError:
        raise RuntimeError(f"{env_name} butun son bo'lishi kerak")


def _str_credential(env_name: str, db_key: str = None, required: bool = True) -> str:
    raw = _credential(env_name, db_key)
    if not raw.strip():
        if required:
            raise RuntimeError(f"VentoGhost konfiguratsiyasi yetishmayapti: {env_name}")
        return ""
    return raw.strip()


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
            cur = conn.execute("SELECT value FROM bot_settings WHERE key = 'ventoghost_bot_token'")
            row = cur.fetchone()
            conn.close()
            token = row[0] if row else None
            if token:
                logger.info(f"VentoGhost: Loaded bot token from DB (length: {len(token)})")
                return token
            else:
                logger.warning("VentoGhost: No ventoghost_bot_token found in DB")
        except Exception as e:
            logger.error(f"VentoGhost: Error reading bot token from DB: {e}")
    else:
        logger.warning(f"VentoGhost: Main Vento DB not found at {vento_path}")
    
    # Fallback: environment variables (Railway / deployment secrets)
    placeholders = ("your_ventoghost_bot_token_here", "")
    env_token = (os.getenv("GHOST_BOT_TOKEN") or os.getenv("VENTOGHOST_BOT_TOKEN") or "").strip()
    if env_token and env_token not in placeholders:
        if main_vento_token and env_token == main_vento_token:
            logger.error("❌ VentoGhost CRITICAL: Env token matches main Vento bot token!")
            logger.error("VentoGhost MUST use a SEPARATE bot token.")
            return None
        logger.info(f"VentoGhost: Loaded bot token from env (length: {len(env_token)})")
        return env_token

    # Fallback to local .env (GHOST_BOT_TOKEN only - never BOT_TOKEN)
    # Load from local .env file ONLY (not from environment variables inherited from parent)
    local_env_path = os.path.join(BASE_DIR, ".env")
    local_token = ""
    if os.path.exists(local_env_path):
        from dotenv import dotenv_values
        local_vars = dotenv_values(local_env_path)
        local_token = local_vars.get("GHOST_BOT_TOKEN", "")
    
    # Reject empty strings, placeholders, and tokens equal to main Vento BOT_TOKEN
    if local_token and local_token.strip() and local_token not in placeholders:
        if main_vento_token and local_token == main_vento_token:
            logger.error("❌ VentoGhost CRITICAL: Local .env token matches main Vento bot token!")
            logger.error("VentoGhost MUST use a SEPARATE bot token.")
            return None
        logger.info(f"VentoGhost: Loaded bot token from local .env (length: {len(local_token)})")
        # Upsert to DB for Admin Panel management
        if os.path.exists(vento_path):
            try:
                conn = sqlite3.connect(vento_path)
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT)")
                conn.execute("INSERT OR REPLACE INTO bot_settings (key, value) VALUES (?, ?)",
                           ("ventoghost_bot_token", local_token.strip()))
                conn.commit()
                conn.close()
                logger.info("VentoGhost: Upserted token to bot_settings table")
            except Exception as e:
                logger.error(f"VentoGhost: Failed to upsert token to DB: {e}")
        return local_token.strip()
    
    return None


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


API_ID = _int_credential("API_ID", "api_id")
API_HASH = _str_credential("API_HASH", "api_hash")
# VentoGhost MUST use its own token from DB, NOT the main Vento BOT_TOKEN
BOT_TOKEN = ""  # Placeholder - actual token loaded from DB via get_bot_token_from_db()
ADMIN_ID = _int_env("ADMIN_ID")
FORCE_JOIN_CHANNEL = os.getenv("FORCE_JOIN_CHANNEL", "").strip()
GHOST_API_PORT = _int_env("GHOST_API_PORT", required=False, default=8090)

COOLDOWN_SECONDS = 15
MAX_STORIES_PER_REQUEST = 10
MAX_STORIES_LIMIT = _int_env("MAX_STORIES_LIMIT", required=False, default=10)
FREE_DAILY_LIMIT = 3

# VenCoin pricing (default values, configurable in admin panel)
STORY_COST = _int_env("STORY_COST", required=False, default=2)
POST_COST = _int_env("POST_COST", required=False, default=2)
API_STORY_COST = _int_env("API_STORY_COST", required=False, default=2)
API_POST_COST = _int_env("API_POST_COST", required=False, default=2)

# API rate limiting
API_RATE_LIMIT_PER_MINUTE = 6
API_PACING_DELAY = 2.5
API_CACHE_DURATION_SECONDS = 300
