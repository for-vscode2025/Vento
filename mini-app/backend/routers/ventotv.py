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

import aiohttp
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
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


# ---------- Multi-source failover: iptv-org Uzbekistan + health probe ----------

IPTV_ORG_UZ = "https://iptv-org.github.io/iptv/countries/uz.m3u8"
_iptv_cache = {"ts": 0.0, "by_name": {}}
_IPTV_TTL = 6 * 3600

# name (lowercased) -> iptv-org tvg-name keywords to match
_CHANNEL_ALIASES = {
    "sevimli tv": ["sevimli"],
    "zor tv": ["zor tv", "zorro", "zor"],
    "my5": ["my5"],
    "milliy tv": ["milliy"],
    "sport tv": ["sport uz", "sport tv", "sport"],
    "sport uz": ["sport uz", "sport"],
    "o'zbekiston 24": ["o'zbekiston 24", "ozbekiston 24", "uz24", "o'zbekiston"],
    "ozbekiston 24": ["o'zbekiston 24", "ozbekiston 24", "uz24", "o'zbekiston"],
    "kinoteatr": ["kinoteatr"],
    "yoshlar": ["yoshlar"],
    "toshkent": ["toshkent"],
    "ftv": ["ftv"],
    "biz tv": ["biz tv", "biztv"],
    "biz cinema": ["biz cinema", "cinema"],
    "biz music": ["biz music", "music"],
    "mimi tv (bolalar)": ["mimi"],
    "mimi tv": ["mimi"],
    "al jazeera english": ["al jazeera", "aljazeera"],
    "al zahra tv": ["al zahra", "alzahra"],
}


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9']", "", (s or "").lower())


async def _load_iptv_org_uz() -> dict:
    """Fetch iptv-org Uzbekistan playlist (cached 6h). Returns {norm_name: [urls]}."""
    if time.time() - _iptv_cache["ts"] < _IPTV_TTL and _iptv_cache["by_name"]:
        return _iptv_cache["by_name"]
    by_name = {}
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=15),
            headers={"User-Agent": "VentoTV/1.0"},
        ) as session:
            async with session.get(IPTV_ORG_UZ) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                text = await r.text()
        last_name = ""
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("#EXTINF"):
                # name is after the last comma
                last_name = line.rsplit(",", 1)[-1].strip()
            elif line and not line.startswith("#") and last_name:
                key = _norm_name(last_name)
                if key:
                    by_name.setdefault(key, []).append(line)
                last_name = ""
    except Exception as e:
        logger.warning(f"iptv-org UZ playlist fetch failed: {e}")
        # keep stale cache if any
        if _iptv_cache["by_name"]:
            return _iptv_cache["by_name"]
        return {}
    _iptv_cache["ts"] = time.time()
    _iptv_cache["by_name"] = by_name
    return by_name


def _extra_streams_for(ch: dict, by_name: dict) -> list:
    """Ordered extra HLS URLs for a channel from iptv-org UZ playlist."""
    name = (ch.get("name") or "").lower()
    aliases = _CHANNEL_ALIASES.get(name, [name])
    out = []
    for alias in aliases:
        key = _norm_name(alias)
        for k, urls in by_name.items():
            if key and (key in k or k in key):
                for u in urls:
                    if u.startswith("http") and u not in out:
                        out.append(u)
            if len(out) >= 3:
                return out
    return out[:3]


_probe_cache = {}  # channel_id -> (ts, [ordered_urls])
_PROBE_TTL = 180
_probe_sem = asyncio.Semaphore(8)


async def _probe_url(session: aiohttp.ClientSession, url: str) -> bool:
    """Lightweight health probe: HTTP 200 + #EXTM3U header, 2.5s timeout."""
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=2.5)) as r:
            if r.status != 200:
                return False
            chunk = await r.content.read(512)
            return chunk.lstrip().startswith(b"#EXTM3U")
    except Exception:
        return False


async def _channel_stream_urls(ch: dict) -> list:
    """Ordered, health-prioritized stream URLs for a channel (cached 180s)."""
    cid = ch.get("id")
    cached = _probe_cache.get(cid)
    if cached and time.time() - cached[0] < _PROBE_TTL:
        return cached[1]

    primary = ch.get("stream_url") or ""
    by_name = await _load_iptv_org_uz()
    extras = _extra_streams_for(ch, by_name)
    urls = []
    for u in [primary, *extras]:
        if u and u.startswith("http") and u not in urls:
            urls.append(u)
    urls = urls[:5]
    if not urls:
        return []

    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=3),
        headers={"User-Agent": "VentoTV/1.0"},
    ) as session:
        async def _probe(u):
            async with _probe_sem:
                return await _probe_url(session, u)
        results = await asyncio.gather(*[_probe(u) for u in urls])

    working = [u for u, ok in zip(urls, results) if ok]
    failed = [u for u, ok in zip(urls, results) if not ok]
    ordered = working + failed
    _probe_cache[cid] = (time.time(), ordered)
    return ordered


