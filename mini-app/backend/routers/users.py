import os
import time
import httpx
from fastapi import APIRouter, Depends
from auth import get_current_user
from db import get_pool
from sub_status import build_sub_status
import botdb

router = APIRouter()

_bot_uname_cache = {"v": None, "ts": 0.0}


async def _bot_username() -> str:
    if _bot_uname_cache["v"] and time.time() - _bot_uname_cache["ts"] < 3600:
        return _bot_uname_cache["v"]
    token = os.getenv("BOT_TOKEN")
    if not token:
        return ""
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(f"https://api.telegram.org/bot{token}/getMe")
            uname = r.json().get("result", {}).get("username", "")
            if uname:
                _bot_uname_cache.update({"v": uname, "ts": time.time()})
            return uname
    except Exception:
        return _bot_uname_cache["v"] or ""


@router.get("/me")
async def get_me(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()

    row = await pool.fetchrow(
        "SELECT expiry_date, is_active, username, first_name FROM users WHERE user_id = $1",
        uid
    )

    banned = await pool.fetchrow(
        "SELECT user_id FROM banned_users WHERE user_id = $1", uid
    )

    free = await pool.fetchrow(
        "SELECT user_id FROM free_users WHERE user_id = $1", uid
    )

    admin_row = await pool.fetchrow(
        """SELECT can_add_admin, can_ban, can_clear_db, can_broadcast, can_manage_users
           FROM admins WHERE admin_id = $1""",
        uid
    )

    expiry = (row["expiry_date"] if row else 0) or 0
    is_active_flag = bool(row["is_active"]) if row else False
    is_admin_flag = await botdb.is_admin(uid) or bool(admin_row)
    free_flag = bool(free)
    sub = build_sub_status(expiry, free_flag, is_admin=is_admin_flag)
    try:
        has_session = await botdb.user_has_session(uid)
    except Exception:
        has_session = False

    # Referral stats (table may not exist yet → safe fallback)
    referral_count = 0
    try:
        rrow = await pool.fetchrow(
            "SELECT COUNT(*) AS c FROM referrals WHERE referrer_id = $1", uid
        )
        referral_count = int(rrow["c"]) if rrow else 0
    except Exception:
        pass
    bot_uname = await _bot_username()
    referral_link = f"https://t.me/{bot_uname}?start=ref_{uid}" if bot_uname else ""

    return {
        "id": uid,
        "first_name": user.get("first_name", ""),
        "last_name": user.get("last_name", ""),
        "username": user.get("username", ""),
        "photo_url": user.get("photo_url", ""),
        "language_code": user.get("language_code", "uz"),
        "is_active": is_active_flag,
        "is_banned": bool(banned),
        "is_free": sub["is_free"],
        "has_subscription": sub["has_subscription"],
        "subscription_expiry": sub["expiry_date"],
        "seconds_left": sub["seconds_left"],
        "days_left": sub["days_left"],
        "can_purchase": sub["can_purchase"],
        "is_admin": is_admin_flag,
        "admin_permissions": dict(admin_row) if admin_row else None,
        "has_session": has_session,
        "subscription_status": sub["subscription_status"],
        "subscription_expires_at": sub["subscription_expires_at"],
        "subscription_days_left": sub["subscription_days_left"],
        "referral_count": referral_count,
        "referral_link": referral_link,
    }
