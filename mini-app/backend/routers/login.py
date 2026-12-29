
import os
import sys
import time
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
from db import get_pool, ensure_mini_app_tables

_VENTO_DIR = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", "Vento")
)
if _VENTO_DIR not in sys.path:
    sys.path.insert(0, _VENTO_DIR)

logger = logging.getLogger(__name__)
router = APIRouter()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")


async def _real_has_session(uid: int) -> bool:
    """DB row is not enough — verify the .session file exists and the
    userbot client can actually connect. Stale rows/files are cleaned up."""
    try:
        from session_manager import verify_session_alive
        return await verify_session_alive(uid)
    except Exception as e:
        logger.debug(f"verify_session_alive unavailable for {uid}: {e}")
        try:
            from session_manager import has_active_sessions
            return has_active_sessions(uid)
        except Exception:
            return True  # cannot verify — keep DB answer rather than break login


async def _cleanup_stale_session_row(pool, uid: int) -> None:
    """Remove stale user_sessions DB row when real session is dead/missing."""
    try:
        await pool.execute("DELETE FROM user_sessions WHERE user_id = $1", uid)
        await pool.execute(
            "UPDATE login_sessions SET step = 'idle', updated_at = $1 WHERE user_id = $2",
            int(time.time()), uid,
        )
        logger.info(f"Stale user_sessions row cleaned for {uid}")
    except Exception as e:
        logger.debug(f"stale session cleanup failed {uid}: {e}")


class SendCodeRequest(BaseModel):
    phone: str


class VerifyCodeRequest(BaseModel):
    phone: str
    code: str
    phone_code_hash: str


@router.get("/status")
async def login_status(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()
    await ensure_mini_app_tables(pool)

    row = await pool.fetchrow(
        "SELECT step, phone, updated_at FROM login_sessions WHERE user_id = $1",
        uid
    )

    session_row = None
    try:
        session_row = await pool.fetchrow(
            "SELECT user_id FROM user_sessions WHERE user_id = $1",
            uid
        )
    except Exception:
        pass

    # Real session state: user_sessions row alone is unreliable — users who
    # linked via the bot flow have a valid .session file but no DB row.
    has_session = await _real_has_session(uid)
    if session_row and not has_session:
        await _cleanup_stale_session_row(pool, uid)
    step = row["step"] if row else "idle"
    phone = row["phone"] if row else None

    return {
        "has_session": has_session,
        "step": step,
        "phone": phone,
        "updated_at": row["updated_at"] if row else 0,
    }


@router.post("/request")
async def request_login(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()
    await ensure_mini_app_tables(pool)

    try:
        session_row = await pool.fetchrow(
            "SELECT user_id FROM user_sessions WHERE user_id = $1", uid
        )
        if session_row:
            if await _real_has_session(uid):
                return {"status": "already_connected", "message": "Sessiya allaqachon ulangan!"}
            await _cleanup_stale_session_row(pool, uid)
    except Exception:
        pass

    await pool.execute("""
        INSERT INTO pending_approvals (user_id, created_at)
        VALUES ($1, $2)
        ON CONFLICT (user_id) DO UPDATE SET created_at = EXCLUDED.created_at
    """, uid, int(time.time()))

    await pool.execute("""
        INSERT INTO login_sessions (user_id, step, created_at, updated_at)
        VALUES ($1, 'requested', $2, $2)
        ON CONFLICT (user_id) DO UPDATE SET step = 'requested', updated_at = EXCLUDED.updated_at
    """, uid, int(time.time()))

    try:
        import httpx
        bot_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        msg = (
            "🔐 <b>Mini-App orqali sessiya ulash so'rovi</b>\n\n"
            "Akkauntingizni Vento botiga ulash uchun quyidagi tugmani bosing va ko'rsatmalarga amal qiling."
        )
        async with httpx.AsyncClient() as client:
            await client.post(bot_url, json={
                "chat_id": uid,
                "text": msg,
                "parse_mode": "HTML",
                "reply_markup": {
                    "inline_keyboard": [[
                        {"text": "🔗 Sessiya Ulash", "callback_data": "miniapp_login_start"}
                    ]]
                }
            }, timeout=10)
    except Exception as e:
        logger.warning(f"Login notification send error for {uid}: {e}")

    return {
        "status": "requested",
        "message": "Botga o'ting va 'Sessiya Ulash' tugmasini bosing!"
    }


@router.get("/check")
async def check_login(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()
    await ensure_mini_app_tables(pool)

    # Real session check — DB row optional (bot-login users have no row)
    has_session = await _real_has_session(uid)
    if has_session:
        try:
            await pool.execute("""
                INSERT INTO user_sessions (user_id, session_str, created_at)
                VALUES ($1, '', $2)
                ON CONFLICT (user_id) DO NOTHING
            """, uid, int(time.time()))
        except Exception:
            pass
        await pool.execute(
            "UPDATE login_sessions SET step = 'connected', updated_at = $1 WHERE user_id = $2",
            int(time.time()), uid
        )
        return {"status": "connected", "has_session": True}

    row = await pool.fetchrow(
        "SELECT step, updated_at FROM login_sessions WHERE user_id = $1", uid
    )

    step = row["step"] if row else "idle"
    return {"status": step, "has_session": False}


@router.delete("/session")
async def logout_session(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()
    await ensure_mini_app_tables(pool)

    try:
        await pool.execute("DELETE FROM user_sessions WHERE user_id = $1", uid)
    except Exception as e:
        logger.warning(f"Delete user_sessions error for {uid}: {e}")

    await pool.execute(
        "UPDATE login_sessions SET step = 'idle', session_str = NULL, updated_at = $1 WHERE user_id = $2",
        int(time.time()), uid
    )

    try:
        import httpx
        bot_url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
        async with httpx.AsyncClient() as client:
            await client.post(bot_url, json={
                "chat_id": uid,
                "text": "🔓 <b>Sessiya o'chirildi</b>\n\nSiz Mini-App orqali akkauntingizni uzatdingiz. Qayta ulash uchun /start bosing.",
                "parse_mode": "HTML"
            }, timeout=10)
    except Exception as e:
        logger.warning(f"Logout notification error for {uid}: {e}")

    return {"status": "disconnected", "message": "Sessiya muvaffaqiyatli o'chirildi!"}
