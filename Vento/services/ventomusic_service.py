"""VentoMusic service — zero-disk Shazam-style recognition, search & lyrics.

- recognize_audio_bytes(): in-memory Shazam (shazamio) recognition
- search_tracks(): Deezer Search API with iTunes fallback
- get_lyrics(): LRCLIB plain + synced (LRC) lyrics

All APIs are free, no API keys required. All audio is processed strictly
in memory (BytesIO) — nothing is ever written to disk.
"""
import asyncio
import io
import logging
import time
from typing import Optional, Dict, List

import aiohttp

logger = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 8 * 1024 * 1024  # 8MB hard cap for recognition uploads

# ---------- In-memory TTL cache (max 200 items, 1h TTL) ----------
_CACHE: Dict[str, tuple] = {}  # key -> (expires_ts, value)
_CACHE_MAX = 200
_CACHE_TTL = 3600


def _cache_get(key: str):
    item = _CACHE.get(key)
    if not item:
        return None
    exp, val = item
    if time.time() > exp:
        _CACHE.pop(key, None)
        return None
    return val


def _cache_set(key: str, value):
    if len(_CACHE) >= _CACHE_MAX:
        # Evict oldest entries
        for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:50]:
            _CACHE.pop(k, None)
    _CACHE[key] = (time.time() + _CACHE_TTL, value)


# ---------- Shazam recognition (in-memory bytes) ----------

_SHAZAMIO_INSTALL_ATTEMPTED = False


def _ensure_shazamio():
    """Return the Shazam class, lazily importing — and if missing, attempting a
    one-time runtime `pip install` so the server self-heals without manual steps.

    NEVER raises: any failure returns None so the host app stays up.
    """
    global _SHAZAMIO_INSTALL_ATTEMPTED
    try:
        from shazamio import Shazam
        return Shazam
    except Exception as e:
        logger.warning(f"[VentoMusic] shazamio import failed: {e}")

    if _SHAZAMIO_INSTALL_ATTEMPTED:
        return None
    _SHAZAMIO_INSTALL_ATTEMPTED = True

    # Best-effort self-install (works on Railway / venv / --user site-packages)
    try:
        import subprocess
        import sys
        pkgs = ["shazamio"]
        if sys.version_info >= (3, 13):
            pkgs.append("audioop-lts")
        logger.info(f"[VentoMusic] auto-installing shazamio: {pkgs}")
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", *pkgs],
            timeout=180,
            check=False,
        )
        from shazamio import Shazam
        logger.info("[VentoMusic] shazamio auto-install succeeded")
        return Shazam
    except Exception as e:
        logger.error(f"[VentoMusic] shazamio auto-install failed: {e}")
        return None


async def recognize_audio_bytes(audio_bytes: bytes) -> Optional[dict]:
    """Identify a song from in-memory audio bytes via shazamio.

    Returns normalized dict or None. Never touches disk.
    """
    if not audio_bytes:
        return None
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        audio_bytes = audio_bytes[:MAX_AUDIO_BYTES]

    # Lazy, crash-proof import with one-time runtime auto-install fallback.
    # Run in a thread so a slow `pip install` never blocks the event loop.
    Shazam = await asyncio.to_thread(_ensure_shazamio)
    if Shazam is None:
        return None

    try:
        shazam = Shazam()
        # shazamio accepts bytes-like audio directly (in-memory)
        result = await shazam.recognize(audio_bytes)
    except Exception as e:
        logger.warning(f"[VentoMusic] shazam recognize failed: {e}")
        return None

    try:
        track = (result or {}).get("track") or {}
        title = track.get("title")
        artist = track.get("subtitle") or track.get("artist")
        if not title:
            return None

        album = ""
        cover_url = ""
        preview_url = ""
        shazam_track_id = str(track.get("key") or track.get("id") or "")

        # Cover art (highest resolution available)
        images = track.get("images") or {}
        cover_url = (
            images.get("coverart")
            or images.get("coverarthq")
            or images.get("coverart_300")
            or ""
        )

        # Album + preview URL from hub actions
        for action in track.get("hub", {}).get("actions", []) or []:
            uri = action.get("uri") or ""
            if action.get("type") == "browse" or "album" in uri:
                album = album or action.get("title") or ""
            if action.get("type") == "play" or uri.endswith(".mp3"):
                preview_url = preview_url or uri

        # Fallback preview from actions list
        if not preview_url:
            for action in track.get("hub", {}).get("actions", []) or []:
                uri = action.get("uri") or ""
                if uri.startswith("http") and ("audio" in uri or uri.endswith(".mp3")):
                    preview_url = uri
                    break

        return {
            "id": shazam_track_id or f"shazam_{title}_{artist}",
            "title": title,
            "artist": artist or "Noma'lum",
            "album": album,
            "cover_url": cover_url,
            "preview_url": preview_url,
            "duration": 0,
            "source": "shazam",
            "shazam_track_id": shazam_track_id,
        }
    except Exception as e:
        logger.warning(f"[VentoMusic] shazam parse failed: {e}")
        return None


