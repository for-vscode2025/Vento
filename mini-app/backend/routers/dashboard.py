import re
import time
import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
import botdb
from botdb import bot_db
from database import fmt_vc, _vc_round

logger = logging.getLogger(__name__)
router = APIRouter()

TZ = timezone(timedelta(hours=5))  # Asia/Tashkent
BIRTHDAY_REWARD = 5

_PRIVACY_FLAGS = {"allow_gifts", "notify_holidays", "public_birthday"}

_SESSION_REQUIRED_DETAIL = "Bonus olish uchun avval Telegram sessiyangizni ulang!"


async def _safe_has_session(uid: int) -> bool:
    """Real session verification (file + live client) — shared helper."""
    try:
        return await botdb.user_has_session(uid)
    except Exception as e:
        logger.debug(f"has_session check failed for {uid}: {e}")
        return False


async def _subscription_fields(uid: int, is_admin_flag: bool) -> dict:
    """Unified subscription fields for /api/dashboard parity with /api/users/me."""
    from sub_status import build_sub_status
    expiry = 0
    is_free = False
    try:
        async with bot_db.get_db_connection() as db:
            async with db.execute(
                "SELECT expiry_date FROM users WHERE user_id = ?", (uid,)
            ) as cur:
                r = await cur.fetchone()
                expiry = int(r[0] or 0) if r else 0
            async with db.execute(
                "SELECT user_id FROM free_users WHERE user_id = ?", (uid,)
            ) as cur:
                is_free = await cur.fetchone() is not None
    except Exception as e:
        logger.debug(f"subscription fields failed for {uid}: {e}")
    sub = build_sub_status(expiry, is_free, is_admin=is_admin_flag)
    return {
        "subscription_status": sub["subscription_status"],
        "subscription_expires_at": sub["subscription_expires_at"],
        "subscription_days_left": sub["subscription_days_left"],
    }


async def _require_session(uid: int) -> None:
    if not await _safe_has_session(uid):
        raise HTTPException(status_code=403, detail=_SESSION_REQUIRED_DETAIL)


# ---------- helpers ----------

def _next_occurrence(date_str: str, today):
    """Next occurrence for 'DD.MM' or 'DD.MM.YYYY'. Returns (datetime, days_left) or None."""
    parts = (date_str or "").split(".")
    if len(parts) < 2:
        return None
    try:
        d, mo = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if len(parts) == 3:
        try:
            y = int(parts[2])
        except ValueError:
            return None
        try:
            dt = datetime(y, mo, d, tzinfo=TZ)
        except ValueError:
            return None
        if dt.date() < today:
            return None
        return dt, (dt.date() - today).days
    for year in (today.year, today.year + 1):
        try:
            dt = datetime(year, mo, d, tzinfo=TZ)
        except ValueError:
            return None
        if dt.date() >= today:
            return dt, (dt.date() - today).days
    return None


def _parse_birthday(text: str):
    text = (text or "").strip()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?", text)
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return None
    if y:
        return f"{d:02d}.{mo:02d}.{int(y)}"
    return f"{d:02d}.{mo:02d}"


async def _user_row(uid: int):
    async with bot_db.get_db_connection() as db:
        async with db.execute(
            "SELECT first_name, last_name, username, birthday FROM known_users WHERE user_id = ?",
            (uid,)
        ) as cur:
            return await cur.fetchone()


# ---------- endpoints ----------

@router.get("/dashboard")
async def dashboard(user: dict = Depends(get_current_user)):
    uid = user["id"]
    try:
        await bot_db.touch_user_active(uid)
    except Exception:
        pass

    p = await bot_db.get_vencoin_profile(uid)
    priv = await bot_db.get_privacy_settings(uid)
    row = await _user_row(uid)
    has_session = await _safe_has_session(uid)
    is_admin_flag = await botdb.is_admin(uid)
    sub_fields = await _subscription_fields(uid, is_admin_flag)

    now = int(time.time())
    streak_days = int(p["streak_days"])
    streak_day = ((streak_days - 1) % 7) + 1 if streak_days > 0 else 0
    next_reward = botdb.streak_reward(streak_day + 1) if streak_day else botdb.streak_reward(1)
    elapsed = now - int(p["last_checkin_ts"])
    next_claim_in = max(0, 86400 - elapsed) if elapsed < 86400 else 0

    # Holidays
    today = datetime.now(TZ).date()
    holidays_out = []
    try:
        for h in await bot_db.get_all_holidays():
            occ = _next_occurrence(h["date_str"], today)
            if occ:
                dt, days_left = occ
                holidays_out.append({
                    "id": h["id"],
                    "name": h["name"],
                    "date_str": h["date_str"],
                    "days_left": days_left,
                    "ts": int(dt.timestamp()),
                })
        holidays_out.sort(key=lambda x: x["ts"])
    except Exception as e:
        logger.warning(f"holidays fetch failed: {e}")

    # User birthday
    birthday = None
    next_birthday = None
    if row:
        bday_raw = row[3]
        if bday_raw:
            occ = _next_occurrence(bday_raw, today)
            if occ:
                dt, days_left = occ
                next_birthday = {"date_str": bday_raw, "days_left": days_left, "ts": int(dt.timestamp())}
            birthday = bday_raw

    # Nearest event countdown
    next_event = None
    candidates = []
    if holidays_out:
        h0 = holidays_out[0]
        candidates.append({"type": "holiday", "name": h0["name"], "ts": h0["ts"]})
    if next_birthday:
        candidates.append({"type": "birthday", "name": "Sizning tug'ilgan kuningiz", "ts": next_birthday["ts"]})
    if candidates:
        next_event = min(candidates, key=lambda c: c["ts"])
        next_event["seconds_left"] = max(0, next_event["ts"] - now)

    return {
        "vencoin": _vc_round(p["vencoin"]),
        "streak_days": streak_day,
        "raw_streak_days": streak_days,
        "last_checkin_ts": int(p["last_checkin_ts"]),
        "streak_freezes": int(p["streak_freezes"]),
        "freeze_max": botdb.FREEZE_MAX,
        "freeze_price": botdb.FREEZE_PRICE,
        "next_reward": next_reward,
        "next_claim_in_sec": next_claim_in,
        "can_claim": next_claim_in == 0,
        "birthday": birthday,
        "birthday_locked": bool(p["birthday_locked"]),
        "first_name": (row[0] if row and row[0] else user.get("first_name", "")) or user.get("first_name", ""),
        "last_name": (row[1] if row else "") or "",
        "username": (row[2] if row else "") or user.get("username", ""),
        "allow_gifts": int(priv.get("allow_gifts", 1)),
        "notify_holidays": int(priv.get("notify_holidays", 1)),
        "public_birthday": int(priv.get("public_birthday", 1)),
        "holidays": holidays_out[:10],
        "next_birthday": next_birthday,
        "next_event": next_event,
        "has_session": has_session,
        "is_admin": is_admin_flag,
        **sub_fields,
    }


