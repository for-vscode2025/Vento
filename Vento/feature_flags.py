
import logging
import time
from typing import Dict, Optional, Tuple

from config import is_admin, SUPER_ADMIN_ID, ADMIN_IDS
from database import get_db_connection
from pyrogram.types import CallbackQuery, Message

logger = logging.getLogger(__name__)


FEATURES = {
    "utag": "🏷 Utag",
    "scraper": "🔍 Scraper",
    "massdm": "📨 Mass DM",
    "chat": "💬 Anonim chat",
    "holidays": "🎉 Bayramlar",
    "vencoin": "🪙 VenCoin",
    "alarm": "⏰ Budilnik",
    "weather": "🌤 Ob-havo",
    "ai_support": "🤖 AI Yordamchi",
    "auto_secretary": "🤵 Avto-kotib",
    "translator": "🌐 Tarjimon",
}


WARN_WINDOW_SECONDS = 30
MAX_WARNINGS_PER_WINDOW = 3
MUTE_SECONDS = 1800


USER_FLAG_CACHE_TTL = 60.0
GLOBAL_FLAG_CACHE_TTL = 30.0
MANAGER_CACHE_TTL = 30.0

_user_flag_cache: Dict[Tuple[int, str], Tuple[bool, float]] = {}
_global_flag_cache: Dict[str, Tuple[bool, float]] = {}
_manager_cache: Dict[int, Tuple[bool, float]] = {}
_flood_state: Dict[int, dict] = {}
_tables_ready = False


