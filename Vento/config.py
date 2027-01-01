import os


try:
    from dotenv import load_dotenv
    # Railway Variables / real env ALWAYS win — .env is fallback only.
    load_dotenv(override=False)
except ImportError:
    pass

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_data_dir() -> str:
    """Persistent data dir: /data volume > Railway volume > VENTO_DATA_DIR > local data/."""
    if os.path.isdir("/data"):
        return os.path.join("/data", "vento")
    volume = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if volume:
        return os.path.join(volume, "vento")
    vdata = os.getenv("VENTO_DATA_DIR", "").strip()
    if vdata:
        return vdata
    return os.path.join(BASE_DIR, "data")


DATA_DIR = _resolve_data_dir()
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
DATABASE_DIR = os.path.join(DATA_DIR, "database")
DB_PATH = os.path.join(DATABASE_DIR, "bot_database.db")

os.makedirs(SESSIONS_DIR, exist_ok=True)
os.makedirs(DATABASE_DIR, exist_ok=True)


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(
            f"Vento konfiguratsiyasi yetishmayapti: {name}. "
            f".env fayliga yoki deployment secretlariga kiriting."
        )
    return value.strip()


def _int_env(name: str, required: bool = True, default: int = 0) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        if required:
            raise RuntimeError(f"Vento konfiguratsiyasi yetishmayapti: {name}.")
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} butun son bo'lishi kerak.") from exc


API_ID = _int_env("API_ID")
API_HASH = _required_env("API_HASH")
BOT_TOKEN = _required_env("BOT_TOKEN")
# Diagnostic (NO token value): which env var + numeric bot id prefix before ':'
try:
    _tok_id = BOT_TOKEN.split(":", 1)[0] if ":" in BOT_TOKEN else "?"
    print(f"[BOT] config: BOT_TOKEN loaded from env (token_bot_id={_tok_id})", flush=True)
except Exception:
    pass
SUPER_ADMIN_ID = _int_env("SUPER_ADMIN_ID")
SECOND_ADMIN_ID = _int_env("SECOND_ADMIN_ID", required=False, default=0)
ADMIN_REPORT_CHAT_ID = _int_env("ADMIN_REPORT_CHAT_ID", required=False, default=0)
OWNER_ID = SUPER_ADMIN_ID
ADMIN_IDS = [SUPER_ADMIN_ID] + ([SECOND_ADMIN_ID] if SECOND_ADMIN_ID else [])
def _resolve_mini_app_url() -> str:
    """MINI_APP_URL with fallbacks so the Mini App button never disappears:
    env MINI_APP_URL → RAILWAY_PUBLIC_DOMAIN → hardcoded production URL."""
    url = os.getenv("MINI_APP_URL", "").strip()
    if url.startswith("https://"):
        return url.rstrip("/")
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    if domain:
        return f"https://{domain}".rstrip("/")
    return "https://vento-production-c19e5c8e.up.railway.app"


MINI_APP_URL = _resolve_mini_app_url()
VENTOGHOST_URL = os.getenv("VENTOGHOST_URL", "")
VENTOAPI_URL = os.getenv("VENTOAPI_URL", "")

# --- Runtime bot identity (populated on startup via get_me) ---
BOT_ID = 0
BOT_USERNAME = ""
BOT_NAME = ""


def set_bot_identity(bot_id=0, username="", name=""):
    """Populate runtime identity from get_me(); call once after app.start()."""
    global BOT_ID, BOT_USERNAME, BOT_NAME
    try:
        BOT_ID = int(bot_id or 0)
    except (TypeError, ValueError):
        BOT_ID = 0
    BOT_USERNAME = (username or "").strip().lstrip("@")
    BOT_NAME = (name or "").strip()


def get_bot_username() -> str:
    """Sync accessor: runtime identity → BOT_USERNAME env."""
    return BOT_USERNAME or os.getenv("BOT_USERNAME", "").strip().lstrip("@")


async def get_main_bot_username() -> str:
    """Live main bot username: runtime identity → bot_settings → env.
    Safe to call from any service that shares the bot DB."""
    if BOT_USERNAME:
        return BOT_USERNAME
    try:
        from database import get_bot_setting
        uname = await get_bot_setting("main_bot_username")
        if uname:
            return uname.strip().lstrip("@")
    except Exception:
        pass
    return os.getenv("BOT_USERNAME", "").strip().lstrip("@")

config = {
    "API_ID": API_ID,
    "API_HASH": API_HASH,
    "BOT_TOKEN": BOT_TOKEN,
    "SUPER_ADMIN_ID": SUPER_ADMIN_ID,
    "SECOND_ADMIN_ID": SECOND_ADMIN_ID,
    "ADMIN_REPORT_CHAT_ID": ADMIN_REPORT_CHAT_ID,
}


