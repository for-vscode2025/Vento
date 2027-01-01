"""VentoEnhance API — zero-disk photo enhancement for the iOS 26 Mini App.

- POST /api/enhance  (multipart: file, mode, send_hd?)
    * file: image upload, max 10MB
    * mode: pro | hdr | ai_hd
    * send_hd: if "1"/"true", also sends the uncompressed HD copy to the
      user's Telegram chat via the Vento bot (file_id-free, direct upload).
    * Returns the enhanced JPEG bytes with metadata headers.

All processing is in-memory via Vento/services/ventoenhance_service.py.
"""
import logging
import os
import sys

import httpx
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import Response

from auth import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter()

_VENTO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "Vento"))
if _VENTO_DIR not in sys.path:
    sys.path.insert(0, _VENTO_DIR)

from services import ventoenhance_service as ve  # noqa: E402

MAX_UPLOAD = 10 * 1024 * 1024


async def _bot_send_hd(user_id: int, data: bytes, mode: str) -> None:
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("BOT_TOKEN sozlanmagan")
    api = f"https://api.telegram.org/bot{token}"
    async with httpx.AsyncClient(timeout=60) as client:
        await client.post(f"{api}/sendDocument", data={
            "chat_id": str(user_id),
            "caption": f"🖼 <b>VentoEnhance HD</b> — {mode} (siqilmagan)",
            "parse_mode": "HTML",
        }, files={
            "document": (f"VentoEnhance_{user_id}.jpg", data, "image/jpeg"),
        })


@router.post("")
async def enhance(
    file: UploadFile = File(...),
    mode: str = Form("pro"),
    send_hd: str = Form(""),
    user: dict = Depends(get_current_user),
):
    mode = (mode or "pro").strip().lower()
    if mode not in ve.MODES:
        raise HTTPException(status_code=400, detail="mode: pro | hdr | ai_hd")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Bo'sh fayl")
    if len(data) > MAX_UPLOAD:
        raise HTTPException(status_code=413, detail="Rasm 10MB dan katta")

    try:
        out_bytes, meta = await ve.enhance_image(data, mode)
    except ve.EnhanceError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[VentoEnhance API] error: {e}")
        raise HTTPException(status_code=500, detail="VentoEnhance xatosi")

    if send_hd.lower() in ("1", "true", "yes"):
        try:
            await _bot_send_hd(int(user["id"]), out_bytes, mode)
        except Exception as e:
            logger.warning(f"[VentoEnhance API] HD send failed: {e}")

    return Response(
        content=out_bytes,
        media_type="image/jpeg",
        headers={
            "X-Enhance-Mode": meta.get("mode_used", mode),
            "X-Original-Size": str(meta.get("original_size", 0)),
            "X-New-Size": str(meta.get("new_size", 0)),
            "X-Width": str(meta.get("width", 0)),
            "X-Height": str(meta.get("height", 0)),
        },
    )
