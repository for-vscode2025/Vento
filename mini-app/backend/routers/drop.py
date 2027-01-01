"""VentoDrop API — zero-disk PIN-protected transfer for the iOS 26 Mini App.

- GET  /api/drop/{code}          -> safe metadata only (no file_id / pin_hash)
- POST /api/drop/{code}/unlock   -> {"pin": "..."} + Telegram initData;
                                    verifies PIN (3-attempt lock) and triggers
                                    the bot to send the file_id to the user's chat.

The drops SQLite DB is shared with the Vento bot (Vento/services/ventodrop_service.py).
"""
import logging
import os
import sys

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter()

# Share the Vento bot's VentoDrop service (single source of truth for the DB)
_VENTO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "Vento"))
if _VENTO_DIR not in sys.path:
    sys.path.insert(0, _VENTO_DIR)

from services import ventodrop_service as vd  # noqa: E402


class UnlockRequest(BaseModel):
    pin: str


@router.get("/{code}")
async def drop_meta(code: str, user: dict = Depends(get_current_user)):
    meta = await vd.get_drop_meta(code)
    if meta is None:
        raise HTTPException(status_code=404, detail="Drop topilmadi yoki muddati o'tgan")
    return meta


async def _bot_send_file(user_id: int, drop: dict) -> None:
    """Trigger the Vento bot to deliver the drop payload via file_id (zero-disk)."""
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN sozlanmagan")
    api = f"https://api.telegram.org/bot{token}"
    media_type = drop.get("media_type") or "text"
    file_id = drop.get("file_id")
    file_name = drop.get("file_name") or ""
    caption = f"📦 <b>VentoDrop</b> — {file_name}" if file_name else "📦 <b>VentoDrop</b>"

    async with httpx.AsyncClient(timeout=30) as client:
        if media_type == "document" and file_id:
            await client.post(f"{api}/sendDocument", json={
                "chat_id": user_id, "document": file_id,
                "caption": caption, "parse_mode": "HTML",
            })
        elif media_type == "photo" and file_id:
            await client.post(f"{api}/sendPhoto", json={
                "chat_id": user_id, "photo": file_id,
                "caption": caption, "parse_mode": "HTML",
            })
        elif media_type == "video" and file_id:
            await client.post(f"{api}/sendVideo", json={
                "chat_id": user_id, "video": file_id,
                "caption": caption, "parse_mode": "HTML",
            })
        elif media_type == "audio" and file_id:
            await client.post(f"{api}/sendAudio", json={
                "chat_id": user_id, "audio": file_id,
                "caption": caption, "parse_mode": "HTML",
            })
        elif media_type == "voice" and file_id:
            await client.post(f"{api}/sendVoice", json={
                "chat_id": user_id, "voice": file_id,
                "caption": caption, "parse_mode": "HTML",
            })
        elif media_type == "animation" and file_id:
            await client.post(f"{api}/sendAnimation", json={
                "chat_id": user_id, "animation": file_id,
                "caption": caption, "parse_mode": "HTML",
            })
        elif media_type == "video_note" and file_id:
            await client.post(f"{api}/sendVideoNote", json={
                "chat_id": user_id, "video_note": file_id,
            })
        elif media_type == "sticker" and file_id:
            await client.post(f"{api}/sendSticker", json={
                "chat_id": user_id, "sticker": file_id,
            })
        else:
            text = drop.get("text_content") or "(bo'sh)"
            await client.post(f"{api}/sendMessage", json={
                "chat_id": user_id,
                "text": f"📦 <b>VentoDrop matni:</b>\n\n{text}",
                "parse_mode": "HTML",
            })


@router.post("/{code}/unlock")
async def drop_unlock(code: str, body: UnlockRequest, user: dict = Depends(get_current_user)):
    status, drop = await vd.verify_and_get_drop(code, body.pin)
    if status == "ok" and drop:
        try:
            await _bot_send_file(int(user["id"]), drop)
        except Exception as e:
            logger.error(f"[VentoDrop API] bot delivery failed for {user.get('id')}: {e}")
            raise HTTPException(status_code=502, detail="Faylni yetkazib bo'lmadi")
        return {"ok": True, "burned": bool(drop.get("burned"))}
    if status == "invalid_pin":
        raise HTTPException(status_code=403, detail="PIN noto'g'ri")
    if status == "locked":
        raise HTTPException(status_code=423, detail="Drop xavfsizlik uchun bloklandi")
    raise HTTPException(status_code=404, detail="Drop topilmadi yoki muddati o'tgan")
