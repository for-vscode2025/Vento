"""VentoMusic - Fast, server-lightweight music search & download plugin.

Zero-captcha multi-source music search with Telegram file_id cache.
"""
import asyncio
import aiosqlite
import logging
import os
import tempfile
import aiohttp
import yt_dlp
from typing import Optional, List, Dict, Tuple
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery

logger = logging.getLogger(__name__)

# Database path
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ventomusic.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

# Global semaphore to prevent server overload
DOWNLOAD_SEMAPHORE = asyncio.Semaphore(2)

# Music settings
MAX_RESULTS = 8
MAX_DURATION = 600  # 10 minutes

# In-memory search results cache (user_id -> list of tracks)
_SEARCH_RESULTS_CACHE: Dict[int, List[Dict]] = {}


async def _init_db():
    """Initialize SQLite database with WAL mode."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        
        # Music settings
        await db.execute("""
            CREATE TABLE IF NOT EXISTS music_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        
        # File ID cache
        await db.execute("""
            CREATE TABLE IF NOT EXISTS music_cache (
                track_uid TEXT PRIMARY KEY,
                file_id TEXT NOT NULL,
                title TEXT,
                performer TEXT,
                duration INTEGER,
                cached_at INTEGER DEFAULT 0
            )
        """)
        
        # Seed default music_enabled setting
        await db.execute(
            "INSERT INTO music_settings (key, value) VALUES ('music_enabled', '1') ON CONFLICT(key) DO NOTHING"
        )
        await db.commit()


async def get_music_enabled() -> bool:
    """Get music enabled status."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM music_settings WHERE key = 'music_enabled'"
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                return row[0].strip().lower() in ("1", "true", "yes", "on")
            return True  # Default enabled


async def set_music_enabled(enabled: bool) -> None:
    """Set music enabled status."""
    async with aiosqlite.connect(DB_PATH) as db:
        val = "1" if enabled else "0"
        await db.execute(
            "INSERT INTO music_settings (key, value) VALUES ('music_enabled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (val, val)
        )
        await db.commit()


async def get_cached_file_id(track_uid: str) -> Optional[str]:
    """Get cached file_id for a track."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT file_id FROM music_cache WHERE track_uid = ?",
            (track_uid,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


async def cache_file_id(track_uid: str, file_id: str, title: str, performer: str, duration: int) -> None:
    """Cache file_id for a track."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO music_cache (track_uid, file_id, title, performer, duration, cached_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(track_uid) DO UPDATE SET file_id = ?, cached_at = ?
        """, (track_uid, file_id, title, performer, duration, int(__import__("time").time()), file_id, int(__import__("time").time())))
        await db.commit()


async def search_soundcloud(query: str) -> List[Dict]:
    """Search SoundCloud using yt-dlp scsearch8:."""
    results = []
    try:
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'extract_flat': True,
            'max_downloads': MAX_RESULTS,
        }
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            search_url = f"scsearch8:{query}:{MAX_RESULTS}"
            info = ydl.extract_info(search_url, download=False)
            
            if info and 'entries' in info:
                for entry in info['entries'][:MAX_RESULTS]:
                    if entry:
                        duration = entry.get('duration', 0)
                        if duration and duration <= MAX_DURATION:
                            results.append({
                                'title': entry.get('title', 'Unknown'),
                                'artist': entry.get('uploader', 'Unknown'),
                                'duration': duration,
                                'url': entry.get('url', ''),
                                'source': 'soundcloud',
                                'track_uid': f"sc_{entry.get('id', '')}",
                            })
    except Exception as e:
        logger.warning(f"SoundCloud search failed: {e}")
    
    return results


async def search_audius(query: str) -> List[Dict]:
    """Search Audius using public API."""
    results = []
    try:
        async with aiohttp.ClientSession() as session:
            url = "https://discoveryprovider.audius.co/v1/tracks/search"
            params = {'query': query, 'limit': MAX_RESULTS}
            
            async with session.get(url, params=params) as response:
                if response.status == 200:
                    data = await response.json()
                    
                    if 'data' in data:
                        for track in data['data'][:MAX_RESULTS]:
                            duration = track.get('duration', 0) / 1000  # Convert ms to seconds
                            if duration <= MAX_DURATION:
                                results.append({
                                    'title': track.get('title', 'Unknown'),
                                    'artist': track.get('user', {}).get('name', 'Unknown'),
                                    'duration': int(duration),
                                    'url': f"https://audius.co{track.get('permalink', '')}",
                                    'source': 'audius',
                                    'track_uid': f"au_{track.get('id', '')}",
                                })
    except Exception as e:
        logger.warning(f"Audius search failed: {e}")
    
    return results