@router.get("/channels")
async def list_channels(user: dict = Depends(get_current_user)):
    channels = await bot_db.get_ventotv_channels(active_only=True)
    # Resolve multi-source URLs concurrently (cached 180s)
    url_lists = await asyncio.gather(*[_channel_stream_urls(ch) for ch in channels])
    grouped = {}
    for ch, urls in zip(channels, url_lists):
        grouped.setdefault(ch["category"] or "Jahon", []).append({
            "id": ch["id"],
            "name": ch["name"],
            "category": ch["category"],
            "logo_emoji": ch["logo_emoji"],
            "sort_order": ch["sort_order"],
            "stream_url": f"/api/ventotv/stream/{ch['id']}.m3u8",
            "direct_url": ch["stream_url"] if ch["stream_url"].startswith("https://") else None,
            "stream_urls": urls,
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
async def stream_playlist(channel_id: int, u: int = Query(0, ge=0, le=9), user: dict = Depends(get_current_user)):
    ch = await bot_db.get_ventotv_channel(channel_id)
    if not ch or not ch.get("is_active"):
        raise HTTPException(status_code=404, detail="Kanal topilmadi")
    # Silent multi-source failover: try health-ordered URLs until one works
    urls = await _channel_stream_urls(ch)
    if not urls:
        urls = [ch["stream_url"]]
    upstream = urls[u] if u < len(urls) else urls[0]
    last_status = 502
    for candidate in [upstream, *[x for x in urls if x != upstream]]:
        try:
            r = await _http.get(candidate)
        except Exception as e:
            logger.warning(f"VentoTV upstream fetch failed {channel_id} {candidate[:80]}: {e}")
            continue
        if r.status_code == 200 and r.text.lstrip().startswith("#EXTM3U"):
            body = _rewrite_m3u8(r.text, str(r.url))
            return Response(
                content=body,
                media_type=M3U8_CT,
                headers={**CORS_HEADERS, "Cache-Control": "no-store"},
            )
        last_status = r.status_code
    raise HTTPException(status_code=502, detail=f"Strim serveriga ulanib bo'lmadi (HTTP {last_status})")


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


# ---------- EPG (XMLTV) + reminders ----------

import gzip
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

_TASHKENT = timezone(timedelta(hours=5))

EPG_FEEDS = [
    "https://iptv-org.github.io/epg/guides/uz.xml",
    "https://iptv-epg.org/files/epg-uz.xml.gz",
]
EPG_SYNC_TTL = 6 * 3600
_epg_last_sync = 0.0
_epg_sync_lock = asyncio.Lock()


def _norm_ch(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def _ch_match(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4 and (a in b or b in a):
        return True
    return False


def _parse_xmltv_dt(s: str):
    """Parse XMLTV datetime 'YYYYMMDDHHMMSS +ZZZZ' -> aware datetime."""
    s = (s or "").strip()
    for fmt in ("%Y%m%d%H%M%S %z", "%Y%m%d%H%M%S"):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=_TASHKENT)
            return dt
        except ValueError:
            continue
    return None


async def _fetch_epg_programmes(today_str: str) -> list:
    """Fetch + parse XMLTV feeds; return today's programmes (Tashkent date)."""
    programmes = []
    for url in EPG_FEEDS:
        try:
            async with httpx.AsyncClient(timeout=45.0, follow_redirects=True,
                                          headers={"User-Agent": "VentoTV/1.0"}) as client:
                r = await client.get(url)
            if r.status_code != 200:
                continue
            data = r.content
            if url.endswith(".gz") or data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            root = ET.fromstring(data)
            for p in root.iter("programme"):
                start = _parse_xmltv_dt(p.get("start", ""))
                stop = _parse_xmltv_dt(p.get("stop", ""))
                if not start:
                    continue
                start_t = start.astimezone(_TASHKENT)
                if start_t.strftime("%Y-%m-%d") != today_str:
                    continue
                title_el = p.find("title")
                desc_el = p.find("desc")
                programmes.append({
                    "channel": p.get("channel", ""),
                    "start": start_t,
                    "stop": (stop.astimezone(_TASHKENT) if stop else start_t + timedelta(minutes=30)),
                    "title": (title_el.text or "").strip() if title_el is not None else "Dastur",
                    "desc": (desc_el.text or "").strip() if desc_el is not None else "",
                })
            if programmes:
                break  # first working feed is enough
        except Exception as e:
            logger.warning(f"EPG feed {url} failed: {e}")
    return programmes


async def _sync_epg() -> None:
    """Fetch XMLTV feeds (cached 6h) and upsert today's schedule per channel."""
    global _epg_last_sync
    if time.time() - _epg_last_sync < EPG_SYNC_TTL:
        return
    async with _epg_sync_lock:
        if time.time() - _epg_last_sync < EPG_SYNC_TTL:
            return
        today = datetime.now(_TASHKENT).strftime("%Y-%m-%d")
        channels = await bot_db.get_ventotv_channels(active_only=True)
        if not channels:
            return
        programmes = await _fetch_epg_programmes(today)
        if not programmes:
            return
        for ch in channels:
            key = _norm_ch(ch["name"])
            ch_progs = [p for p in programmes if _ch_match(key, _norm_ch(p["channel"]))]
            if not ch_progs:
                continue
            await bot_db.clear_ventotv_epg_for_channel(ch["id"], today)
            for p in ch_progs:
                await bot_db.upsert_ventotv_epg(
                    ch["id"], today,
                    p["start"].strftime("%H:%M"), p["stop"].strftime("%H:%M"),
                    p["title"], p["desc"], "xmltv",
                )
        _epg_last_sync = time.time()
        logger.info(f"VentoTV EPG synced: {len(programmes)} programmes for {today}")


def _vento_live_schedule(now_t: datetime, items: list) -> list:
    """Compute upcoming movie start times (Tashkent) for the next 24h."""
    if not items:
        return []
    total = sum(i["duration_sec"] for i in items)
    t = int(now_t.timestamp()) % total
    acc = 0
    idx = 0
    elapsed = 0
    for i, it in enumerate(items):
        if t < acc + it["duration_sec"]:
            idx, elapsed = i, t - acc
            break
        acc += it["duration_sec"]
    cursor = now_t - timedelta(seconds=elapsed)
    end_limit = now_t + timedelta(hours=24)
    schedule = []
    k = idx
    n = len(items)
    while cursor < end_limit and len(schedule) < 80:
        it = items[k % n]
        dur = it["duration_sec"]
        start_ts = int(cursor.timestamp())
        schedule.append({
            "title": it["title"],
            "start_time": cursor.strftime("%H:%M"),
            "start_ts": start_ts,
            "end_ts": start_ts + dur,
            "is_live": cursor <= now_t < cursor + timedelta(seconds=dur),
        })
        cursor += timedelta(seconds=dur)
        k += 1
    return schedule


@router.get("/epg/{channel_id}")
async def epg_schedule(channel_id: str, user: dict = Depends(get_current_user)):
    """Today's schedule (Tashkent UTC+5) with is_live + reminded flags."""
    uid = int(user.get("id") or user.get("user_id") or 0)
    now_t = datetime.now(_TASHKENT)
    today = now_t.strftime("%Y-%m-%d")

    if channel_id == "vento-live":
        items = await bot_db.get_ventotv_playlist(active_only=True)
        items = [i for i in items if i.get("duration_sec", 0) > 0]
        schedule = _vento_live_schedule(now_t, items)
        for s in schedule:
            s["reminded"] = await bot_db.has_ventotv_reminder(uid, -1, s["start_ts"])
        return {"channel_id": "vento-live", "date": today, "schedule": schedule}

    try:
        cid = int(channel_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Noto'g'ri kanal ID")

    await _sync_epg()
    rows = await bot_db.get_ventotv_epg_for_date(cid, today)
    schedule = []
    for r in rows:
        try:
            start_dt = datetime.strptime(f"{today} {r['start_time']}", "%Y-%m-%d %H:%M").replace(tzinfo=_TASHKENT)
            end_dt = datetime.strptime(f"{today} {r['end_time']}", "%Y-%m-%d %H:%M").replace(tzinfo=_TASHKENT)
        except ValueError:
            continue
        start_ts = int(start_dt.timestamp())
        schedule.append({
            "title": r["title"],
            "description": r.get("description", ""),
            "start_time": r["start_time"],
            "end_time": r["end_time"],
            "start_ts": start_ts,
            "end_ts": int(end_dt.timestamp()),
            "is_live": start_dt <= now_t < end_dt,
            "reminded": await bot_db.has_ventotv_reminder(uid, cid, start_ts),
        })
    return {"channel_id": cid, "date": today, "schedule": schedule}


class _RemindBody(BaseModel):
    channel_id: int
    channel_name: str = ""
    program_title: str
    start_ts: int


@router.post("/remind")
async def toggle_reminder(body: _RemindBody, user: dict = Depends(get_current_user)):
    """Toggle a show reminder. Returns {reminded: bool}."""
    uid = int(user.get("id") or user.get("user_id") or 0)
    cid = int(body.channel_id)
    if await bot_db.has_ventotv_reminder(uid, cid, body.start_ts):
        await bot_db.remove_ventotv_reminder(uid, cid, body.start_ts)
        return {"reminded": False}
    name = body.channel_name or "VentoTV"
    ok = await bot_db.add_ventotv_reminder(uid, cid, name, body.program_title, body.start_ts)
    return {"reminded": ok}
