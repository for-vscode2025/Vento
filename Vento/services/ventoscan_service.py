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
    env = os.getenv("VENTOSCAN_DB_PATH")
    if env:
        return env
    if os.path.isdir("/data"):
        return "/data/ventoscan.db"
    return _DEFAULT_DB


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


# ------------------------- dual-engine architecture -------------------------
#
# Primary:   VirusTotal API v3  (VIRUSTOTAL_API_KEY)
# Fallback:  MetaDefender Cloud API v4 (METADEFENDER_API_KEY) — used automatically
#            when the primary key is missing or VT returns 429 / 5xx / timeout.
#
# Both engines are normalized into ONE unified summary dict so callers
# (ventoguard.py) never need to know which engine produced the result.

MD_API_BASE = "https://api.metadefender.com/v4"


class _EngineUnavailable(Exception):
    """Raised when an engine is rate-limited / failing / timing out (fallback-worthy)."""


# ===================== PRIMARY: VirusTotal API v3 =====================

async def _vt_get(session: aiohttp.ClientSession, url: str, api_key: str) -> Tuple[int, dict]:
    async with session.get(url, headers={"x-apikey": api_key},
                           timeout=aiohttp.ClientTimeout(total=30)) as resp:
        try:
            payload = await resp.json()
        except Exception:
            payload = {}
        return resp.status, payload


def _vt_check_status(status: int, context: str) -> None:
    """Raise _EngineUnavailable on 429/5xx; ignore 404 (handled by caller)."""
    if status == 429 or status >= 500:
        raise _EngineUnavailable(f"VT {context}: HTTP {status}")


async def _vt_fetch_file_report(session: aiohttp.ClientSession, api_key: str,
                                sha256: str) -> Optional[dict]:
    """GET /files/{sha256} → normalized {stats, results, threat_label}. None = not scanned yet."""
    status, resp = await _vt_get(session, f"{VT_API_BASE}/files/{sha256}", api_key)
    _vt_check_status(status, "file report")
    if status == 404:
        return None
    if status != 200:
        raise _EngineUnavailable(f"VT file report: HTTP {status}")
    attrs = (resp.get("data") or {}).get("attributes") or {}
    stats = attrs.get("last_analysis_stats") or {}
    return {
        "stats": stats,
        "results": attrs.get("last_analysis_results") or {},
        "threat_label": stats.get("result")
                        or (attrs.get("popular_threat_classification") or {}).get("suggested_threat_label"),
    }


async def _vt_upload(session: aiohttp.ClientSession, api_key: str,
                     data: bytes, file_name: str) -> str:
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
        status, resp = await _vt_get(session, f"{VT_API_BASE}/files/upload_url", api_key)
        _vt_check_status(status, "upload_url")
        if status != 200:
            raise _EngineUnavailable(f"VT upload_url: HTTP {status}")
        upload_info = (resp.get("data") or {})
        url = upload_info.get("url") if isinstance(upload_info, dict) else None
        if not url:
            raise _EngineUnavailable("VT upload_url response missing url")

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
        _vt_check_status(resp.status, "upload")
        if resp.status not in (200, 201):
            raise _EngineUnavailable(f"VT upload: HTTP {resp.status}")
        analysis = (payload.get("data") or {})
        analysis_id = analysis.get("id") if isinstance(analysis, dict) else None
        if not analysis_id:
            raise _EngineUnavailable("VT upload: missing analysis id")
        return analysis_id


async def _vt_poll_analysis(session: aiohttp.ClientSession, api_key: str,
                            analysis_id: str) -> None:
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        status, resp = await _vt_get(session, f"{VT_API_BASE}/analyses/{analysis_id}", api_key)
        _vt_check_status(status, "analysis poll")
        if status == 200:
            attrs = (resp.get("data") or {}).get("attributes") or {}
            if attrs.get("status") == "completed":
                return
        await asyncio.sleep(POLL_INTERVAL)
    raise _EngineUnavailable("VT analysis did not complete in time")


