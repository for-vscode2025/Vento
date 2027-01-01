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

_VENTO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "Vento"))
if _VENTO_DIR not in sys.path:
    sys.path.insert(0, _VENTO_DIR)

from services import ventomusic_service as vms  # noqa: E402


@router.get("/search")
async def music_search(q: str = Query(..., min_length=1), limit: int = Query(8, ge=1, le=20)):
    results = await vms.search_tracks(q, limit)
    return {"query": q, "results": results}


@router.post("/recognize")
async def music_recognize(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Bo'sh fayl")
    if len(data) > vms.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="Audio 8MB dan katta")

    track = await vms.recognize_audio_bytes(data)
    if not track:
        raise HTTPException(status_code=404, detail="Qo'shiq aniqlanmadi")

    lyrics = await vms.get_lyrics(track.get("artist", ""), track.get("title", ""))
    return {"track": track, "lyrics": lyrics}


@router.get("/lyrics")
async def music_lyrics(artist: str = Query(..., min_length=1), title: str = Query(..., min_length=1)):
    lyrics = await vms.get_lyrics(artist, title)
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
                            if total > vms.MAX_AUDIO_BYTES:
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
