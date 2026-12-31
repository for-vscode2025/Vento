"""VentoTV — zero-disk live HLS TV channels.

- GET /channels            -> active channels grouped by category
- GET /stream/{id}.m3u8    -> stateless HLS relay (playlist rewrite, no disk)
- GET /proxy?u=<url>       -> segment/key passthrough streaming (no disk)
"""
import asyncio
import logging
import re
import time
import urllib.parse
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse, Response

from auth import get_current_user
from botdb import bot_db

logger = logging.getLogger(__name__)
router = APIRouter()

CORS_HEADERS = {"Access-Control-Allow-Origin": "*"}
M3U8_CT = "application/vnd.apple.mpegurl"

_http = httpx.AsyncClient(
    timeout=httpx.Timeout(15.0, connect=8.0),
    follow_redirects=True,
    headers={"User-Agent": "VentoTV/1.0 (+https://t.me)"},
)


@router.get("/channels")
async def list_channels(user: dict = Depends(get_current_user)):
    channels = await bot_db.get_ventotv_channels(active_only=True)
    grouped = {}
    for ch in channels:
        grouped.setdefault(ch["category"] or "Jahon", []).append({
            "id": ch["id"],
            "name": ch["name"],
            "category": ch["category"],
            "logo_emoji": ch["logo_emoji"],
            "sort_order": ch["sort_order"],
            "stream_url": f"/api/ventotv/stream/{ch['id']}.m3u8",
            "direct_url": ch["stream_url"] if ch["stream_url"].startswith("https://") else None,
        })
    categories = [
        {"name": cat, "channels": items}
        for cat, items in sorted(grouped.items(), key=lambda kv: min(c["sort_order"] for c in kv[1]))
    ]
    return {"categories": categories, "total": len(channels)}


def _proxy_url(upstream: str) -> str:
    return f"/api/ventotv/proxy?u={urllib.parse.quote(upstream, safe='')}"


def _rewrite_m3u8(text: str, base_url: str) -> str:
    """Rewrite relative URIs (segments, keys, sub-playlists) to proxy URLs."""
    out_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        if stripped.startswith("#"):
            # Rewrite URI="..." attributes (e.g. EXT-X-KEY, EXT-X-MAP)
            def _sub_uri(m):
                uri = m.group(1)
                if uri.startswith("/"):
                    abs_uri = urllib.parse.urljoin(base_url, uri)
                elif uri.startswith("http://") or uri.startswith("https://"):
                    abs_uri = uri
                else:
                    abs_uri = urllib.parse.urljoin(base_url, uri)
                return f'URI="{_proxy_url(abs_uri)}"'
            line = re.sub(r'URI="([^"]+)"', _sub_uri, line)
            out_lines.append(line)
            continue
        # Plain URI line (segment or sub-playlist)
        if stripped.startswith("http://") or stripped.startswith("https://"):
            abs_uri = stripped
        else:
            abs_uri = urllib.parse.urljoin(base_url, stripped)
        out_lines.append(_proxy_url(abs_uri))
    return "\n".join(out_lines) + "\n"


@router.get("/stream/{channel_id}.m3u8")
async def stream_playlist(channel_id: int, user: dict = Depends(get_current_user)):
    ch = await bot_db.get_ventotv_channel(channel_id)
    if not ch or not ch.get("is_active"):
        raise HTTPException(status_code=404, detail="Kanal topilmadi")
    upstream = ch["stream_url"]
    try:
        r = await _http.get(upstream)
    except Exception as e:
        logger.warning(f"VentoTV upstream fetch failed {channel_id}: {e}")
        raise HTTPException(status_code=502, detail="Strim serveriga ulanib bo'lmadi")
    if r.status_code != 200:
        raise HTTPException(status_code=502, detail=f"Strim xato: HTTP {r.status_code}")
    body = _rewrite_m3u8(r.text, str(r.url))
    return Response(
        content=body,
        media_type=M3U8_CT,
        headers={**CORS_HEADERS, "Cache-Control": "no-store"},
    )


# ---------- Vento TV 24/7 virtual channel (YouTube playlist, zero-disk) ----------

_yt_stream_cache = {}  # youtube_url -> (direct_url, expiry_ts)
_YT_CACHE_TTL = 3 * 3600