async def _scan_virustotal(session: aiohttp.ClientSession, api_key: str,
                           data: bytes, file_name: str, sha256: str,
                           size: int) -> Optional[dict]:
    """Primary engine. Returns unified summary dict, or None if VT has no report
    and upload path is unavailable. Raises _EngineUnavailable on 429/5xx/timeout."""
    report = await _vt_fetch_file_report(session, api_key, sha256)

    if report is None:
        analysis_id = await _vt_upload(session, api_key, data, file_name)
        await _vt_poll_analysis(session, api_key, analysis_id)
        report = await _vt_fetch_file_report(session, api_key, sha256)
        if report is None:
            return None

    return _summarize(
        report["stats"], report["results"], sha256,
        file_name=file_name, file_size=size,
        threat_label=report.get("threat_label"),
        from_cache=False,
    )


# ===================== FALLBACK: MetaDefender Cloud API v4 =====================

async def _md_get(session: aiohttp.ClientSession, url: str, api_key: str) -> Tuple[int, dict]:
    async with session.get(url, headers={"apikey": api_key},
                           timeout=aiohttp.ClientTimeout(total=30)) as resp:
        try:
            payload = await resp.json()
        except Exception:
            payload = {}
        return resp.status, payload


def _md_check_status(status: int, context: str) -> None:
    if status == 429 or status >= 500:
        raise _EngineUnavailable(f"MD {context}: HTTP {status}")


def _md_parse_scan_results(scan_results: dict, sha256: str,
                           file_name: str, size: int) -> dict:
    """Normalize MetaDefender scan_results into the unified summary dict.

    scan_details: {engine_name: {"scan_result_i": 0|1|2, "scan_result": "...", ...}}
    Only scan_result_i == 1 (infected) engines are flagged.
    """
    scan_details = (scan_results or {}).get("scan_details") or {}
    flagged: List[dict] = []
    infected = 0
    for engine_name, info in scan_details.items():
        if not isinstance(info, dict):
            continue
        try:
            result_i = int(info.get("scan_result_i", 0) or 0)
        except (TypeError, ValueError):
            result_i = 0
        if result_i == 1:
            infected += 1
            flagged.append({
                "engine": engine_name,
                "category": "malicious",
                "result": info.get("scan_result") or "Threat Found",
            })

    # Majors-first ordering (same vendor priority as primary engine)
    flagged.sort(key=lambda e: _engine_sort_key(e["engine"]))

    total = len(scan_details)
    threat_label = None
    if flagged:
        threat_label = flagged[0].get("result")

    if infected > 0:
        verdict = "malicious"
    else:
        verdict = "clean"

    return {
        "sha256": sha256,
        "file_name": file_name,
        "file_size": size,
        "verdict": verdict,
        "malicious": infected,
        "suspicious": 0,
        "total_engines": total,
        "flagged_count": len(flagged),
        "threat_label": threat_label,
        "flagged_engines": flagged,
        "from_cache": False,
    }


async def _md_upload(session: aiohttp.ClientSession, api_key: str,
                     data: bytes, file_name: str) -> str:
    """Stream-upload raw bytes to MetaDefender. Returns data_id."""
    headers = {
        "apikey": api_key,
        "Content-Type": "application/octet-stream",
        "filename": file_name or "upload.bin",
    }
    async with session.post(
        f"{MD_API_BASE}/file",
        data=data,
        headers=headers,
        timeout=aiohttp.ClientTimeout(total=300),
    ) as resp:
        try:
            payload = await resp.json()
        except Exception:
            payload = {}
        _md_check_status(resp.status, "upload")
        if resp.status not in (200, 201, 202):
            raise _EngineUnavailable(f"MD upload: HTTP {resp.status}")
        data_id = payload.get("data_id")
        if not data_id:
            raise _EngineUnavailable("MD upload: missing data_id")
        return data_id