async def search_youtube(query: str) -> List[Dict]:
    """Search YouTube using yt-dlp ytsearch8: (fallback)."""
    results = []
    try:
        ydl_opts = {
            'quiet': True,
            'no_warnings': True,
            'extract_flat': True,
            'max_downloads': MAX_RESULTS,
        }
        
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            search_url = f"ytsearch8:{query}:{MAX_RESULTS}"
            info = ydl.extract_info(search_url, download=False)
            
            if info and 'entries' in info:
                for entry in info['entries'][:MAX_RESULTS]:
                    if entry:
                        duration = entry.get('duration', 0)
                        if duration and duration <= MAX_DURATION:
                            results.append({
                                'title': entry.get('title', 'Unknown'),
                                'artist': entry.get('uploader', 'Unknown'),
                                'duration': duration,
                                'url': entry.get('url', ''),
                                'source': 'youtube',
                                'track_uid': f"yt_{entry.get('id', '')}",
                            })
    except Exception as e:
        logger.warning(f"YouTube search failed: {e}")
    
    return results


async def search_music(query: str) -> List[Dict]:
    """Search music from multiple sources."""
    if not await get_music_enabled():
        return []
    
    # Search SoundCloud first (captcha-free)
    results = await search_soundcloud(query)
    
    # If not enough results, try Audius
    if len(results) < MAX_RESULTS:
        audius_results = await search_audius(query)
        for r in audius_results:
            if r['track_uid'] not in [x['track_uid'] for x in results]:
                results.append(r)
                if len(results) >= MAX_RESULTS:
                    break
    
    # Fallback to YouTube if still not enough
    if len(results) < MAX_RESULTS:
        youtube_results = await search_youtube(query)
        for r in youtube_results:
            if r['track_uid'] not in [x['track_uid'] for x in results]:
                results.append(r)
                if len(results) >= MAX_RESULTS:
                    break
    
    return results[:MAX_RESULTS]


def format_duration(seconds: int) -> str:
    """Format duration as MM:SS."""
    minutes = seconds // 60
    secs = seconds % 60
    return f"{minutes:02d}:{secs:02d}"


async def download_and_send_track(
    client: Client,
    user_id: int,
    track: Dict,
    bot_username: str
) -> str:
    """Download track and send to user with caching."""
    track_uid = track['track_uid']
    
    # Check cache first
    cached_file_id = await get_cached_file_id(track_uid)
    if cached_file_id:
        try:
            # Get caption based on NoAds status
            from database import has_noads, is_active_free_trial
            if await has_noads(user_id) or await is_active_free_trial(user_id):
                caption = "🎵 VentoMusic orqali yuklandi ✅"
            else:
                caption = f"🎵 VentoMusic (@{bot_username}) orqali yuklandi ✅"
            
            await client.send_audio(
                user_id,
                cached_file_id,
                caption=caption
            )
            return "✅ Keshdan yuborildi!"
        except Exception as e:
            logger.warning(f"Failed to send cached audio: {e}")
            # Continue to download if cache fails
    
    # Download with semaphore
    async with DOWNLOAD_SEMAPHORE:
        try:
            # Download to temp file
            with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as tmp_file:
                tmp_path = tmp_file.name
            
            ydl_opts = {
                'quiet': True,
                'no_warnings': True,
                'format': 'bestaudio/best',
                'outtmpl': tmp_path,
                'postprocessors': [{
                    'key': 'FFmpegExtractAudio',
                    'preferredcodec': 'mp3',
                    'preferredquality': '192',
                }],
            }
            
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([track['url']])
            
            # Send audio
            from database import has_noads, is_active_free_trial
            if await has_noads(user_id) or await is_active_free_trial(user_id):
                caption = "🎵 VentoMusic orqali yuklandi ✅"
            else:
                caption = f"🎵 VentoMusic (@{bot_username}) orqali yuklandi ✅"
            
            msg = await client.send_audio(
                user_id,
                tmp_path,
                title=track['title'],
                performer=track['artist'],
                duration=track['duration'],
                caption=caption
            )
            
            # Cache file_id
            if msg and msg.audio and msg.audio.file_id:
                await cache_file_id(
                    track_uid,
                    msg.audio.file_id,
                    track['title'],
                    track['artist'],
                    track['duration']
                )
            
            # Delete temp file
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
            
            return "✅ Yuklab yuborildi!"
            
        except Exception as e:
            logger.error(f"Download failed: {e}")
            # Clean up temp file
            try:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
            except Exception:
                pass
            return f"❌ Xatolik: {str(e)}"


