"""
VentoDrop — zero-disk, PIN-protected cloud clipboard & instant transfer.

100% zero-disk: only Telegram file_id / file_unique_id / media type /
filename / size / raw text snippets are stored in SQLite. File bytes are
NEVER downloaded or written to server disk — delivery re-uses Telegram's
file_id reference.

Storage path: /data/ventodrop.db when /data exists (Railway volume),
otherwise Vento/data/ventodrop.db locally.
"""

import hashlib
import logging
import os
import random
import secrets
import time
from typing import Optional, List, Dict, Tuple

import aiosqlite

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 24 * 3600  # 24h
MAX_FAILED_ATTEMPTS = 3          # auto-delete drop after 3 wrong PINs


def _db_path() -> str:
    if os.path.isdir("/data"):
        return "/data/ventodrop.db"
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "data", "ventodrop.db",
    )


async def _ensure_tables() -> None:
    path = _db_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    async with aiosqlite.connect(path) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS drops (
                code            TEXT PRIMARY KEY,
                pin_hash        TEXT NOT NULL,
                failed_attempts INTEGER NOT NULL DEFAULT 0,
                owner_id        INTEGER NOT NULL,
                media_type      TEXT NOT NULL DEFAULT 'text',
                file_id         TEXT,
                file_unique_id  TEXT,
                text_content    TEXT,
                file_name       TEXT,
                file_size       INTEGER,
                max_downloads   INTEGER NOT NULL DEFAULT 0,
                download_count  INTEGER NOT NULL DEFAULT 0,
                expires_at      INTEGER NOT NULL,
                created_at      INTEGER NOT NULL
            )
        """)
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_drops_owner ON drops(owner_id)"
        )
        await db.commit()


def _hash_pin(pin: str) -> str:
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()


def _gen_code() -> str:
    return f"{random.randint(0, 999999):06d}"


def _gen_pin() -> str:
    return f"{random.randint(0, 9999):04d}"


async def _code_exists(db: aiosqlite.Connection, code: str) -> bool:
    async with db.execute("SELECT 1 FROM drops WHERE code = ?", (code,)) as cur:
        return await cur.fetchone() is not None


async def create_drop(
    owner_id: int,
    media_type: str = "text",
    file_id: Optional[str] = None,
    file_unique_id: Optional[str] = None,
    text_content: Optional[str] = None,
    file_name: Optional[str] = None,
    file_size: Optional[int] = None,
    max_downloads: int = 0,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    custom_pin: Optional[str] = None,
) -> Optional[Dict]:
    """
    Create a new drop. Returns {"code": ..., "pin": ...} once upon creation
    (raw PIN is never stored — only its SHA-256 hash). Returns None on failure.
    """
    await _ensure_tables()
    pin = (custom_pin or "").strip() or _gen_pin()
    if not pin:
        return None

    now = int(time.time())
    expires_at = now + int(ttl_seconds)

    async with aiosqlite.connect(_db_path()) as db:
        # Collision-free 6-digit code
        code = None
        for _ in range(50):
            candidate = _gen_code()
            if not await _code_exists(db, candidate):
                code = candidate
                break
        if code is None:
            logger.error("[VentoDrop] could not allocate unique 6-digit code")
            return None

        await db.execute(
            """
            INSERT INTO drops
            (code, pin_hash, failed_attempts, owner_id, media_type,
             file_id, file_unique_id, text_content, file_name, file_size,
             max_downloads, download_count, expires_at, created_at)
            VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                code, _hash_pin(pin), owner_id, media_type,
                file_id, file_unique_id, text_content, file_name, file_size,
                int(max_downloads), expires_at, now,
            ),
        )
        await db.commit()

    logger.info(f"[VentoDrop] created code={code} owner={owner_id} type={media_type}")
    return {"code": code, "pin": pin}


async def _get_row(db: aiosqlite.Connection, code: str):
    async with db.execute("SELECT * FROM drops WHERE code = ?", (code,)) as cur:
        return await cur.fetchone()


_DROP_COLS = [
    "code", "pin_hash", "failed_attempts", "owner_id", "media_type",
    "file_id", "file_unique_id", "text_content", "file_name", "file_size",
    "max_downloads", "download_count", "expires_at", "created_at",
]


def _row_to_dict(row) -> Optional[Dict]:
    if row is None:
        return None
    return dict(zip(_DROP_COLS, row))