@router.post("/checkin")
async def checkin(user: dict = Depends(get_current_user)):
    uid = user["id"]
    await _require_session(uid)
    p = await bot_db.get_vencoin_profile(uid)
    now = int(time.time())
    elapsed = now - int(p["last_checkin_ts"])

    if elapsed < 86400:
        return {
            "status": "wait",
            "earned": 0,
            "new_balance": _vc_round(p["vencoin"]),
            "streak_days": ((int(p["streak_days"]) - 1) % 7) + 1 if int(p["streak_days"]) > 0 else 0,
            "freeze_used": False,
            "next_claim_in_sec": 86400 - elapsed,
        }

    freezes_used = 0
    freeze_used = False
    if elapsed < 172800:
        new_day = (int(p["streak_days"]) % 7) + 1
    elif elapsed < 259200 and int(p["streak_freezes"]) >= 1:
        new_day = (int(p["streak_days"]) % 7) + 1
        freezes_used = -1
        freeze_used = True
    else:
        new_day = 1

    reward = botdb.streak_reward(new_day)
    await bot_db.set_streak_state(uid, new_day, now, freezes_used)
    new_balance = await bot_db.add_vencoin(uid, reward)

    return {
        "status": "ok",
        "earned": reward,
        "new_balance": new_balance,
        "streak_days": new_day,
        "freeze_used": freeze_used,
        "next_claim_in_sec": 86400,
    }


@router.post("/buy-freeze")
async def buy_freeze(user: dict = Depends(get_current_user)):
    uid = user["id"]
    await _require_session(uid)
    p = await bot_db.get_vencoin_profile(uid)
    is_vip = await botdb.is_admin(uid)
    freezes = int(p["streak_freezes"])

    if not is_vip and freezes >= botdb.FREEZE_MAX:
        raise HTTPException(status_code=400, detail=f"Maksimum {botdb.FREEZE_MAX} ta muzlatgich!")

    new_balance = await bot_db.spend_vencoin(uid, botdb.FREEZE_PRICE)
    if new_balance is None:
        raise HTTPException(status_code=400, detail=f"Yetarli VenCoin yo'q! (−{botdb.FREEZE_PRICE} 🪙)")

    await bot_db.set_streak_freezes(uid, freezes + 1)
    return {
        "status": "ok",
        "new_balance": new_balance,
        "streak_freezes": freezes + 1,
        "price": botdb.FREEZE_PRICE,
    }


class BirthdayRequest(BaseModel):
    birthday: str
    first_name: Optional[str] = None
    last_name: Optional[str] = None


@router.post("/profile/birthday")
async def save_birthday(req: BirthdayRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]
    parsed = _parse_birthday(req.birthday)
    if not parsed:
        raise HTTPException(status_code=400, detail="Format: KK.OO yoki KK.OO.YYYY (masalan 25.12)")

    p = await bot_db.get_vencoin_profile(uid)
    if p["birthday_locked"]:
        raise HTTPException(status_code=400, detail="Tug'ilgan kun allaqachon saqlangan!")

    await bot_db.save_birthday_profile(
        uid,
        parsed,
        (req.first_name or "").strip()[:64] or None,
        (req.last_name or "").strip()[:64] or None,
    )
    new_balance = await bot_db.add_vencoin(uid, BIRTHDAY_REWARD)

    return {
        "status": "ok",
        "birthday": parsed,
        "reward": BIRTHDAY_REWARD,
        "new_balance": new_balance,
    }


class PrivacyToggleRequest(BaseModel):
    flag: str
    value: int


@router.post("/privacy/toggle")
async def privacy_toggle(req: PrivacyToggleRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]
    if req.flag not in _PRIVACY_FLAGS:
        raise HTTPException(status_code=400, detail="Noto'g'ri flag")
    value = 1 if req.value else 0
    await bot_db.set_privacy_flag(uid, req.flag, value)
    return {"status": "ok", "flag": req.flag, "value": value}


@router.get("/stats")
async def community_stats(user: dict = Depends(get_current_user)):
    try:
        return await bot_db.get_platform_stats()
    except Exception as e:
        logger.warning(f"platform stats failed: {e}")
        raise HTTPException(status_code=500, detail="Statistika yuklanmadi")