def _debug_flag(key: str, default: bool = False) -> bool:
    raw = os.getenv(key)
    if raw is not None:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    value = config.get(key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _parse_id_list(raw) -> list:
    ids = []
    if not raw:
        return ids
    if isinstance(raw, (list, tuple, set)):
        parts = raw
    else:
        parts = str(raw).replace(";", ",").split(",")
    for part in parts:
        part = str(part).strip().lstrip("@")
        try:
            val = int(part)
        except (ValueError, TypeError):
            continue
        if val > 0 and val not in ids:
            ids.append(val)
    return ids


DEBUG_ADMIN_IDS = _parse_id_list(os.getenv("DEBUG_ADMIN_IDS"))
DEBUG_ADMIN_IDS += [
    x for x in _parse_id_list(config.get("DEBUG_ADMIN_IDS")) if x not in DEBUG_ADMIN_IDS
]
DEBUG_MODE = _debug_flag("DEBUG_MODE")

SAY_COMMAND_ENABLED = _debug_flag("SAY_COMMAND_ENABLED", False)

async def load_admin_ids_from_db():
    global ADMIN_IDS
    from database import get_all_admins
    admins = await get_all_admins()
    db_ids = [admin["admin_id"] for admin in admins]
    for default_id in [SUPER_ADMIN_ID, SECOND_ADMIN_ID] + DEBUG_ADMIN_IDS:
        if default_id not in db_ids:
            db_ids.append(default_id)
    ADMIN_IDS.clear()
    ADMIN_IDS.extend(db_ids)
    return ADMIN_IDS

def is_admin(user_id: int) -> bool:
    if user_id == SUPER_ADMIN_ID:
        return True
    if SECOND_ADMIN_ID and user_id == SECOND_ADMIN_ID:
        return True
    if user_id in ADMIN_IDS:
        return True
    return user_id in DEBUG_ADMIN_IDS

def is_owner(user_id: int) -> bool:
    if user_id == OWNER_ID:
        return True
    if DEBUG_MODE and user_id in DEBUG_ADMIN_IDS:
        return True
    return False


async def has_permission(user_id: int, permission: str) -> bool:
    if not is_admin(user_id):
        return False
    if is_owner(user_id):
        return True
    from database import get_admin_info
    admin_info = await get_admin_info(user_id)
    if not admin_info:
        return False
    return admin_info.get(permission, False)

async def can_broadcast(user_id: int) -> bool:
    return await has_permission(user_id, "can_broadcast")

async def can_ban(user_id: int) -> bool:
    return await has_permission(user_id, "can_ban")

async def can_clear_db(user_id: int) -> bool:
    return await has_permission(user_id, "can_clear_db")

async def can_manage_users(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_users")

async def can_manage_promo(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_promo")

async def can_manage_penalty(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_penalty")

async def can_manage_vencoin(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_vencoin")

async def can_manage_alarm(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_alarm")

async def can_manage_ai(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_ai")

async def can_add_admin(user_id: int) -> bool:
    return await has_permission(user_id, "can_add_admin")

async def can_manage_scraper(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_scraper")

async def can_use_owner_ux(user_id: int) -> bool:
    return await has_permission(user_id, "can_use_owner_ux")

async def can_manage_xp(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_xp")

async def can_manage_paybot(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_paybot")

async def can_manage_pricing(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_pricing")

async def can_manage_broadcast(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_broadcast")

async def can_manage_paylog(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_paylog")

async def can_manage_calculator(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_calculator")

async def can_manage_calc_api(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_calc_api")

async def can_manage_ventoghost(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_ventoghost")

async def can_manage_ventoapi(user_id: int) -> bool:
    return await has_permission(user_id, "can_manage_ventoapi")

user_states = {}
login_data = {}
user_clients = {}
stop_flags = {}
pause_flags = {}
user_settings = {}
user_custom_commands = {}
bot_client = None

# Global admin settings (system-wide configuration)
admin_settings = {
    "supertag_max_limit": 50  # Default global ceiling for SuperTag batch size (1-100)
}


def update_admin_setting(key: str, value) -> bool:
    """
    Update a global admin setting.
    
    Args:
        key: Setting key (e.g., "supertag_max_limit")
        value: New value for the setting
    
    Returns:
        True if updated successfully, False otherwise
    """
    if key in admin_settings:
        admin_settings[key] = value
        return True
    return False


def get_admin_setting(key: str, default=None):
    """
    Get a global admin setting.
    
    Args:
        key: Setting key
        default: Default value if key not found
    
    Returns:
        The setting value or default
    """
    return admin_settings.get(key, default)


def set_supertag_max_limit(limit: int) -> tuple[bool, str]:
    """
    Set the global SuperTag batch size limit with validation.
    
    Args:
        limit: Desired batch size limit (1-100)
    
    Returns:
        Tuple of (success: bool, message: str)
    """
    if not isinstance(limit, (int, float)):
        return False, "Limit must be a number"
    
    limit_int = int(limit)
    
    if limit_int < 1:
        return False, "Limit must be at least 1"
    
    if limit_int > 100:
        return False, "Limit cannot exceed 100"
    
    admin_settings["supertag_max_limit"] = limit_int
    return True, f"SuperTag max limit set to {limit_int}"