async def verify_and_get_drop(code: str, pin: str) -> Tuple[str, Optional[Dict]]:
    """
    Verify PIN and return the drop payload.

    Returns ("ok", drop_dict) | ("invalid_pin", None) | ("locked", None) | ("not_found", None)
    - Wrong PIN increments failed_attempts; drop is destroyed at 3 failures.
    - Expired drops are deleted and reported as not_found.
    - Burned drops (max_downloads reached) are reported as not_found.
    """
    code = (code or "").strip()
    pin = (pin or "").strip()
    if not code or not pin:
        return "invalid_pin", None

    await _ensure_tables()
    now = int(time.time())

    async with aiosqlite.connect(_db_path()) as db:
        row = await _get_row(db, code)
        if row is None:
            return "not_found", None
        drop = _row_to_dict(row)

        # Expired → destroy
        if drop["expires_at"] and drop["expires_at"] < now:
            await db.execute("DELETE FROM drops WHERE code = ?", (code,))
            await db.commit()
            return "not_found", None

        # Already locked (>=3 failed attempts) → destroy + locked
        if drop["failed_attempts"] >= MAX_FAILED_ATTEMPTS:
            await db.execute("DELETE FROM drops WHERE code = ?", (code,))
            await db.commit()
            return "locked", None

        # Burned (one-time already consumed) → not_found
        if drop["max_downloads"] > 0 and drop["download_count"] >= drop["max_downloads"]:
            return "not_found", None

        # PIN check
        if _hash_pin(pin) != drop["pin_hash"]:
            new_attempts = drop["failed_attempts"] + 1
            if new_attempts >= MAX_FAILED_ATTEMPTS:
                await db.execute("DELETE FROM drops WHERE code = ?", (code,))
                await db.commit()
                logger.warning(f"[VentoDrop] code={code} destroyed after 3 failed PIN attempts")
            else:
                await db.execute(
                    "UPDATE drops SET failed_attempts = ? WHERE code = ?",
                    (new_attempts, code),
                )
                await db.commit()
            return "invalid_pin", None

        # OK — consume one download
        new_count = drop["download_count"] + 1
        burn = drop["max_downloads"] > 0 and new_count >= drop["max_downloads"]
        if burn:
            await db.execute("DELETE FROM drops WHERE code = ?", (code,))
        else:
            await db.execute(
                "UPDATE drops SET download_count = ? WHERE code = ?",
                (new_count, code),
            )
        await db.commit()

    drop.pop("pin_hash", None)
    drop["burned"] = burn
    return "ok", drop


async def get_drop_meta(code: str) -> Optional[Dict]:
    """Safe metadata only (no file_id / pin_hash) — for the Mini App API."""
    await _ensure_tables()
    now = int(time.time())
    async with aiosqlite.connect(_db_path()) as db:
        row = await _get_row(db, (code or "").strip())
    drop = _row_to_dict(row)
    if drop is None:
        return None
    if drop["expires_at"] and drop["expires_at"] < now:
        return None
    if drop["max_downloads"] > 0 and drop["download_count"] >= drop["max_downloads"]:
        return None
    return {
        "exists": True,
        "media_type": drop["media_type"],
        "file_name": drop["file_name"],
        "file_size": drop["file_size"],
        "expires_at": drop["expires_at"],
    }


async def delete_drop(code: str, owner_id: int) -> bool:
    await _ensure_tables()
    async with aiosqlite.connect(_db_path()) as db:
        cur = await db.execute(
            "DELETE FROM drops WHERE code = ? AND owner_id = ?",
            ((code or "").strip(), owner_id),
        )
        await db.commit()
        return cur.rowcount > 0


async def toggle_burn(code: str, owner_id: int) -> Optional[bool]:
    """Toggle 1-time self-destruct mode. Returns new max_downloads state (1=burn, 0=unlimited) or None."""
    await _ensure_tables()
    async with aiosqlite.connect(_db_path()) as db:
        row = await _get_row(db, (code or "").strip())
        drop = _row_to_dict(row)
        if drop is None or drop["owner_id"] != owner_id:
            return None
        new_max = 1 if drop["max_downloads"] == 0 else 0
        await db.execute(
            "UPDATE drops SET max_downloads = ? WHERE code = ?",
            (new_max, drop["code"]),
        )
        await db.commit()
        return new_max


async def list_user_drops(owner_id: int) -> List[Dict]:
    await _ensure_tables()
    now = int(time.time())
    async with aiosqlite.connect(_db_path()) as db:
        async with db.execute(
            "SELECT * FROM drops WHERE owner_id = ? ORDER BY created_at DESC LIMIT 20",
            (owner_id,),
        ) as cur:
            rows = await cur.fetchall()
    drops = []
    for row in rows:
        drop = _row_to_dict(row)
        if drop["expires_at"] and drop["expires_at"] < now:
            continue
        drop.pop("pin_hash", None)
        drops.append(drop)
    return drops