# Initialize database on module load
async def init_ventomusic():
    await _init_db()
    logger.info("VentoMusic module initialized")


# ===================== Message Handlers =====================

@Client.on_message(filters.text & filters.private)
async def music_search_handler(client: Client, message: Message):
    """Handle music search requests."""
    text = (message.text or "").strip()
    
    # Check if this is a music search (starts with /music or contains music keywords)
    if not text.startswith("/music") and not text.lower().startswith("music "):
        raise ContinuePropagation
    
    if not await get_music_enabled():
        await message.reply_text("❌ VentoMusic vaqtinchalik o'chirilgan.")
        return
    
    # Extract query
    if text.startswith("/music"):
        query = text[6:].strip()
    else:
        query = text[6:].strip()  # Remove "music " prefix
    
    if not query:
        await message.reply_text(
            "🎵 **VentoMusic**\n\n"
            "Qo'shiq nomini yuboring:\n\n"
            "Masalan: `/music Shape of You` yoki `music Shape of You`",
            parse_mode="Markdown"
        )
        return
    
    # Search
    await message.reply_text("🔍 Qidirilmoqda...")
    
    results = await search_music(query)
    
    if not results:
        await message.reply_text("❌ Hech narsa topilmadi. Boshqa so'z bilan urinib ko'ring.")
        return
    
    # Cache search results for this user
    _SEARCH_RESULTS_CACHE[uid] = results
    
    # Build results keyboard
    buttons = []
    for i, track in enumerate(results[:MAX_RESULTS], 1):
        duration_str = format_duration(track['duration'])
        button_text = f"{i}. {track['title']} - {track['artist']} ({duration_str})"
        buttons.append([InlineKeyboardButton(button_text, callback_data=f"vm_download_{track['track_uid']}")])
    
    buttons.append([InlineKeyboardButton("❌ Bekor qilish", callback_data="vm_cancel")])
    
    kb = InlineKeyboardMarkup(buttons)
    
    await message.reply_text(
        f"🎵 **{len(results)} ta qo'shiq topildi:**\n\n"
        f"Tanlang:",
        reply_markup=kb,
        parse_mode="Markdown"
    )


@Client.on_callback_query(filters.regex("^vm_download_"))
async def music_download_callback(client: Client, cq: CallbackQuery):
    """Handle music download callback."""
    uid = cq.from_user.id
    track_uid = cq.data.replace("vm_download_", "")
    
    if not await get_music_enabled():
        await cq.answer("❌ VentoMusic vaqtinchalik o'chirilgan.", show_alert=True)
        return
    
    # Get track from cache
    user_results = _SEARCH_RESULTS_CACHE.get(uid, [])
    track = None
    for t in user_results:
        if t['track_uid'] == track_uid:
            track = t
            break
    
    if not track:
        await cq.answer("❌ Qidiruv natijalari eskirgan. Qayta qidiring.", show_alert=True)
        return
    
    # Download and send
    await cq.answer("⏳ Yuklanmoqda...")
    
    from config import bot_client as _bot_client
    bot_username = getattr(_bot_client.me, "username", "bot") if _bot_client else "bot"
    
    result = await download_and_send_track(client, uid, track, bot_username)
    
    # Update message
    await cq.message.edit_text(result)
    
    # Clear cache after download
    _SEARCH_RESULTS_CACHE.pop(uid, None)


@Client.on_callback_query(filters.regex("^vm_cancel$"))
async def music_cancel_callback(client: Client, cq: CallbackQuery):
    """Handle cancel callback."""
    await cq.message.delete()
    await cq.answer()


@Client.on_message(filters.private & filters.text & filters.regex("^🎵 VentoMusic$"), group=-1)
async def ventomusic_menu_handler(client: Client, message: Message):
    """Handle VentoMusic menu button."""
    uid = message.from_user.id
    
    if not await get_music_enabled():
        await message.reply_text("⛔ VentoMusic vaqtinchalik o'chirilgan.")
        await message.stop_propagation()
        return
    
    await message.reply_text(
        "🎵 **VentoMusic - Musiqa Qidiruvi**\n\n"
        "Qo'shiq nomi yoki artist nomini yuboring:",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")
        ]]),
        parse_mode="Markdown"
    )
    await message.stop_propagation()
