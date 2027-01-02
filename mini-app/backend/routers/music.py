"""VentoMusic API — zero-disk recognition, search, lyrics & chat delivery.

- GET  /api/music/search?q=...        -> normalized track list (Deezer/iTunes)
- POST /api/music/recognize           -> multipart audio/video upload (max 8MB,
                                        in-memory) -> recognized track + lyrics
- GET  /api/music/lyrics?artist&title -> plain & synced LRC lyrics
- POST /api/music/send-to-chat        -> sends cover + lyrics/preview to the
                                        user's Telegram chat via the Vento bot

All audio is processed strictly in memory — nothing is written to disk.
"""
import logging
import os
import sys

import httpx
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query
from pydantic import BaseModel

from auth import get_current_user

logger = logging.getLogger(__name__)
router = APIRouter()

# Repo root + Vento dir on sys.path so `services.ventomusic_service` resolves
# both locally (D:\Vento-final) and on Railway (/app).
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_VENTO_DIR = os.path.join(_REPO_ROOT, "Vento")
for _p in (_REPO_ROOT, _VENTO_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# Guarded import — a broken service must NEVER crash the whole Mini App (502).
try:
    from services import ventomusic_service as vms  # noqa: E402
except Exception as e:  # noqa: BLE001
    logger.error(f"[VentoMusic] ventomusic_service import failed: {e}")
    vms = None


def _require_service():
    if vms is None:
        raise HTTPException(status_code=503, detail="VentoMusic service unavailable")
    return vms


@router.get("/search")
async def music_search(q: str = Query(..., min_length=1), limit: int = Query(8, ge=1, le=20)):
    svc = _require_service()
    results = await svc.search_tracks(q, limit)
    return {"query": q, "results": results}


@router.post("/recognize")
async def music_recognize(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Bo'sh fayl")
    svc = _require_service()
    if len(data) > svc.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio 8MB dan katta")

    track = await svc.recognize_audio_bytes(data)
    if not track:
        raise HTTPException(status_code=404, detail="Qo'shiq aniqlanmadi")

    lyrics = await svc.get_lyrics(track.get("artist", ""), track.get("title", ""))
    return {"track": track, "lyrics": lyrics}


@router.get("/lyrics")
async def music_lyrics(artist: str = Query(..., min_length=1), title: str = Query(..., min_length=1)):
    svc = _require_service()
    lyrics = await svc.get_lyrics(artist, title)
    if not lyrics:
        raise HTTPException(status_code=404, detail="Matn topilmadi")
    return lyrics


class SendToChatRequest(BaseModel):
    title: str
    artist: str = ""
    album: str = ""
    cover_url: str = ""
    preview_url: str = ""
    lyrics: str = ""


@router.post("/send-to-chat")
async def music_send_to_chat(req: SendToChatRequest, user: dict = Depends(get_current_user)):
    """Send track cover + lyrics/preview to the user's Telegram chat via the bot."""
    svc = _require_service()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise HTTPException(status_code=500, detail="BOT_TOKEN sozlanmagan")
    api = f"https://api.telegram.org/bot{token}"
    chat_id = int(user["id"])

    _artist = req.artist or "Noma'lum"
    caption = (
        f"🎵 <b>{req.title}</b>\n"
        f"🎤 {_artist}\n"
        f"💿 {req.album or '—'}"
    )
    if req.lyrics:
        snippet = req.lyrics.strip()[:800]
        caption += f"\n\n📜 <i>{snippet}{'...' if len(req.lyrics.strip()) > 800 else ''}</i>"

    async with httpx.AsyncClient(timeout=30) as client:
        # 1) Cover photo (if available)
        if req.cover_url:
            try:
                await client.post(f"{api}/sendPhoto", json={
                    "chat_id": chat_id,
                    "photo": req.cover_url,
                    "caption": caption,
                    "parse_mode": "HTML",
                })
            except Exception as e:
                logger.warning(f"[VentoMusic API] cover send failed: {e}")
        else:
            await client.post(f"{api}/sendMessage", json={
                "chat_id": chat_id,
                "text": caption,
                "parse_mode": "HTML",
            })

        # 2) Preview audio (in-memory fetch, zero-disk)
        if req.preview_url:
            try:
                async with client.stream("GET", req.preview_url) as r:
                    if r.status_code == 200:
                        chunks = []
                        total = 0
                        async for chunk in r.aiter_bytes(65536):
                            total += len(chunk)
                            if total > svc.MAX_AUDIO_BYTES:
                                break
                            chunks.append(chunk)
                        audio_bytes = b"".join(chunks)
                        if audio_bytes:
                            await client.post(
                                f"{api}/sendAudio",
                                data={
                                    "chat_id": str(chat_id),
                                    "title": req.title,
                                    "performer": req.artist or "",
                                    "caption": f"🎧 {req.title} — {req.artist or ''}",
                                },
                                files={"audio": ("preview.mp3", audio_bytes, "audio/mpeg")},
                            )
            except Exception as e:
                logger.warning(f"[VentoMusic API] preview send failed: {e}")

    return {"status": "ok"}
