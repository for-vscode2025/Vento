"""VentoMusic — zero-disk Shazam-style recognition, search, lyrics & Mini App player.

- /music <query>          -> Deezer/iTunes search with inline pick buttons
- reply voice/audio/video -> in-memory Shazam recognition (max 8MB, BytesIO)
- bare /music             -> 5-min pending state (voice note / song name)
- vm_pick:/vm_lyrics:/vm_back:/vm_send_audio: callbacks

All audio is processed strictly in memory — nothing is written to disk.
"""
import logging
import os
import time
from typing import Dict, Optional

import aiohttp
import aiosqlite
from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    WebAppInfo,
)

from config import MINI_APP_URL
from services import ventomusic_service as vms

logger = logging.getLogger(__name__)

# Database path (music_enabled setting only — shared with admin panel)
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ventomusic.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

MAX_RESULTS = 8
PENDING_TTL = 300  # 5 minutes

# uid -> {"ts": float, "query": str, "results": [...]}  (search results for vm_pick/vm_lyrics)
_SEARCH_RESULTS_CACHE: Dict[int, dict] = {}
# uid -> ts  pending recognition state
_PENDING: Dict[int, float] = {}


# ===================== Settings (music_enabled) =====================

async def _init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("""
            CREATE TABLE IF NOT EXISTS music_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        await db.execute(
            "INSERT INTO music_settings (key, value) VALUES ('music_enabled', '1') ON CONFLICT(key) DO NOTHING"
        )
        await db.commit()


async def get_music_enabled() -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM music_settings WHERE key = 'music_enabled'"
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                return row[0].strip().lower() in ("1", "true", "yes", "on")
            return True


async def set_music_enabled(enabled: bool) -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        val = "1" if enabled else "0"
        await db.execute(
            "INSERT INTO music_settings (key, value) VALUES ('music_enabled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (val, val)
        )
        await db.commit()


async def init_ventomusic():
    await _init_db()
    logger.info("VentoMusic module initialized")


# ===================== Helpers =====================

def _clean_pending():
    now = time.time()
    for uid in [u for u, ts in _PENDING.items() if now - ts > PENDING_TTL]:
        _PENDING.pop(uid, None)


def _mini_app_music_url(track: Optional[dict] = None) -> str:
    base = (MINI_APP_URL or "").rstrip("/")
    if not base:
        return ""
    url = f"{base}/music"
    if track:
        from urllib.parse import quote
        url += f"?title={quote(track.get('title',''))}&artist={quote(track.get('artist',''))}"
        if track.get("preview_url"):
            url += f"&preview={quote(track['preview_url'])}"
        if track.get("cover_url"):
            url += f"&cover={quote(track['cover_url'])}"
    return url


def _track_card_kb(track: dict, idx: int) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("📜 Qo'shiq matni (Lyrics)", callback_data=f"vm_lyrics:{idx}")],
    ]
    webapp_url = _mini_app_music_url(track)
    if webapp_url:
        rows.append([InlineKeyboardButton("🎤 Karaoke / Mini App", web_app=WebAppInfo(url=webapp_url))])
    if track.get("preview_url"):
        rows.append([InlineKeyboardButton("🎧 Preview yuborish", callback_data=f"vm_send_audio:{idx}")])
    rows.append([InlineKeyboardButton("🔙 Qidiruvga qaytish", callback_data="vm_back:")])
    return InlineKeyboardMarkup(rows)


async def _send_track_card(client: Client, chat_id: int, track: dict, idx: int = 0):
    _title = track.get("title") or "Noma'lum"
    _artist = track.get("artist") or "Noma'lum"
    _album = track.get("album") or "—"
    _dur = track.get("duration", 0) or 0
    caption = (
        f"🎵 **{_title}**\n"
        f"🎤 {_artist}\n"
        f"💿 {_album}\n"
        f"⏱ {_dur}s"
    )
    cover = track.get("cover_url") or ""
    kb = _track_card_kb(track, idx)
    if cover:
        try:
            await client.send_photo(chat_id, cover, caption=caption, reply_markup=kb)
            return
        except Exception as e:
            logger.warning(f"[VentoMusic] cover send failed: {e}")
    await client.send_message(chat_id, caption, reply_markup=kb)


async def _show_search_results(client: Client, message: Message, uid: int, query: str):
    results = await vms.search_tracks(query, MAX_RESULTS)
    if not results:
        await message.reply_text("❌ Hech narsa topilmadi. Boshqa so'z bilan urinib ko'ring.")
        return
    _SEARCH_RESULTS_CACHE[uid] = {"ts": time.time(), "query": query, "results": results}

    lines = [f"🎵 **{query}** bo'yicha {len(results)} ta topildi:\n"]
    buttons = []
    for i, t in enumerate(results):
        dur = t.get("duration", 0)
        dur_str = f"{dur//60}:{dur%60:02d}" if dur else ""
        lines.append(f"{i+1}. **{t['title']}** — {t['artist']} {dur_str}")
        buttons.append([InlineKeyboardButton(
            f"{i+1}. {t['title']} — {t['artist']}",
            callback_data=f"vm_pick:{i}"
        )])
    buttons.append([InlineKeyboardButton("❌ Bekor qilish", callback_data="vm_back:")])
    await message.reply_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons))


async def _recognize_and_send(client: Client, message: Message, uid: int):
    """Download replied media in-memory (max 8MB) and recognize via Shazam."""
    media = message.voice or message.audio or message.video or message.video_note
    if not media:
        await message.reply_text("❌ Iltimos, voice note, audio, video yoki video_note yuboring.")
        return

    size = getattr(media, "file_size", 0) or 0
    if size and size > vms.MAX_AUDIO_BYTES:
        await message.reply_text("❌ Fayl 8MB dan katta. Qisqaroq audio yuboring.")
        return

    status = await message.reply_text("🎧 Audio tahlil qilinmoqda... (Shazam)")
    try:
        buf = await client.download_media(message, in_memory=True)
        if buf is None:
            raise RuntimeError("download failed")
        data = buf.getvalue() if hasattr(buf, "getvalue") else bytes(buf)
        data = data[: vms.MAX_AUDIO_BYTES]
    except Exception as e:
        logger.warning(f"[VentoMusic] media download failed: {e}")
        try:
            await status.edit_text("❌ Audio yuklab bo'lmadi. Qayta urinib ko'ring.")
        except Exception:
            pass
        return

    track = await vms.recognize_audio_bytes(data)
    if not track:
        try:
            await status.edit_text("❌ Qo'shiq aniqlanmadi. Aniqroq audio yuboring.")
        except Exception:
            pass
        return

    # Enrich with search preview/cover if missing
    if not track.get("preview_url") or not track.get("cover_url"):
        try:
            found = await vms.search_tracks(f"{track['title']} {track['artist']}", 3)
            if found:
                best = found[0]
                track["preview_url"] = track.get("preview_url") or best.get("preview_url", "")
                track["cover_url"] = track.get("cover_url") or best.get("cover_url", "")
                track["duration"] = track.get("duration") or best.get("duration", 0)
        except Exception:
            pass

    _SEARCH_RESULTS_CACHE[uid] = {"ts": time.time(), "query": "recognized", "results": [track]}
    try:
        await status.delete()
    except Exception:
        pass
    await _send_track_card(client, message.chat.id, track, 0)


# ===================== Commands & handlers =====================

@Client.on_message(filters.private & filters.command("music"), group=-6)
async def music_command(client: Client, message: Message):
    uid = message.from_user.id
    if not await get_music_enabled():
        await message.reply_text("❌ VentoMusic vaqtinchalik o'chirilgan.")
        return

    args = (message.text or "").partition(" ")[2].strip()

    # Reply to media -> recognize
    if message.reply_to_message and (
        message.reply_to_message.voice or message.reply_to_message.audio
        or message.reply_to_message.video or message.reply_to_message.video_note
    ):
        await _recognize_and_send(client, message.reply_to_message, uid)
        return

    if args:
        await _show_search_results(client, message, uid, args)
        return

    # Bare /music -> pending state
    _clean_pending()
    _PENDING[uid] = time.time()
    await message.reply_text(
        "🎵 **VentoMusic**\n\n"
        "Quyidagilardan birini yuboring (5 daqiqa ichida):\n"
        "• 🎤 Voice note / audio / video (qo'shiqni aniqlaydi)\n"
        "• 🔍 Qo'shiq yoki artist nomi (masalan: `Shape of You`)",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="vm_back:")
        ]])
    )


@Client.on_message(filters.private & (filters.voice | filters.audio | filters.video | filters.video_note), group=-6)
async def music_media_handler(client: Client, message: Message):
    """Recognize media sent while in pending state."""
    uid = message.from_user.id
    _clean_pending()
    if uid not in _PENDING:
        raise ContinuePropagation
    if not await get_music_enabled():
        _PENDING.pop(uid, None)
        await message.reply_text("❌ VentoMusic vaqtinchalik o'chirilgan.")
        return
    _PENDING.pop(uid, None)
    await _recognize_and_send(client, message, uid)


@Client.on_message(filters.private & filters.text & ~filters.command("music"), group=-1)
async def music_pending_text_handler(client: Client, message: Message):
    """Handle text while in pending state. MUST propagate when not pending."""
    uid = message.from_user.id
    _clean_pending()
    if uid not in _PENDING:
        raise ContinuePropagation
    if not await get_music_enabled():
        _PENDING.pop(uid, None)
        await message.reply_text("❌ VentoMusic vaqtinchalik o'chirilgan.")
        return
    _PENDING.pop(uid, None)
    text = (message.text or "").strip()
    if not text:
        raise ContinuePropagation
    await _show_search_results(client, message, uid, text)


# ===================== Callbacks =====================

@Client.on_callback_query(filters.regex(r"^vm_pick:(\d+)$"), group=-5)
async def vm_pick_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    idx = int(cq.matches[0].group(1))
    cached = _SEARCH_RESULTS_CACHE.get(uid)
    if not cached or time.time() - cached.get("ts", 0) > 3600:
        await cq.answer("❌ Qidiruv natijalari eskirgan. Qayta qidiring.", show_alert=True)
        return
    results = cached.get("results") or []
    if idx < 0 or idx >= len(results):
        await cq.answer("❌ Noto'g'ri tanlov.", show_alert=True)
        return
    track = results[idx]
    await cq.answer()
    await _send_track_card(client, cq.message.chat.id, track, idx)


@Client.on_callback_query(filters.regex(r"^vm_lyrics:(\d+)$"), group=-5)
async def vm_lyrics_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    idx = int(cq.matches[0].group(1))
    cached = _SEARCH_RESULTS_CACHE.get(uid)
    if not cached or time.time() - cached.get("ts", 0) > 3600:
        await cq.answer("❌ Qidiruv natijalari eskirgan. Qayta qidiring.", show_alert=True)
        return
    results = cached.get("results") or []
    if idx < 0 or idx >= len(results):
        await cq.answer("❌ Noto'g'ri tanlov.", show_alert=True)
        return
    track = results[idx]
    await cq.answer("📜 Matn qidirilmoqda...")

    lyrics = await vms.get_lyrics(track.get("artist", ""), track.get("title", ""))
    webapp_url = _mini_app_music_url(track)
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("🎤 Karaoke / Mini App", web_app=WebAppInfo(url=webapp_url))
    ]]) if webapp_url else None

    if not lyrics:
        await cq.message.reply_text(
            f"❌ **{track['title']}** uchun matn topilmadi.\n"
            "Karaoke uchun Mini App'dan foydalaning.",
            reply_markup=kb
        )
        return

    plain = (lyrics.get("plain_lyrics") or "").strip()
    synced = (lyrics.get("synced_lyrics") or "").strip()
    text = plain or synced
    if len(text) > 3800:
        text = text[:3800] + "\n..."
    header = f"📜 **{track['title']}** — {track['artist']}\n\n"
    await cq.message.reply_text(header + text, reply_markup=kb)


@Client.on_callback_query(filters.regex(r"^vm_back:$"), group=-5)
async def vm_back_callback(client: Client, cq: CallbackQuery):
    await cq.answer()
    try:
        await cq.message.delete()
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^vm_send_audio:(\d+)$"), group=-5)
async def vm_send_audio_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    idx = int(cq.matches[0].group(1))
    cached = _SEARCH_RESULTS_CACHE.get(uid)
    if not cached or time.time() - cached.get("ts", 0) > 3600:
        await cq.answer("❌ Qidiruv natijalari eskirgan. Qayta qidiring.", show_alert=True)
        return
    results = cached.get("results") or []
    if idx < 0 or idx >= len(results):
        await cq.answer("❌ Noto'g'ri tanlov.", show_alert=True)
        return
    track = results[idx]
    preview = track.get("preview_url") or ""
    if not preview:
        await cq.answer("❌ Bu trek uchun preview mavjud emas.", show_alert=True)
        return
    await cq.answer("🎧 Yuklanmoqda...")
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(preview) as r:
                if r.status != 200:
                    raise RuntimeError(f"HTTP {r.status}")
                data = await r.read()
        data = data[: vms.MAX_AUDIO_BYTES]
        await client.send_audio(
            cq.message.chat.id,
            audio=data,
            title=track.get("title", "VentoMusic"),
            performer=track.get("artist", ""),
            caption=f"🎵 {track.get('title','')} — {track.get('artist','')}",
        )
    except Exception as e:
        logger.warning(f"[VentoMusic] preview send failed: {e}")
        await cq.answer("❌ Preview yuborib bo'lmadi.", show_alert=True)


# ===================== Menu button (called from menu.py) =====================

@Client.on_message(filters.private & filters.text & filters.regex("^🎵 VentoMusic$"), group=-1)
async def ventomusic_menu_handler(client: Client, message: Message):
    """Handle VentoMusic menu button."""
    uid = message.from_user.id

    if not await get_music_enabled():
        await message.reply_text("⛔ VentoMusic vaqtinchalik o'chirilgan.")
        await message.stop_propagation()
        return

    webapp_url = _mini_app_music_url()
    rows = []
    if webapp_url:
        rows.append([InlineKeyboardButton("🎤 Karaoke / Mini App", web_app=WebAppInfo(url=webapp_url))])
    rows.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])

    await message.reply_text(
        "🎵 **VentoMusic**\n\n"
        "• 🎤 Voice note yuboring — qo'shiqni aniqlaydi (Shazam)\n"
        "• 🔍 Qo'shiq nomi yozing — qidiradi\n"
        "• 🎤 Karaoke uchun Mini App'dan foydalaning",
        reply_markup=InlineKeyboardMarkup(rows),
        parse_mode="Markdown"
    )
    await message.stop_propagation()
