"""Bridge to Vento bot's database.py — shares the same SQLite/Postgres DB."""
import os
import sys
import time
import logging

logger = logging.getLogger(__name__)

_VENTO_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "Vento")
)
if _VENTO_DIR not in sys.path:
    sys.path.insert(0, _VENTO_DIR)

# VENTO_DATA_DIR may be relative ("./data") — resolve against Vento dir,
# NOT the backend cwd, BEFORE database.py reads it at import time.
_vd = os.getenv("VENTO_DATA_DIR", "")
if _vd and not os.path.isabs(_vd):
    os.environ["VENTO_DATA_DIR"] = os.path.normpath(os.path.join(_VENTO_DIR, _vd))

import database as bot_db  # noqa: E402

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
SUPER_ADMIN_ID = int(os.getenv("SUPER_ADMIN_ID", "0") or 0)
SECOND_ADMIN_ID = int(os.getenv("SECOND_ADMIN_ID", "0") or 0)

FREEZE_PRICE = 15
FREEZE_MAX = 3
BIRTHDAY_SETUP_REWARD = 5

_admin_cache = {"ids": None, "ts": 0.0}


async def user_has_session(uid: int) -> bool:
    """Real session check shared by all routers (file + live client verify)."""
    try:
        from session_manager import verify_session_alive
        return bool(await verify_session_alive(uid))
    except Exception as e:
        logger.debug(f"verify_session_alive unavailable for {uid}: {e}")
        try:
            from session_manager import has_active_sessions
            return has_active_sessions(uid)
        except Exception:
            return True  # cannot verify — keep previous answer rather than break UX


async def is_admin(user_id: int) -> bool:
    if user_id in (SUPER_ADMIN_ID, SECOND_ADMIN_ID):
        return True
    now = time.time()
    if _admin_cache["ids"] is None or now - _admin_cache["ts"] > 300:
        try:
            admins = await bot_db.get_all_admins()
            _admin_cache["ids"] = {a["admin_id"] for a in admins}
        except Exception:
            _admin_cache["ids"] = set()
        _admin_cache["ts"] = now
    return user_id in _admin_cache["ids"]


def streak_reward(day: int) -> int:
    if day >= 7:
        return 3
    if day >= 5:
        return 2
    return 1


# ---------- Telegram Bot API helpers ----------

async def tg_send_message(chat_id, text: str, parse_mode: str = "HTML", reply_markup: dict = None) -> bool:
    if not BOT_TOKEN:
        return False
    try:
        import httpx
        payload = {"chat_id": int(chat_id), "text": (text or "")[:4000], "parse_mode": parse_mode}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=payload
            )
            return r.status_code == 200
    except Exception as e:
        logger.warning(f"tg_send_message({chat_id}) failed: {e}")
        return False


async def tg_user_reachable(user_id: int) -> bool:
    """Approximate Pyrogram get_chat via Bot API getChat."""
    if not BOT_TOKEN:
        return False
    try:
        import httpx
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(
                f"https://api.telegram.org/bot{BOT_TOKEN}/getChat",
                params={"chat_id": int(user_id)},
            )
            return r.status_code == 200
    except Exception:
        return False


async def send_support_log(category: str, text: str):
    """Mirror of utils/log_group.py send_admin_log via Bot API."""
    try:
        gid = await bot_db.get_system_stat("support_group_id")
        if not gid:
            return
        headers = {
            "birthday": "🎂 Tug'ilgan kunlar",
            "transfer": "🪙 O'tkazmalar va Sovg'alar",
            "security": "🛡 Xavfsizlik va Shikoyatlar",
            "system": "📢 Tizim e'lonlari",
        }
        await tg_send_message(int(gid), f"{headers.get(category, category)}\n\n{text}"[:4000])
    except Exception as e:
        logger.debug(f"support log failed ({category}): {e}")


async def resolve_receiver(raw: str):
    """Resolve @username or numeric id to a Telegram user id."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        return int(raw)
    uname = raw.lstrip("@")
    if not uname:
        return None
    try:
        import httpx
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(
                f"https://api.telegram.org/bot{BOT_TOKEN}/getChat",
                params={"chat_id": f"@{uname}"},
            )
            if r.status_code == 200:
                data = r.json()
                cid = (data.get("result") or {}).get("id")
                return int(cid) if cid else None
    except Exception:
        pass
    return None


async def check_receiver_allowed(sender_id: int, receiver_id: int):
    """Returns (ok, error_message)."""
    if receiver_id == sender_id:
        return False, "O'zingizga yubora olmaysiz!"
    known = await bot_db.get_known_user(receiver_id)
    if not known:
        return False, "Bu foydalanuvchi botga /start bosmagan yoki botni bloklagan."
    try:
        priv = await bot_db.get_privacy_settings(receiver_id)
        if not priv.get("allow_gifts", 1):
            return False, "Bu foydalanuvchi sovg'a/transfer qabul qilmaydi."
    except Exception:
        pass
    if not await tg_user_reachable(receiver_id):
        return False, "Bu foydalanuvchi botga /start bosmagan yoki botni bloklagan."
    return True, None
