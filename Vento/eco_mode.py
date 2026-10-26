
import logging
import os
import time
import psutil

logger = logging.getLogger(__name__)

LIMITS_DEFAULT = {
    "workers": 4,
    "db_min": 2,
    "db_max": 10,
    "max_concurrent_sessions": 9999,
    "max_sessions_per_user": 9999,
    "queue_max_concurrent": 2,
    "load_update_interval": 10.0,
    "session_idle_ttl": 900.0,
    "login_timeout": 600,
}

LIMITS_ECO_MODE = {
    "workers": 2,
    "db_min": 1,
    "db_max": 5,
    "max_concurrent_sessions": 9999,
    "max_sessions_per_user": 9999,
    "queue_max_concurrent": 1,
    "load_update_interval": 20.0,
    "session_idle_ttl": 600.0,
    "login_timeout": 600,
}

LIMITS_MAX = {
    "workers": 8,
    "db_min": 3,
    "db_max": 20,
    "max_concurrent_sessions": 9999,
    "max_sessions_per_user": 9999,
    "queue_max_concurrent": 3,
    "load_update_interval": 5.0,
    "session_idle_ttl": 1800.0,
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

_dynamic_mode_cache = {"mode": None, "ts": 0.0}
_DYNAMIC_TTL = 60.0

_load_history = []
_MAX_LOAD_HISTORY = 10


def _env_override():
    raw = os.getenv("VENTO_ECO_MODE", "").strip().lower()
    if raw in ("eco_mode", "eco", "lite", "limited"):
        return "eco_mode"
    if raw in ("default", "normal", "standard"):
        return "default"
    if raw in ("max", "full", "high"):
        return "max"
    if raw in ("auto", "dynamic", "automatic"):
        return "auto"
    return None


def is_eco_sync() -> bool:
    ov = _env_override()
    if ov is not None:
        return ov != "max"
    return True


async def is_eco_mode() -> bool:
    mode = await get_mode()
    return mode != "max"


async def set_eco_mode(enabled: bool) -> bool:
    try:
        from feature_flags import set_bot_setting
        ok = await set_bot_setting("eco_mode", "1" if enabled else "0")
        _setting_cache["value"] = bool(enabled)
        _setting_cache["ts"] = time.time()
        invalidate_cache()
        return ok
    except Exception as e:
        logger.error("eco_mode yozilmadi: %s", e)
        return False


async def get_mode() -> str:
    """Returns current mode: 'default', 'eco_mode', 'max', or 'auto'"""
    ov = _env_override()
    if ov is not None:
        if ov == "auto":
            return await get_auto_mode()
        return ov
    
    now = time.time()
    if now - _setting_cache["ts"] < _SETTING_TTL and _setting_cache["value"] is not None:
        cached_mode = _setting_cache["value"]
        if cached_mode == "auto":
            return await get_auto_mode()
        return cached_mode
    
    try:
        from feature_flags import get_bot_setting
        val = await get_bot_setting("eco_mode", "default")
        res = str(val).lower()
        # Legacy compatibility
        if res == "0":
            res = "max"
        elif res == "1":
            res = "eco_mode"
        elif res == "eco":
            res = "eco_mode"
        elif res == "full":
            res = "max"
        elif res == "ultra":
            res = "eco_mode"
        elif res == "dynamic":
            res = "auto"
    except Exception as e:
        logger.warning("eco_mode o'qilmadi, default DEFAULT: %s", e)
        res = "default"
    
    _setting_cache["value"] = res
    _setting_cache["ts"] = now
    
    if res == "auto":
        return await get_auto_mode()
    return res


async def set_mode(mode: str) -> bool:
    """Set mode: 'default', 'eco_mode', 'max', or 'auto'"""
    mode = mode.lower()
    if mode not in ("default", "eco_mode", "max", "auto"):
        logger.error(f"Noto'g'ri mode: {mode}")
        return False
    try:
        from feature_flags import set_bot_setting
        ok = await set_bot_setting("eco_mode", mode)
        _setting_cache["value"] = mode
        _setting_cache["ts"] = time.time()
        invalidate_cache()
        return ok
    except Exception as e:
        logger.error("mode yozilmadi: %s", e)
        return False


def invalidate_cache():
    _setting_cache["value"] = None
    _setting_cache["ts"] = 0.0
    _dynamic_mode_cache["mode"] = None
    _dynamic_mode_cache["ts"] = 0.0


def get_limits(eco: bool = True) -> dict:
    src = LIMITS_ECO_MODE if eco else LIMITS_MAX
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


def get_limits_by_mode(mode: str) -> dict:
    """Get limits by mode name"""
    mode = mode.lower()
    if mode == "eco_mode":
        src = LIMITS_ECO_MODE
    elif mode == "max":
        src = LIMITS_MAX
    elif mode == "default":
        src = LIMITS_DEFAULT
    else:
        src = LIMITS_DEFAULT
    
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


def _get_system_load() -> dict:
    """Get current system load metrics"""
    try:
        cpu = psutil.cpu_percent(interval=0.1)
        memory = psutil.virtual_memory().percent
        
        try:
            disk = psutil.disk_usage("/").percent if os.path.exists("/") else psutil.disk_usage("C:").percent
        except Exception:
            disk = 0
        
        return {
            "cpu": cpu,
            "memory": memory,
            "disk": disk,
            "timestamp": time.time()
        }
    except Exception as e:
        logger.warning(f"Load o'qilmadi: {e}")
        return {"cpu": 50, "memory": 50, "disk": 50, "timestamp": time.time()}


def _update_load_history(load: dict):
    _load_history.append(load)
    if len(_load_history) > _MAX_LOAD_HISTORY:
        _load_history.pop(0)


def _get_average_load() -> dict:
    if not _load_history:
        return _get_system_load()
    
    avg_cpu = sum(l["cpu"] for l in _load_history) / len(_load_history)
    avg_memory = sum(l["memory"] for l in _load_history) / len(_load_history)
    avg_disk = sum(l["disk"] for l in _load_history) / len(_load_history)
    
    return {
        "cpu": avg_cpu,
        "memory": avg_memory,
        "disk": avg_disk,
        "timestamp": time.time()
    }


async def get_auto_mode() -> str:
    """Automatically determine optimal mode based on system load"""
    now = time.time()
    if now - _dynamic_mode_cache["ts"] < _DYNAMIC_TTL and _dynamic_mode_cache["mode"] is not None:
        return _dynamic_mode_cache["mode"]
    
    load = _get_system_load()
    _update_load_history(load)
    avg_load = _get_average_load()
    
    cpu = avg_load["cpu"]
    memory = avg_load["memory"]
    
    if cpu > 85 or memory > 90:
        mode = "eco_mode"
        logger.warning(f"Auto mode: ECO_MODE (CPU: {cpu:.1f}%, MEM: {memory:.1f}%)")
    elif cpu > 70 or memory > 75:
        mode = "default"
        logger.info(f"Auto mode: DEFAULT (CPU: {cpu:.1f}%, MEM: {memory:.1f}%)")
    else:
        mode = "max"
        logger.info(f"Auto mode: MAX (CPU: {cpu:.1f}%, MEM: {memory:.1f}%)")
    
    _dynamic_mode_cache["mode"] = mode
    _dynamic_mode_cache["ts"] = now
    return mode


def get_mode_description(mode: str) -> str:
    """Get human-readable mode description"""
    descriptions = {
        "default": "⚙️ Default (oddiy rejim, resursni maksimal ishlatmaydi)",
        "eco_mode": "🌱 Eco Mode (cheklangan resursda ishlar uchun)",
        "max": "🚀 Max (full rejim, barcha resurslardan foydalanish)",
        "auto": "🔄 Auto (joriy yuklamaga qarab limit joriy qiladi)"
    }
    return descriptions.get(mode.lower(), mode)


class HeavyModuleCache:
    """Cache for heavy module results to reduce resource usage"""
    def __init__(self):
        self._cache = {}
        self._ttl = 300.0
        self._max_size = 100

    def get(self, key: str):
        entry = self._cache.get(key)
        if entry and time.time() - entry["ts"] < self._ttl:
            return entry["value"]
        return None

    def set(self, key: str, value):
        if len(self._cache) >= self._max_size:
            oldest = min(self._cache.items(), key=lambda x: x[1]["ts"])
            del self._cache[oldest[0]]
        self._cache[key] = {"value": value, "ts": time.time()}

    def clear(self):
        self._cache.clear()

    def invalidate(self, key: str):
        self._cache.pop(key, None)


_heavy_cache = HeavyModuleCache()


def get_heavy_cache() -> HeavyModuleCache:
    return _heavy_cache