async def _md_poll_file(session: aiohttp.ClientSession, api_key: str,
                        data_id: str) -> dict:
    """Poll GET /file/{data_id} until progress_percentage == 100. Returns scan_results."""
    deadline = time.time() + POLL_TIMEOUT
    while time.time() < deadline:
        status, resp = await _md_get(session, f"{MD_API_BASE}/file/{data_id}", api_key)
        _md_check_status(status, "file poll")
        if status == 200:
            scan_results = resp.get("scan_results") or {}
            try:
                progress = float(scan_results.get("progress_percentage", 0) or 0)
            except (TypeError, ValueError):
                progress = 0.0
            if progress >= 100:
                return scan_results
        await asyncio.sleep(POLL_INTERVAL)
    raise _EngineUnavailable("MD scan did not complete in time")


async def _scan_metadefender(session: aiohttp.ClientSession, api_key: str,
                             data: bytes, file_name: str, sha256: str,
                             size: int) -> Optional[dict]:
    """Fallback engine. Returns unified summary dict. Raises _EngineUnavailable on failure."""
    # 1) Hash lookup — already scanned?
    status, resp = await _md_get(session, f"{MD_API_BASE}/hash/{sha256}", api_key)
    _md_check_status(status, "hash lookup")

    scan_results = None
    if status == 200:
        scan_results = resp.get("scan_results") or {}
        details = scan_results.get("scan_details") or {}
        if not details:
            scan_results = None  # incomplete/empty → upload instead
    elif status == 404:
        scan_results = None
    else:
        raise _EngineUnavailable(f"MD hash lookup: HTTP {status}")

    # 2) Not scanned yet → stream-upload bytes (no disk)
    if scan_results is None:
        data_id = await _md_upload(session, api_key, data, file_name)
        scan_results = await _md_poll_file(session, api_key, data_id)

    return _md_parse_scan_results(scan_results, sha256, file_name, size)


# ===================== Orchestrator =====================

async def scan_bytes(data: bytes, file_name: str = "",
                     file_size: Optional[int] = None) -> Optional[dict]:
    """
    Scan in-memory file bytes with dual-engine fallback.

    Primary: VirusTotal API v3. Fallback: MetaDefender Cloud API v4
    (auto-triggered when VT key is missing or VT returns 429/5xx/timeout).

    Returns a unified summary dict or None on total failure.
    Zero-disk: hashing and uploads both stream through 64KB memory chunks.
    """
    sha256 = sha256_of_bytes(data)
    size = file_size if file_size is not None else len(data)

    # 1) Local SQLite cache (engine-agnostic — keyed by sha256)
    cached = await _cache_get(sha256)
    if cached:
        cached["from_cache"] = True
        cached["file_name"] = file_name or cached.get("file_name", "")
        cached["file_size"] = size
        return cached

    vt_key = os.getenv("VIRUSTOTAL_API_KEY", "").strip()
    md_key = os.getenv("METADEFENDER_API_KEY", "").strip()

    summary = None

    async with aiohttp.ClientSession() as session:
        # 2) PRIMARY: VirusTotal
        if vt_key:
            try:
                summary = await _scan_virustotal(session, vt_key, data, file_name, sha256, size)
            except _EngineUnavailable as e:
                logger.warning(f"[VentoScan] primary engine unavailable ({e}) — trying fallback")
                summary = None
            except Exception as e:
                logger.error(f"[VentoScan] primary engine error: {e}")
                summary = None
        else:
            logger.info("[VentoScan] primary engine key not configured — using fallback")

        # 3) FALLBACK: MetaDefender
        if summary is None and md_key:
            try:
                summary = await _scan_metadefender(session, md_key, data, file_name, sha256, size)
                if summary is not None:
                    logger.info("[VentoScan] fallback engine produced result")
            except _EngineUnavailable as e:
                logger.warning(f"[VentoScan] fallback engine unavailable: {e}")
            except Exception as e:
                logger.error(f"[VentoScan] fallback engine error: {e}")
        elif summary is None and not md_key:
            logger.warning("[VentoScan] no fallback engine key configured — scan failed")

    if summary is None:
        return None

    # 4) Persist to SQLite cache
    await _cache_set(sha256, summary)
    return summary
