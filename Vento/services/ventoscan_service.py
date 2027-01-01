"""
VentoScan security scanner — zero-disk file analysis.

Powered by VirusTotal API v3 under the hood, but branded exclusively as
"VentoScan" in every user-facing message. No VirusTotal URLs or branding
are ever shown to users.

- SHA-256 computed in 64KB memory chunks (no temp files).
- File bytes are streamed to the API via multipart upload (no disk writes).
- Per-chat `vs_auto_scan` boolean setting (default OFF) in local SQLite.
- Scan results cached in SQLite keyed by sha256.
- Only engines with category "malicious" or "suspicious" are reported.
"""

import asyncio
import hashlib
import json
import logging
import os
import time
from typing import Optional, Dict, List, Tuple

import aiohttp
import aiosqlite

logger = logging.getLogger(__name__)

VT_API_BASE = "https://www.virustotal.com/api/v3"
VT_UPLOAD_LIMIT = 32 * 1024 * 1024  # 32 MB — above this the API requires upload_url flow
CHUNK_SIZE = 64 * 1024              # 64 KB memory chunks
POLL_INTERVAL = 5                   # seconds between analysis polls
POLL_TIMEOUT = 180                  # max seconds to wait for analysis completion

# Major engines shown first in the flagged-engines list
_MAJOR_ENGINES = [
    "kaspersky", "drweb", "eset-nod32", "eset", "bitdefender",
    "microsoft", "google", "malwarebytes", "avast", "avira", "sophos",
]

_DEFAULT_DB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data", "ventoscan.db",
)


def _db_path() -> str:
    return os.getenv("VENTOSCAN_DB_PATH", _DEFAULT_DB)