async def _resolve_youtube_stream(youtube_url: str) -> Optional[str]:
    """Resolve a YouTube URL to a direct playable stream via yt-dlp -g (cached 3h)."""
    cached = _yt_stream_cache.get(youtube_url)
    if cached and cached[1] > time.time():
        return cached[0]
    try:
        proc = await asyncio.create_subprocess_exec(
            "yt-dlp", "-g", "-f", "best[height<=720][ext=mp4]/best[height<=720]/best",
            "--no-playlist", youtube_url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=90)
        if proc.returncode == 0:
            url = stdout.decode().strip().split("\n")[0].strip()
            if url.startswith("http"):
                _yt_stream_cache[youtube_url] = (url, time.time() + _YT_CACHE_TTL)
                return url
        logger.warning(f"yt-dlp -g failed for {youtube_url[:60]}: {stderr.decode()[:200]}")
    except Exception as e:
        logger.warning(f"yt-dlp resolve error: {e}")
    return None


@router.get("/vento-live")
async def vento_live(user: dict = Depends(get_current_user)):
    """Synchronized 24/7 broadcast: every viewer gets the same item + seek offset."""
    items = await bot_db.get_ventotv_playlist(active_only=True)
    items = [i for i in items if i.get("duration_sec", 0) > 0]
    if not items:
        raise HTTPException(status_code=404, detail="Vento TV pleylisti bo'sh")

    total = sum(i["duration_sec"] for i in items)
    t = int(time.time()) % total
    acc = 0
    current = items[-1]
    seek = 0
    for idx, it in enumerate(items):
        if t < acc + it["duration_sec"]:
            current = it
            seek = t - acc
            break
        acc += it["duration_sec"]
    next_item = items[(items.index(current) + 1) % len(items)]

    stream_url = await _resolve_youtube_stream(current["youtube_url"])
    if not stream_url:
        raise HTTPException(status_code=502, detail="Video streami aniqlanmadi")

    return {
        "id": f"vento-live-{current['id']}",
        "title": current["title"],
        "youtube_url": current["youtube_url"],
        "stream_url": stream_url,
        "is_hls": ".m3u8" in stream_url.split("?")[0],
        "seek_seconds": seek,
        "duration_sec": current["duration_sec"],
        "next_title": next_item["title"],
        "queue_size": len(items),
    }


@router.get("/proxy")
async def proxy_passthrough(u: str = Query(..., min_length=8, max_length=2048)):
    """Stateless passthrough for HLS segments/keys/sub-playlists. Zero disk."""
    if not (u.startswith("http://") or u.startswith("https://")):
        raise HTTPException(status_code=400, detail="Faqat http/https URL")
    try:
        req = _http.build_request("GET", u)
        resp = await _http.send(req, stream=True)
    except Exception as e:
        logger.warning(f"VentoTV proxy failed {u[:120]}: {e}")
        raise HTTPException(status_code=502, detail="Strim segmenti yuklanmadi")

    if resp.status_code != 200:
        await resp.aclose()
        raise HTTPException(status_code=resp.status_code, detail="Strim xato")

    content_type = resp.headers.get("content-type", "application/octet-stream")

    # Nested playlists: rewrite their URIs as well (playlists are tiny, segments stream)
    if "mpegurl" in content_type.lower() or "m3u8" in content_type.lower() or u.split("?")[0].endswith(".m3u8"):
        try:
            text = await resp.aread()
            await resp.aclose()
            body = _rewrite_m3u8(text.decode("utf-8", errors="replace"), str(resp.url))
            return Response(
                content=body,
                media_type=M3U8_CT,
                headers={**CORS_HEADERS, "Cache-Control": "no-store"},
            )
        except Exception as e:
            logger.warning(f"VentoTV sub-playlist rewrite failed {u[:120]}: {e}")
            await resp.aclose()
            raise HTTPException(status_code=502, detail="Playlist qayta yozilmadi")

    async def _gen():
        try:
            async for chunk in resp.aiter_bytes(chunk_size=64 * 1024):
                yield chunk
        finally:
            await resp.aclose()

    return StreamingResponse(
        _gen(),
        media_type=content_type,
        headers={
            **CORS_HEADERS,
            "Cache-Control": "no-store",
            "Access-Control-Allow-Headers": "*",
        },
    )
