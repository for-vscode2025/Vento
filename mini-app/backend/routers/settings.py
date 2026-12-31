"""User settings — wired to the real Vento bot database.

GET  /api/settings  -> privacy flags, auto-secretary, VentoGuard stats,
                       session/subscription status, UI prefs (theme/animations)
POST /api/settings  -> update notify_holidays, auto_secretary, theme, animations
"""
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
from botdb import bot_db, user_has_session, is_admin

logger = logging.getLogger(__name__)
router = APIRouter()

_ALLOWED_PREFS = {"theme", "animations", "snow"}


class SettingsUpdate(BaseModel):
    notify_holidays: int | None = None
    auto_secretary_enabled: int | None = None
    theme: str | None = None
    animations: int | None = None
    snow: int | None = None


async def _ventoguard_stats(uid: int) -> dict:
    """Read-only VentoGuard security stats for the user."""
    try:
        from plugins.ventoguard import get_user_security_stats
        stats = await get_user_security_stats(uid)
        return {
            "available": True,
            "caught_count": stats.get("caught_count", 0),
            "deleted_count": stats.get("deleted_count", 0),
            "confirmed_virus_count": stats.get("confirmed_virus_count", 0),
            "restored_count": stats.get("restored_count", 0),
        }
    except Exception as e:
        logger.debug(f"ventoguard stats unavailable for {uid}: {e}")
        return {"available": False}


@router.get("")
async def get_settings(user: dict = Depends(get_current_user)):
    uid = user["id"]

    try:
        priv = await bot_db.get_privacy_settings(uid)
    except Exception:
        priv = {"allow_gifts": 1, "notify_holidays": 1, "public_birthday": 1}

    try:
        secretary = await bot_db.get_auto_secretary_settings(uid)
    except Exception as e:
        logger.debug(f"auto secretary settings failed for {uid}: {e}")
        secretary = {}

    has_session = await user_has_session(uid)

    try:
        sub = await bot_db.get_user_subscription(uid)
        if isinstance(sub, dict):
            days_left = sub.get("days_left", 0)
        else:
            days_left = sub or 0
    except Exception:
        days_left = 0

    try:
        is_free = await bot_db.is_free_user(uid)
    except Exception:
        is_free = False

    prefs = {}
    for key in _ALLOWED_PREFS:
        prefs[key] = await bot_db.get_user_pref(uid, key, None)

    return {
        "notify_holidays": int(priv.get("notify_holidays", 1)),
        "allow_gifts": int(priv.get("allow_gifts", 1)),
        "public_birthday": int(priv.get("public_birthday", 1)),
        "auto_secretary": {
            "is_enabled": bool(secretary.get("is_enabled", 0)),
            "cooldown_hours": secretary.get("cooldown_hours", 24),
        },
        "ventoguard": await _ventoguard_stats(uid),
        "account": {
            "has_session": bool(has_session),
            "days_left": int(days_left or 0),
            "is_free": bool(is_free),
            "is_admin": await is_admin(uid),
        },
        "prefs": prefs,
    }


@router.post("")
async def update_settings(req: SettingsUpdate, user: dict = Depends(get_current_user)):
    uid = user["id"]
    updated = []

    if req.notify_holidays is not None:
        await bot_db.set_privacy_flag(uid, "notify_holidays", 1 if req.notify_holidays else 0)
        updated.append("notify_holidays")

    if req.auto_secretary_enabled is not None:
        await bot_db.set_auto_secretary_enabled(uid, bool(req.auto_secretary_enabled))
        updated.append("auto_secretary_enabled")

    for key, value in (("theme", req.theme), ("animations", req.animations), ("snow", req.snow)):
        if value is not None:
            if key == "theme" and (not isinstance(value, str) or len(value) > 32):
                raise HTTPException(status_code=400, detail="Noto'g'ri tema")
            await bot_db.set_user_pref(uid, key, value)
            updated.append(key)

    if not updated:
        raise HTTPException(status_code=400, detail="Hech qanday sozlama yuborilmadi")

    return {"status": "ok", "updated": updated}