# ---------- Search: Deezer -> iTunes fallback ----------

async def _search_deezer(query: str, limit: int) -> List[dict]:
    url = "https://api.deezer.com/search"
    params = {"q": query, "limit": limit}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url, params=params) as r:
            if r.status != 200:
                return []
            data = await r.json()
    out = []
    for t in (data.get("data") or [])[:limit]:
        out.append({
            "id": f"dz_{t.get('id')}",
            "title": t.get("title", "Unknown"),
            "artist": (t.get("artist") or {}).get("name", "Unknown"),
            "album": (t.get("album") or {}).get("title", ""),
            "cover_url": (t.get("album") or {}).get("cover_xl")
                         or (t.get("album") or {}).get("cover_big") or "",
            "preview_url": t.get("preview", ""),
            "duration": int(t.get("duration", 0) or 0),
            "source": "deezer",
        })
    return out


async def _search_itunes(query: str, limit: int) -> List[dict]:
    url = "https://itunes.apple.com/search"
    params = {"term": query, "media": "music", "entity": "song", "limit": limit}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url, params=params) as r:
            if r.status != 200:
                return []
            data = await r.json()
    out = []
    for t in (data.get("results") or [])[:limit]:
        dur_ms = t.get("trackTimeMillis") or 0
        out.append({
            "id": f"it_{t.get('trackId')}",
            "title": t.get("trackName", "Unknown"),
            "artist": t.get("artistName", "Unknown"),
            "album": t.get("collectionName", ""),
            "cover_url": (t.get("artworkUrl100") or "").replace("100x100bb", "600x600bb"),
            "preview_url": t.get("previewUrl", ""),
            "duration": int(dur_ms / 1000),
            "source": "itunes",
        })
    return out


async def search_tracks(query: str, limit: int = 8) -> List[dict]:
    """Search tracks via Deezer, fallback to iTunes. Cached 1h."""
    query = (query or "").strip()
    if not query:
        return []
    cache_key = f"search:{query.lower()}:{limit}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    results: List[dict] = []
    try:
        results = await _search_deezer(query, limit)
    except Exception as e:
        logger.warning(f"[VentoMusic] deezer search failed: {e}")
    if not results:
        try:
            results = await _search_itunes(query, limit)
        except Exception as e:
            logger.warning(f"[VentoMusic] itunes search failed: {e}")

    _cache_set(cache_key, results)
    return results


# ---------- Lyrics: LRCLIB ----------

async def get_lyrics(artist: str, title: str) -> Optional[dict]:
    """Fetch plain + synced (LRC) lyrics from LRCLIB. Cached 1h."""
    artist = (artist or "").strip()
    title = (title or "").strip()
    if not artist or not title:
        return None
    cache_key = f"lyrics:{artist.lower()}:{title.lower()}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached

    params = {"artist_name": artist, "track_name": title}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
            async with s.get("https://lrclib.net/api/get", params=params) as r:
                if r.status == 404:
                    _cache_set(cache_key, None)
                    return None
                if r.status != 200:
                    return None
                data = await r.json()
    except Exception as e:
        logger.warning(f"[VentoMusic] lrclib failed: {e}")
        return None

    plain = data.get("plainLyrics") or ""
    synced = data.get("syncedLyrics") or ""
    if not plain and not synced:
        return None

    result = {
        "plain_lyrics": plain,
        "synced_lyrics": synced,
        "artist": data.get("artistName") or artist,
        "title": data.get("trackName") or title,
        "album": data.get("albumName") or "",
        "duration": data.get("duration") or 0,
    }
    _cache_set(cache_key, result)
    return result


def parse_lrc(synced_lyrics: str):
    """Parse LRC text into [(time_seconds, text), ...]."""
    import re
    out = []
    if not synced_lyrics:
        return out
    for line in synced_lyrics.splitlines():
        m = re.match(r"\[(\d+):(\d+(?:\.\d+)?)\](.*)", line.strip())
        if not m:
            continue
        mins = int(m.group(1))
        secs = float(m.group(2))
        text = m.group(3).strip()
        out.append((mins * 60 + secs, text))
    out.sort(key=lambda x: x[0])
    return out
