
import logging
import os

logger = logging.getLogger(__name__)

LIMITS_FULL = {
    "workers": 8,
    "db_min": 3,
    "db_max": 20,
    "max_concurrent_sessions": 50,
    "max_sessions_per_user": 3,
    "queue_max_concurrent": 3,
    "load_update_interval": 5.0,
    "session_idle_ttl": 1800.0,
    "login_timeout": 600,
}

LIMITS_ECO = {
    "workers": 4,
    "db_min": 1,
    "db_max": 5,
    "max_concurrent_sessions": 15,
    "max_sessions_per_user": 3,
    "queue_max_concurrent": 1,
    "load_update_interval": 15.0,
    "session_idle_ttl": 600.0,
    "login_timeout": 600,
}

HEAVY_MODULES = {
    "profile_scoring": "🧠 Profile Scoring (ML)",
    "level": "📊 Level/XP",
    "giveaway": "🎁 Konkurs",
    "chat": "💬 Anonim chat",
    "group_stats": "📈 Guruh statistikasi",
}

_setting_cache = {"value": None, "ts": 0.0}
_SETTING_TTL = 30.0


def _env_override():
    raw = os.getenv("VENTO_ECO_MODE", "").strip().lower()
    if raw in ("1", "true", "yes", "on", "eco", "lite"):
        return True
    if raw in ("0", "false", "no", "off", "full"):
        return False
    return None


def is_eco_sync() -> bool:
    ov = _env_override()
    if ov is not None:
        return ov
    return True


async def is_eco_mode() -> bool:
    ov = _env_override()
    if ov is not None:
        return ov
    import time
    now = time.time()
    if now - _setting_cache["ts"] < _SETTING_TTL and _setting_cache["value"] is not None:
        return _setting_cache["value"]
    try:
        from feature_flags import get_bot_setting
        val = await get_bot_setting("eco_mode", "1")
        res = str(val) != "0"
    except Exception as e:
        logger.warning("eco_mode o'qilmadi, default ON: %s", e)
        res = True
    _setting_cache["value"] = res
    _setting_cache["ts"] = now
    return res


async def set_eco_mode(enabled: bool) -> bool:
    try:
        from feature_flags import set_bot_setting
        ok = await set_bot_setting("eco_mode", "1" if enabled else "0")
        _setting_cache["value"] = bool(enabled)
        import time
        _setting_cache["ts"] = time.time()
        return ok
    except Exception as e:
        logger.error("eco_mode yozilmadi: %s", e)
        return False


def invalidate_cache():
    _setting_cache["value"] = None
    _setting_cache["ts"] = 0.0


def get_limits(eco: bool = True) -> dict:
    src = LIMITS_ECO if eco else LIMITS_FULL
    out = dict(src)
    try:
        if os.getenv("VENTO_WORKERS", "").strip().isdigit():
            out["workers"] = max(1, min(16, int(os.getenv("VENTO_WORKERS").strip())))
        if os.getenv("VENTO_DB_MAX", "").strip().isdigit():
            out["db_max"] = max(1, min(30, int(os.getenv("VENTO_DB_MAX").strip())))
        if os.getenv("VENTO_DB_MIN", "").strip().isdigit():
            out["db_min"] = max(1, min(out["db_max"], int(os.getenv("VENTO_DB_MIN").strip())))
        if os.getenv("VENTO_MAX_SESSIONS", "").strip().isdigit():
            out["max_concurrent_sessions"] = max(5, min(100, int(os.getenv("VENTO_MAX_SESSIONS").strip())))
    except Exception:
        pass
    return out


async def heavy_enabled(module: str) -> bool:
    env_key = f"VENTO_DISABLE_{module.upper()}"
    if os.getenv(env_key, "").strip().lower() in ("1", "true", "yes", "on"):
        return False
    try:
        from feature_flags import get_bot_setting
        val = await get_bot_setting(f"heavy_{module}", "1")
        return str(val) != "0"
    except Exception:
        return True


async def set_heavy_enabled(module: str, enabled: bool) -> bool:
    try:
        from feature_flags import set_bot_setting
        return await set_bot_setting(f"heavy_{module}", "1" if enabled else "0")
    except Exception as e:
        logger.error("heavy_%s yozilmadi: %s", module, e)
        return False