async def _ensure_tables() -> None:
    path = _db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    async with aiosqlite.connect(path) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS vs_settings (
                chat_id    INTEGER PRIMARY KEY,
                auto_scan  INTEGER NOT NULL DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS vs_scans (
                sha256      TEXT PRIMARY KEY,
                payload     TEXT NOT NULL,
                created_at  INTEGER NOT NULL
            )
        """)
        await db.commit()


# ------------------------- per-chat auto-scan setting -------------------------

async def is_auto_scan_enabled(chat_id: int) -> bool:
    """Return True only when vs_auto_scan is explicitly ON for this chat (default OFF)."""
    try:
        await _ensure_tables()
        async with aiosqlite.connect(_db_path()) as db:
            async with db.execute(
                "SELECT auto_scan FROM vs_settings WHERE chat_id = ?", (chat_id,)
            ) as cur:
                row = await cur.fetchone()
        return bool(row and row[0])
    except Exception as e:
        logger.warning(f"[VentoScan] settings read failed: {e}")
        return False


async def set_auto_scan(chat_id: int, enabled: bool) -> None:
    try:
        await _ensure_tables()
        async with aiosqlite.connect(_db_path()) as db:
            await db.execute(
                "INSERT OR REPLACE INTO vs_settings (chat_id, auto_scan) VALUES (?, ?)",
                (chat_id, 1 if enabled else 0),
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"[VentoScan] settings write failed: {e}")


# ------------------------- scan result cache -------------------------

async def _cache_get(sha256: str) -> Optional[dict]:
    try:
        await _ensure_tables()
        async with aiosqlite.connect(_db_path()) as db:
            async with db.execute(
                "SELECT payload FROM vs_scans WHERE sha256 = ?", (sha256,)
            ) as cur:
                row = await cur.fetchone()
        if row:
            return json.loads(row[0])
    except Exception as e:
        logger.warning(f"[VentoScan] cache read failed: {e}")
    return None


async def _cache_set(sha256: str, payload: dict) -> None:
    try:
        await _ensure_tables()
        async with aiosqlite.connect(_db_path()) as db:
            await db.execute(
                "INSERT OR REPLACE INTO vs_scans (sha256, payload, created_at) VALUES (?, ?, ?)",
                (sha256, json.dumps(payload, ensure_ascii=False), int(time.time())),
            )
            await db.commit()
    except Exception as e:
        logger.warning(f"[VentoScan] cache write failed: {e}")


# ------------------------- hashing / streaming -------------------------

def sha256_of_bytes(data: bytes) -> str:
    """Compute SHA-256 in 64KB memory chunks — never touches disk."""
    h = hashlib.sha256()
    for i in range(0, len(data), CHUNK_SIZE):
        h.update(data[i:i + CHUNK_SIZE])
    return h.hexdigest()


def _engine_sort_key(engine_name: str) -> Tuple[int, int, str]:
    name = engine_name.lower()
    for idx, vendor in enumerate(_MAJOR_ENGINES):
        if vendor in name:
            return (0, idx, name)
    return (1, 0, name)


def _extract_flagged(last_analysis_results: dict) -> List[dict]:
    """Keep ONLY malicious/suspicious engines, sorted majors-first."""
    flagged = []
    for engine_name, info in (last_analysis_results or {}).items():
        if not isinstance(info, dict):
            continue
        category = (info.get("category") or "").lower()
        if category not in ("malicious", "suspicious"):
            continue
        flagged.append({
            "engine": engine_name,
            "category": category,
            "result": info.get("result") or "—",
        })
    flagged.sort(key=lambda e: _engine_sort_key(e["engine"]))
    return flagged


def _summarize(stats: dict, results: dict, sha256: str,
               file_name: str, file_size: int, threat_label: Optional[str],
               from_cache: bool) -> dict:
    stats = stats or {}
    malicious = int(stats.get("malicious", 0) or 0)
    suspicious = int(stats.get("suspicious", 0) or 0)
    total = sum(int(v or 0) for v in stats.values())
    flagged = _extract_flagged(results)

    if malicious > 0:
        verdict = "malicious"
    elif suspicious > 0:
        verdict = "suspicious"
    else:
        verdict = "clean"

    return {
        "sha256": sha256,
        "file_name": file_name,
        "file_size": file_size,
        "verdict": verdict,
        "malicious": malicious,
        "suspicious": suspicious,
        "total_engines": total,
        "flagged_count": len(flagged),
        "threat_label": threat_label,
        "flagged_engines": flagged,
        "from_cache": from_cache,
    }


# ------------------------- API v3 flow -------------------------

async def _api_get(session: aiohttp.ClientSession, url: str, api_key: str) -> Tuple[int, dict]:
    async with session.get(url, headers={"x-apikey": api_key},
                           timeout=aiohttp.ClientTimeout(total=30)) as resp:
        try:
            payload = await resp.json()
        except Exception:
            payload = {}
        return resp.status, payload


async def _api_upload(session: aiohttp.ClientSession, api_key: str,
                      data: bytes, file_name: str) -> Optional[str]:
    """Stream-upload file bytes (multipart, from memory). Returns analysis id."""
    form = aiohttp.FormData()
    form.add_field(
        "file",
        data,
        filename=file_name or "upload.bin",
        content_type="application/octet-stream",
    )

    if len(data) <= VT_UPLOAD_LIMIT:
        url = f"{VT_API_BASE}/files"
    else:
        status, resp = await _api_get(session, f"{VT_API_BASE}/files/upload_url", api_key)
        if status != 200:
            logger.warning(f"[VentoScan] upload_url request failed: {status}")
            return None
        upload_info = (resp.get("data") or {})
        url = upload_info.get("url") if isinstance(upload_info, dict) else None
        if not url:
            logger.warning("[VentoScan] upload_url response missing url")
            return None

    async with session.post(
        url,
        data=form,
        headers={"x-apikey": api_key},
        timeout=aiohttp.ClientTimeout(total=300),
    ) as resp:
        try:
            payload = await resp.json()
        except Exception:
            payload = {}
        if resp.status not in (200, 201):
            logger.warning(f"[VentoScan] upload failed: {resp.status}")
            return None
        analysis = (payload.get("data") or {})
        return analysis.get("id") if isinstance(analysis, dict) else None


async def _api_poll_analysis(session: aiohttp.ClientSession, api_key: str,
                             analysis_id: str) -> bool:
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        status, resp = await _api_get(session, f"{VT_API_BASE}/analyses/{analysis_id}", api_key)
        if status == 200:
            attrs = (resp.get("data") or {}).get("attributes") or {}
            if attrs.get("status") == "completed":
                return True
        await asyncio.sleep(POLL_INTERVAL)
    return False


async def _fetch_file_report(session: aiohttp.ClientSession, api_key: str,
                             sha256: str) -> Optional[dict]:
    """GET /files/{sha256} → normalized {stats, results, threat_label}."""
    status, resp = await _api_get(session, f"{VT_API_BASE}/files/{sha256}", api_key)
    if status != 200:
        return None
    attrs = (resp.get("data") or {}).get("attributes") or {}
    stats = attrs.get("last_analysis_stats") or {}
    return {
        "stats": stats,
        "results": attrs.get("last_analysis_results") or {},
        "threat_label": stats.get("result")
                        or (attrs.get("popular_threat_classification") or {}).get("suggested_threat_label"),
    }


async def scan_bytes(data: bytes, file_name: str = "",
                     file_size: Optional[int] = None) -> Optional[dict]:
    """
    Scan in-memory file bytes.

    Returns a summary dict (see _summarize) or None on failure.
    Zero-disk: hashing and upload both stream through 64KB memory chunks.
    """
    api_key = os.getenv("VIRUSTOTAL_API_KEY", "").strip()
    if not api_key:
        logger.warning("[VentoScan] API key not configured — scan skipped")
        return None

    sha256 = sha256_of_bytes(data)
    size = file_size if file_size is not None else len(data)

    # 1) Local SQLite cache
    cached = await _cache_get(sha256)
    if cached:
        cached["from_cache"] = True
        cached["file_name"] = file_name or cached.get("file_name", "")
        cached["file_size"] = size
        return cached

    async with aiohttp.ClientSession() as session:
        # 2) Existing report?
        report = await _fetch_file_report(session, api_key, sha256)

        if report is None:
            # 3) Not scanned yet → stream-upload bytes (no disk)
            analysis_id = await _api_upload(session, api_key, data, file_name)
            if not analysis_id:
                return None
            completed = await _api_poll_analysis(session, api_key, analysis_id)
            if not completed:
                logger.warning(f"[VentoScan] analysis {analysis_id} did not complete in time")
                return None
            report = await _fetch_file_report(session, api_key, sha256)
            if report is None:
                return None

        summary = _summarize(
            report["stats"], report["results"], sha256,
            file_name=file_name, file_size=size,
            threat_label=report.get("threat_label"),
            from_cache=False,
        )

    # 4) Persist to SQLite cache
    await _cache_set(sha256, summary)
    return summary