async def _ensure_tables() -> None:
    global _tables_ready
    if _tables_ready:
        return
    try:
        async with get_db_connection() as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS user_feature_flags (
                    user_id BIGINT NOT NULL,
                    feature TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at BIGINT,
                    PRIMARY KEY (user_id, feature)
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            ''')
        _tables_ready = True
    except Exception as e:
        logger.error(f"feature_flags: jadvallar yaratilmadi: {e}")


def _global_settings_key(feature: str) -> str:
    return f"feature_enabled_{feature}"


async def get_global_flag(feature: str) -> Optional[bool]:
    now = time.time()
    cached = _global_flag_cache.get(feature)
    if cached and now - cached[1] < GLOBAL_FLAG_CACHE_TTL:
        return cached[0]

    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            row = await db.fetchrow(
                "SELECT value FROM bot_settings WHERE key = ?",
                _global_settings_key(feature),
            )
    except Exception as e:
        logger.error(f"feature_flags: global flag o'qilmadi ({feature}): {e}")
        return None

    value: Optional[bool]
    if row is None:
        value = None
    else:
        value = str(row["value"]) == "1"

    _global_flag_cache[feature] = (value, now)
    return value


async def get_user_flag(user_id: int, feature: str) -> Optional[bool]:
    key = (user_id, feature)
    now = time.time()
    cached = _user_flag_cache.get(key)
    if cached and now - cached[1] < USER_FLAG_CACHE_TTL:
        return cached[0]

    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            row = await db.fetchrow(
                "SELECT enabled FROM user_feature_flags WHERE user_id = ? AND feature = ?",
                user_id, feature,
            )
    except Exception as e:
        logger.error(f"feature_flags: user flag o'qilmadi ({user_id}/{feature}): {e}")
        return None

    value: Optional[bool]
    if row is None:
        value = None
    else:
        value = bool(row["enabled"])

    _user_flag_cache[key] = (value, now)
    return value


async def is_feature_enabled(user_id: int, feature: str) -> bool:
    g = await get_global_flag(feature)
    if g is False:
        return False
    u = await get_user_flag(user_id, feature)
    return u is not False


async def set_user_feature(user_id: int, feature: str, enabled: bool) -> bool:
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            await db.execute('''
                INSERT INTO user_feature_flags (user_id, feature, enabled, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (user_id, feature)
                DO UPDATE SET enabled = ?, updated_at = ?
            ''', (user_id, feature, 1 if enabled else 0, int(time.time()), 1 if enabled else 0, int(time.time())))
    except Exception as e:
        logger.error(f"feature_flags: user flag yozilmadi ({user_id}/{feature}): {e}")
        return False
    _user_flag_cache.pop((user_id, feature), None)
    return True


async def set_global_feature(feature: str, enabled: bool) -> bool:
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            await db.execute('''
                INSERT INTO bot_settings (key, value) VALUES (?, ?)
                ON CONFLICT (key) DO UPDATE SET value = ?
            ''', (_global_settings_key(feature), "1" if enabled else "0", "1" if enabled else "0"))
    except Exception as e:
        logger.error(f"feature_flags: global flag yozilmadi ({feature}): {e}")
        return False
    _global_flag_cache.pop(feature, None)
    return True


async def get_user_features(user_id: int) -> Dict[str, bool]:
    flags = {f: True for f in FEATURES}
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            rows = await db.fetch(
                "SELECT feature, enabled FROM user_feature_flags WHERE user_id = ?",
                user_id,
            )
    except Exception as e:
        logger.error(f"feature_flags: user flags o'qilmadi ({user_id}): {e}")
        return flags
    for row in rows:
        if row["feature"] in flags:
            flags[row["feature"]] = bool(row["enabled"])
    return flags


async def get_global_features() -> Dict[str, bool]:
    flags = {f: True for f in FEATURES}
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            rows = await db.fetch(
                "SELECT key, value FROM bot_settings WHERE key LIKE 'feature_enabled_%'"
            )
    except Exception as e:
        logger.error(f"feature_flags: global flags o'qilmadi: {e}")
        return flags
    for row in rows:
        feature = str(row["key"]).replace("feature_enabled_", "", 1)
        if feature in flags:
            flags[feature] = str(row["value"]) == "1"
    return flags


_SETTING_DEFAULTS: Dict[str, str] = {
    "referral_enabled": "1",
    "force_join_enabled": "0",
}

_setting_cache: Dict[str, Tuple[str, float]] = {}
SETTING_CACHE_TTL = 30.0


async def get_bot_setting(key: str, default: Optional[str] = None) -> str:
    if default is None:
        default = _SETTING_DEFAULTS.get(key, "")
    now = time.time()
    cached = _setting_cache.get(key)
    if cached and now - cached[1] < SETTING_CACHE_TTL:
        return cached[0]
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            row = await db.fetchrow(
                "SELECT value FROM bot_settings WHERE key = ?",
                key,
            )
    except Exception as e:
        logger.error(f"feature_flags: sozlama o'qilmadi ({key}): {e}")
        return default
    value = str(row["value"]) if row is not None and row["value"] is not None else default
    _setting_cache[key] = (value, now)
    return value


async def set_bot_setting(key: str, value: str) -> bool:
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            await db.execute('''
                INSERT INTO bot_settings (key, value) VALUES (?, ?)
                ON CONFLICT (key) DO UPDATE SET value = ?
            ''', (key, str(value), str(value)))
    except Exception as e:
        logger.error(f"feature_flags: sozlama yozilmadi ({key}): {e}")
        return False
    _setting_cache.pop(key, None)
    return True


async def is_referral_enabled() -> bool:
    return (await get_bot_setting("referral_enabled")) != "0"


def is_owner(user_id: int) -> bool:
    from config import is_owner as config_is_owner
    return config_is_owner(user_id)


def _manager_key(user_id: int) -> str:
    return f"feature_manager_{user_id}"


async def can_manage_features(user_id: int) -> bool:
    if is_owner(user_id):
        return True

    now = time.time()
    cached = _manager_cache.get(user_id)
    if cached and now - cached[1] < MANAGER_CACHE_TTL:
        return cached[0]

    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            row = await db.fetchrow(
                "SELECT value FROM bot_settings WHERE key = ?",
                _manager_key(user_id),
            )
    except Exception as e:
        logger.error(f"feature_flags: manager ruxsat o'qilmadi ({user_id}): {e}")
        return False

    allowed = row is not None and str(row["value"]) == "1"
    _manager_cache[user_id] = (allowed, now)
    return allowed


async def set_feature_manager(user_id: int, allowed: bool) -> bool:
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            await db.execute('''
                INSERT INTO bot_settings (key, value) VALUES (?, ?)
                ON CONFLICT (key) DO UPDATE SET value = ?
            ''', (_manager_key(user_id), "1" if allowed else "0", "1" if allowed else "0"))
    except Exception as e:
        logger.error(f"feature_flags: manager ruxsat yozilmadi ({user_id}): {e}")
        return False
    _manager_cache.pop(user_id, None)
    return True


async def get_feature_managers() -> Dict[int, bool]:
    result: Dict[int, bool] = {}
    try:
        await _ensure_tables()
        async with get_db_connection() as db:
            rows = await db.fetch(
                "SELECT key, value FROM bot_settings WHERE key LIKE 'feature_manager_%'"
            )
    except Exception as e:
        logger.error(f"feature_flags: managerlar o'qilmadi: {e}")
        return result
    for row in rows:
        try:
            uid = int(str(row["key"]).replace("feature_manager_", "", 1))
            result[uid] = str(row["value"]) == "1"
        except ValueError:
            continue
    return result


def _flood_check(user_id: int) -> str:
    now = time.time()
    st = _flood_state.get(user_id)
    if st is None:
        st = {"window_start": now, "warns": 0, "muted_until": 0.0}
        _flood_state[user_id] = st

    if now < st["muted_until"]:
        return "silent"

    if now - st["window_start"] >= WARN_WINDOW_SECONDS:
        st["window_start"] = now
        st["warns"] = 0

    st["warns"] += 1
    if st["warns"] > MAX_WARNINGS_PER_WINDOW:
        st["muted_until"] = now + MUTE_SECONDS
        st["warns"] = 0
        logger.info(f"feature_flags: user {user_id} {MUTE_SECONDS}s ga mute bo'ldi (flood)")
        return "silent"

    return "warn"


async def gate_feature(event, feature: str) -> bool:
    if feature not in FEATURES:
        return True

    try:
        user_id = event.from_user.id
    except Exception:
        return True

    if is_owner(user_id):
        return True
    
    if is_admin(user_id):
        return True

    try:
        g = await get_global_flag(feature)
        if g is False:
            reason = "global"
        else:
            u = await get_user_flag(user_id, feature)
            if u is False:
                reason = "user"
            else:
                return True
    except Exception as e:
        logger.error(f"feature_flags: gate xatosi ({feature}): {e}")
        return True

    if _flood_check(user_id) == "silent":
        return False

    if reason == "global":
        text = (
            f"🚫 <b>{FEATURES[feature]}</b> funksiyasi hamma uchun cheklangan.\n"
            f"Admin bilan bog'laning."
        )
    else:
        text = (
            f"🚫 <b>{FEATURES[feature]}</b> funksiyasi siz uchun cheklangan.\n"
            f"Admin bilan bog'laning."
        )

    try:
        if isinstance(event, CallbackQuery):
            await event.answer(text, show_alert=True)
        elif isinstance(event, Message):
            await event.reply_text(text)
    except Exception as e:
        logger.warning(f"feature_flags: cheklov xabari yuborilmadi: {e}")

    return False


def _reset_state_for_tests() -> None:
    _user_flag_cache.clear()
    _global_flag_cache.clear()
    _manager_cache.clear()
    _flood_state.clear()
    global _tables_ready
    _tables_ready = False
