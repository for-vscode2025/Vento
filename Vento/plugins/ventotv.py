"""VentoTV - Live football/TV streaming via RTMP relay.

Features:
- SQLite storage for RTMP settings and stream presets
- FFmpeg -c copy zero-reencode relay to Telegram RTMP
- Auto-restart on network drop
- Admin broadcast controls
- User viewing via News Channel and Mini App
- 2-stage premiere flow (waiting room -> video -> auto-stop)
- Video file upload support
- YouTube URL resolution via yt-dlp
"""
import asyncio
import aiosqlite
import logging
import os
import re
import subprocess
from typing import Optional, List, Dict
from datetime import datetime

from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery, WebAppInfo

logger = logging.getLogger(__name__)

# Database path
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ventotv.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

try:
    import httpx as _httpx
except ImportError:
    _httpx = None

# Global FFmpeg process reference
_ffmpeg_process: Optional[subprocess.Popen] = None
_ffmpeg_task: Optional[asyncio.Task] = None


async def _init_db():
    """Initialize SQLite database with WAL mode."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        
        # Settings table
        await db.execute("""
            CREATE TABLE IF NOT EXISTS tv_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        
        # Stream presets table
        await db.execute("""
            CREATE TABLE IF NOT EXISTS stream_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                stream_url TEXT NOT NULL,
                stream_type TEXT NOT NULL,
                file_id TEXT,
                duration INTEGER DEFAULT 0,
                created_at INTEGER DEFAULT (strftime('%s', 'now'))
            )
        """)
        
        # Insert default settings if not exist
        await db.execute("""
            INSERT OR IGNORE INTO tv_settings (key, value) VALUES
            ('rtmp_server_url', ''),
            ('rtmp_stream_key', ''),
            ('active_match_title', ''),
            ('active_source_url', ''),
            ('stream_status', 'stopped'),
            ('stream_stage', 'idle'),
            ('active_preset_id', '0')
        """)
        
        await db.commit()


# ===================== Settings Management =====================

async def get_tv_setting(key: str) -> str:
    """Get a TV setting value."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM tv_settings WHERE key = ?",
            (key,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_tv_setting(key: str, value: str) -> bool:
    """Set a TV setting value."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO tv_settings (key, value) VALUES (?, ?)",
            (key, value)
        )
        await db.commit()
    return True


async def get_rtmp_server_url() -> str:
    return await get_tv_setting("rtmp_server_url")


async def set_rtmp_server_url(url: str) -> bool:
    return await set_tv_setting("rtmp_server_url", url)


async def get_rtmp_stream_key() -> str:
    return await get_tv_setting("rtmp_stream_key")


async def set_rtmp_stream_key(key: str) -> bool:
    return await set_tv_setting("rtmp_stream_key", key)


async def get_active_match_title() -> str:
    return await get_tv_setting("active_match_title")


async def set_active_match_title(title: str) -> bool:
    return await set_tv_setting("active_match_title", title)


async def get_active_source_url() -> str:
    return await get_tv_setting("active_source_url")


async def set_active_source_url(url: str) -> bool:
    return await set_tv_setting("active_source_url", url)


async def get_stream_status() -> str:
    return await get_tv_setting("stream_status")


async def set_stream_status(status: str) -> bool:
    return await set_tv_setting("stream_status", status)


async def get_stream_stage() -> str:
    return await get_tv_setting("stream_stage")


async def set_stream_stage(stage: str) -> bool:
    return await set_tv_setting("stream_stage", stage)


async def get_active_preset_id() -> int:
    return int(await get_tv_setting("active_preset_id") or "0")


async def set_active_preset_id(preset_id: int) -> bool:
    return await set_tv_setting("active_preset_id", str(preset_id))


# ===================== Stream Presets Management =====================

async def add_stream_preset(title: str, category: str, stream_url: str, stream_type: str, file_id: str = None, duration: int = 0) -> int:
    """Add a stream preset."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO stream_presets (title, category, stream_url, stream_type, file_id, duration) VALUES (?, ?, ?, ?, ?, ?)",
            (title, category, stream_url, stream_type, file_id, duration)
        )
        await db.commit()
        return cursor.lastrowid


async def get_stream_presets(category: str = None) -> List[Dict]:
    """Get all stream presets, optionally filtered by category."""
    async with aiosqlite.connect(DB_PATH) as db:
        if category:
            async with db.execute(
                "SELECT id, title, category, stream_url, stream_type, file_id, duration FROM stream_presets WHERE category = ? ORDER BY title",
                (category,)
            ) as cursor:
                rows = await cursor.fetchall()
        else:
            async with db.execute(
                "SELECT id, title, category, stream_url, stream_type, file_id, duration FROM stream_presets ORDER BY title"
            ) as cursor:
                rows = await cursor.fetchall()
        
        return [
            {
                "id": row[0],
                "title": row[1],
                "category": row[2],
                "stream_url": row[3],
                "stream_type": row[4],
                "file_id": row[5],
                "duration": row[6]
            }
            for row in rows
        ]


async def delete_stream_preset(preset_id: int) -> bool:
    """Delete a stream preset."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM stream_presets WHERE id = ?", (preset_id,))
        await db.commit()
    return True


async def get_stream_preset(preset_id: int) -> Optional[Dict]:
    """Get a single stream preset."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, title, category, stream_url, stream_type, file_id, duration FROM stream_presets WHERE id = ?",
            (preset_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "id": row[0],
                    "title": row[1],
                    "category": row[2],
                    "stream_url": row[3],
                    "stream_type": row[4],
                    "file_id": row[5],
                    "duration": row[6]
                }
    return None


# ===================== YouTube URL Resolution =====================

async def resolve_youtube_url(url: str) -> Optional[str]:
    """Resolve YouTube URL to direct stream URL using yt-dlp."""
    try:
        cmd = ["yt-dlp", "-g", "-f", "best", url]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await proc.communicate()
        
        if proc.returncode == 0:
            lines = stdout.decode().strip().split('\n')
            if lines:
                return lines[0]  # First line is the direct URL
        logger.warning(f"yt-dlp failed: {stderr.decode()}")
        return None
    except Exception as e:
        logger.error(f"Failed to resolve YouTube URL: {e}")
        return None


# ===================== FFmpeg RTMP Stream Manager =====================

async def start_waiting_room() -> bool:
    """Stage 1: Start lightweight FFmpeg with static waiting screen."""
    global _ffmpeg_process, _ffmpeg_task
    
    if _ffmpeg_process and _ffmpeg_process.poll() is None:
        logger.warning("FFmpeg process already running")
        return False
    
    rtmp_server = await get_rtmp_server_url()
    rtmp_key = await get_rtmp_stream_key()
    
    if not rtmp_server or not rtmp_key:
        logger.error("RTMP server URL or stream key not configured")
        return False
    
    await set_stream_stage("waiting")
    await set_stream_status("starting")
    
    rtmp_target = f"{rtmp_server.rstrip('/')}/{rtmp_key}"
    
    # FFmpeg command with static waiting screen (lavfi) and silent audio
    cmd = [
        "ffmpeg",
        "-re",
        "-f", "lavfi",
        "-i", "color=c=black:s=1280x720:d=1:r=30",
        "-f", "lavfi",
        "-i", "anullsrc",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-tune", "zerolatency",
        "-c:a", "aac",
        "-b:a", "128k",
        "-f", "flv",
        rtmp_target
    ]
    
    try:
        _ffmpeg_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE
        )
        
        await set_stream_status("running")
        logger.info(f"FFmpeg waiting room started -> {rtmp_target}")
        
        # Start monitoring task
        _ffmpeg_task = asyncio.create_task(_monitor_ffmpeg_process())
        
        return True
    except Exception as e:
        logger.error(f"Failed to start waiting room: {e}")
        await set_stream_status("error")
        await set_stream_stage("idle")
        return False


async def start_video_stream(preset_id: int) -> bool:
    """Stage 2: Transition to actual video stream."""
    global _ffmpeg_process, _ffmpeg_task
    
    preset = await get_stream_preset(preset_id)
    if not preset:
        logger.error(f"Preset {preset_id} not found")
        return False
    
    # Stop current stream first
    await stop_rtmp_stream()
    
    rtmp_server = await get_rtmp_server_url()
    rtmp_key = await get_rtmp_stream_key()
    
    if not rtmp_server or not rtmp_key:
        logger.error("RTMP server URL or stream key not configured")
        return False
    
    await set_active_preset_id(preset_id)
    await set_active_match_title(preset["title"])
    await set_stream_stage("playing")
    await set_stream_status("starting")
    
    rtmp_target = f"{rtmp_server.rstrip('/')}/{rtmp_key}"
    
    # Determine source
    if preset["stream_type"] == "tg_video" and preset["file_id"]:
        # For Telegram video files, we'd need to download first
        # For now, use stream_url as fallback
        source_url = preset["stream_url"]
    else:
        source_url = preset["stream_url"]
    
    # FFmpeg command for video streaming (no loop for movies/cartoons)
    cmd = [
        "ffmpeg",
        "-re",
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "5",
        "-i", source_url,
        "-c", "copy",
        "-f", "flv",
        rtmp_target
    ]
    
    try:
        _ffmpeg_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE
        )
        
        await set_stream_status("running")
        logger.info(f"FFmpeg video stream started: {preset['title']} -> {rtmp_target}")
        
        # Start monitoring task
        _ffmpeg_task = asyncio.create_task(_monitor_ffmpeg_process(auto_stop=True))
        
        return True
    except Exception as e:
        logger.error(f"Failed to start video stream: {e}")
        await set_stream_status("error")
        await set_stream_stage("idle")
        return False


async def start_rtmp_stream(source_url: str, match_title: str = "") -> bool:
    """Start FFmpeg RTMP relay process (legacy - for direct streaming)."""
    global _ffmpeg_process, _ffmpeg_task
    
    if _ffmpeg_process and _ffmpeg_process.poll() is None:
        logger.warning("FFmpeg process already running")
        return False
    
    rtmp_server = await get_rtmp_server_url()
    rtmp_key = await get_rtmp_stream_key()
    
    if not rtmp_server or not rtmp_key:
        logger.error("RTMP server URL or stream key not configured")
        return False
    
    await set_active_source_url(source_url)
    await set_active_match_title(match_title)
    await set_stream_stage("playing")
    await set_stream_status("starting")
    
    rtmp_target = f"{rtmp_server.rstrip('/')}/{rtmp_key}"
    
    # FFmpeg command with auto-reconnect and -c copy (zero re-encode)
    cmd = [
        "ffmpeg",
        "-re",  # Read input at native frame rate
        "-reconnect", "1",
        "-reconnect_streamed", "1",
        "-reconnect_delay_max", "5",
        "-i", source_url,
        "-c", "copy",  # Zero re-encode (copy streams directly)
        "-f", "flv",
        rtmp_target
    ]
    
    try:
        _ffmpeg_process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.PIPE
        )
        
        await set_stream_status("running")
        logger.info(f"FFmpeg RTMP stream started: {match_title} -> {rtmp_target}")
        
        # Start monitoring task
        _ffmpeg_task = asyncio.create_task(_monitor_ffmpeg_process())
        
        return True
    except Exception as e:
        logger.error(f"Failed to start FFmpeg: {e}")
        await set_stream_status("error")
        await set_stream_stage("idle")
        return False


async def stop_rtmp_stream() -> bool:
    """Stop FFmpeg RTMP relay process."""
    global _ffmpeg_process, _ffmpeg_task
    
    if _ffmpeg_task:
        _ffmpeg_task.cancel()
        try:
            await _ffmpeg_task
        except asyncio.CancelledError:
            pass
        _ffmpeg_task = None
    
    if _ffmpeg_process:
        try:
            _ffmpeg_process.terminate()
            _ffmpeg_process.wait(timeout=5)
        except Exception:
            try:
                _ffmpeg_process.kill()
                _ffmpeg_process.wait(timeout=5)
            except Exception:
                pass
        _ffmpeg_process = None
    
    await set_stream_status("stopped")
    await set_stream_stage("idle")
    await set_active_preset_id(0)
    logger.info("FFmpeg RTMP stream stopped")
    return True


async def _monitor_ffmpeg_process(auto_stop: bool = False):
    """Monitor FFmpeg process and auto-restart on crash (or auto-stop for movies)."""
    global _ffmpeg_process
    
    while True:
        if _ffmpeg_process is None:
            break
        
        return_code = _ffmpeg_process.poll()
        if return_code is not None:
            stage = await get_stream_stage()
            
            if auto_stop and stage == "playing":
                # Auto-stop for movies/cartoons when FFmpeg exits naturally
                logger.info("FFmpeg exited naturally (video ended), auto-stopping...")
                await set_stream_status("stopped")
                await set_stream_stage("idle")
                await set_active_preset_id(0)
                
                # Notify admin
                try:
                    from config import bot_client as _bot_client
                    from config import ADMIN_IDS
                    if _bot_client and ADMIN_IDS:
                        await _bot_client.send_message(
                            ADMIN_IDS[0],
                            "✅ Efir yakunlandi va avtomatik o'chirildi!"
                        )
                except Exception as e:
                    logger.warning(f"Failed to notify admin: {e}")
                break
            else:
                # Auto-restart for live streams
                logger.warning(f"FFmpeg process exited with code {return_code}, attempting restart...")
                await set_stream_status("restarting")
                
                source_url = await get_active_source_url()
                match_title = await get_active_match_title()
                
                if source_url:
                    await asyncio.sleep(5)
                    await start_rtmp_stream(source_url, match_title)
                else:
                    await set_stream_status("stopped")
                    await set_stream_stage("idle")
                break
        
        await asyncio.sleep(5)


async def get_current_stream_info() -> Dict:
    """Get current stream information."""
    status = await get_stream_status()
    match_title = await get_active_match_title()
    source_url = await get_active_source_url()
    
    return {
        "status": status,
        "match_title": match_title,
        "source_url": source_url,
        "is_live": status == "running"
    }


# ===================== Bot Menu Handler =====================

async def ventotv_menu_handler(client: Client, message: Message):
    """Handle VentoTV menu button click."""
    from plugins.ventonews import get_news_channel_link
    
    stream_info = await get_current_stream_info()
    channel_link = await get_news_channel_link()
    
    if stream_info["is_live"] and stream_info["match_title"]:
        text = (
            f"🔴 **JONLI EFIR (Yangiliklar kanalida)**\n\n"
            f"📺 {stream_info['match_title']}\n\n"
            f"Quyidagi platformalarda tomosha qilishingiz mumkin:"
        )
    else:
        text = (
            "📺 **VentoTV**\n\n"
            "Hozircha jonli efir yo'q.\n\n"
            "Tez orada yangiliklar kanalida jonli futbol o'yinlari va TV kanallar efirga uzatiladi!"
        )
    
    buttons = []
    
    if channel_link:
        buttons.append([
            InlineKeyboardButton("🔴 Yangiliklar kanalida tomosha qilish", url=channel_link)
        ])
    
    _uname = getattr(__import__("config"), "BOT_USERNAME", "") or ""
    buttons.append([
        InlineKeyboardButton("📱 Mini App (vOS) Pleyerda ochish", url=f"https://t.me/{_uname}/ventotv" if _uname else "https://t.me/")
    ])
    
    buttons.append([
        InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")
    ])
    
    await message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )


# ===================== Admin TV Management =====================

async def admin_tv_menu(client: Client, cq: CallbackQuery):
    """Show VentoTV admin management menu."""
    from config import user_states
    
    stream_info = await get_current_stream_info()
    stream_stage = await get_stream_stage()
    rtmp_url = await get_rtmp_server_url()
    rtmp_key = await get_rtmp_stream_key()
    
    # Mask stream key for security
    masked_key = "***" if rtmp_key else ""
    
    status_label = "🟢 Jonli" if stream_info["is_live"] else "🔴 O'chiq"
    stage_label = {
        "idle": "⏸ Kutish",
        "waiting": "⏳ Kutish xonasi",
        "playing": "▶️ Efir"
    }.get(stream_stage, "⏸ Kutish")
    
    # Get preset counts
    presets = await get_stream_presets()
    football_count = len([p for p in presets if p["category"] == "football"])
    movies_count = len([p for p in presets if p["category"] == "movies"])
    cartoons_count = len([p for p in presets if p["category"] == "cartoons"])
    tv_count = len([p for p in presets if p["category"] == "tv"])
    
    lines = [
        "📺 **VentoTV boshqaruvi**\n",
        f"📊 Efir holati: {status_label} ({stage_label})",
        "",
        f"🔴 RTMP Server: `{rtmp_url}`" if rtmp_url else "🔴 RTMP Server: ⚠️ Sozlanmagan",
        f"🔑 Stream Key: `{masked_key}`",
        "",
        f"⚽️ Futbol: {football_count} ta",
        f"🎬 Kinolar: {movies_count} ta",
        f"🧸 Multfilmlar: {cartoons_count} ta",
        f"📺 TV Kanallar: {tv_count} ta",
    ]
    
    if stream_info["is_live"] and stream_info["match_title"]:
        lines.append(f"\n🔴 Hozirgi efir: {stream_info['match_title']}")
    
    buttons = [
        [InlineKeyboardButton("🔧 RTMP Sozlamalari", callback_data="tv_admin_rtmp")],
    ]
    
    # Force stop button (always available when stream is running)
    if stream_info["is_live"]:
        buttons.append([InlineKeyboardButton("⏹ Efirni hozir to'xtatish", callback_data="tv_admin_stop")])
    
    # Stage-specific buttons
    if not stream_info["is_live"]:
        buttons.append([InlineKeyboardButton("⏳ Kutish xonasini ochish", callback_data="tv_admin_waiting_room")])
        buttons.append([InlineKeyboardButton("▶️ Videoni boshlash", callback_data="tv_admin_start_video")])
    elif stream_stage == "waiting":
        buttons.append([InlineKeyboardButton("▶️ Videoni boshlash", callback_data="tv_admin_start_video")])
    
    buttons.append([
        InlineKeyboardButton("➕ Kanal qo'shish", callback_data="tv_admin_add_preset"),
        InlineKeyboardButton("📋 Kanallar ro'yxati", callback_data="tv_admin_presets")
    ])
    buttons.append([
        InlineKeyboardButton("📺 Mini App kanallari (HLS)", callback_data="vtv_channels")
    ])
    buttons.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tv_admin_rtmp$"))
async def tv_admin_rtmp_callback(client: Client, cq: CallbackQuery):
    """Show RTMP settings."""
    rtmp_url = await get_rtmp_server_url()
    rtmp_key = await get_rtmp_stream_key()
    
    masked_key = "***" if rtmp_key else ""
    
    lines = [
        "🔧 **RTMP Sozlamalari**\n",
        f"🔴 RTMP Server: `{rtmp_url}`" if rtmp_url else "🔴 RTMP Server: ⚠️ Sozlanmagan",
        f"🔑 Stream Key: `{masked_key}`",
        "",
        "RTMP server URL va stream keyni o'zgartirish uchun quyidagi formatda yuboring:\n\n"
        "`rtmp_url|stream_key`\n\n"
        "Masalan: `rtmp://a.rtmp.youtube.com/live2|abcd1234-abcd-1234-abcd-1234abcd1234`"
    ]
    
    buttons = [
        [InlineKeyboardButton("✏️ O'zgartirish", callback_data="tv_admin_set_rtmp")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")]
    ]
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tv_admin_set_rtmp$"))
async def tv_admin_set_rtmp_callback(client: Client, cq: CallbackQuery):
    """Start RTMP settings input."""
    from config import user_states
    user_states[cq.from_user.id] = "tv_admin_set_rtmp"
    
    await cq.message.edit_text(
        "✏️ **RTMP Sozlamalari**\n\n"
        "RTMP server URL va stream keyni quyidagi formatda yuboring:\n\n"
        "`rtmp_url|stream_key`\n\n"
        "Masalan: `rtmp://a.rtmp.youtube.com/live2|abcd1234-abcd-1234-abcd-1234abcd1234`",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tv")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tv_admin_start$"))
async def tv_admin_start_callback(client: Client, cq: CallbackQuery):
    """Show stream preset selection for starting live stream."""
    presets = await get_stream_presets()
    
    if not presets:
        await cq.answer("❌ Avval kanal qo'shing!", show_alert=True)
        return
    
    lines = ["▶️ **Jonli Efirni Boshlash**\n\nKanalni tanlang:"]
    buttons = []
    
    for preset in presets:
        category_emoji = {
            "football": "⚽️",
            "tv": "📺",
            "series": "🎬"
        }.get(preset["category"], "📺")
        
        buttons.append([
            InlineKeyboardButton(
                f"{category_emoji} {preset['title']}",
                callback_data=f"tv_start_{preset['id']}"
            )
        ])
    
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^tv_start_(\d+)$"))
async def tv_start_preset_callback(client: Client, cq: CallbackQuery):
    """Start stream from preset."""
    preset_id = int(cq.matches[0].group(1))
    preset = await get_stream_preset(preset_id)
    
    if not preset:
        await cq.answer("❌ Kanal topilmadi", show_alert=True)
        return
    
    success = await start_rtmp_stream(preset["stream_url"], preset["title"])
    
    if success:
        await cq.answer(f"▶️ {preset['title']} efirga uzatilmoqda...", show_alert=True)
    else:
        await cq.answer("❌ Efirni boshlashda xatolik", show_alert=True)
    
    await admin_tv_menu(client, cq)


@Client.on_callback_query(filters.regex("^tv_admin_stop$"))
async def tv_admin_stop_callback(client: Client, cq: CallbackQuery):
    """Stop live stream (force-stop anytime)."""
    await stop_rtmp_stream()
    await cq.answer("⏹ Efir to'xtatildi", show_alert=True)
    await admin_tv_menu(client, cq)


@Client.on_callback_query(filters.regex("^tv_admin_waiting_room$"))
async def tv_admin_waiting_room_callback(client: Client, cq: CallbackQuery):
    """Start waiting room stream."""
    success = await start_waiting_room()
    if success:
        await cq.answer("⏳ Kutish xonasi ochildi", show_alert=True)
    else:
        await cq.answer("❌ Kutish xonasini ochishda xatolik", show_alert=True)
    await admin_tv_menu(client, cq)


@Client.on_callback_query(filters.regex("^tv_admin_start_video$"))
async def tv_admin_start_video_callback(client: Client, cq: CallbackQuery):
    """Show preset selection for starting video stream."""
    presets = await get_stream_presets()
    
    if not presets:
        await cq.answer("❌ Avval kanal qo'shing!", show_alert=True)
        return
    
    lines = ["▶️ **Videoni boshlash**\n\nKanalni tanlang:"]
    buttons = []
    
    for preset in presets:
        category_emoji = {
            "football": "⚽️",
            "movies": "🎬",
            "cartoons": "🧸",
            "tv": "📺"
        }.get(preset["category"], "📺")
        
        buttons.append([
            InlineKeyboardButton(
                f"{category_emoji} {preset['title']}",
                callback_data=f"tv_play_{preset['id']}"
            )
        ])
    
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^tv_play_(\d+)$"))
async def tv_play_preset_callback(client: Client, cq: CallbackQuery):
    """Start video stream from preset."""
    preset_id = int(cq.matches[0].group(1))
    success = await start_video_stream(preset_id)
    
    if success:
        await cq.answer("▶️ Video efirga uzatilmoqda...", show_alert=True)
    else:
        await cq.answer("❌ Videoni boshlashda xatolik", show_alert=True)
    
    await admin_tv_menu(client, cq)


@Client.on_callback_query(filters.regex("^tv_admin_add_preset$"))
async def tv_admin_add_preset_callback(client: Client, cq: CallbackQuery):
    """Start preset addition."""
    from config import user_states
    user_states[cq.from_user.id] = "tv_admin_add_preset_title"
    
    await cq.message.edit_text(
        "➕ **Kanal qo'shish**\n\n"
        "Kanal nomini yuboring:",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tv")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tv_admin_presets$"))
async def tv_admin_presets_callback(client: Client, cq: CallbackQuery):
    """Show all presets."""
    presets = await get_stream_presets()
    
    if not presets:
        await cq.answer("📋 Kanallar yo'q", show_alert=True)
        return
    
    lines = ["📋 **Kanallar ro'yxati**\n"]
    buttons = []
    
    for preset in presets:
        category_emoji = {
            "football": "⚽️",
            "tv": "📺",
            "series": "🎬"
        }.get(preset["category"], "📺")
        
        lines.append(f"\n{category_emoji} {preset['title']}")
        lines.append(f"   URL: {preset['stream_url'][:50]}...")
        lines.append(f"   Turi: {preset['stream_type']}")
        
        buttons.append([
            InlineKeyboardButton(f"🗑 {preset['title']}", callback_data=f"tv_del_{preset['id']}")
        ])
    
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^tv_del_(\d+)$"))
async def tv_del_preset_callback(client: Client, cq: CallbackQuery):
    """Delete preset."""
    preset_id = int(cq.matches[0].group(1))
    await delete_stream_preset(preset_id)
    await cq.answer("🗑 Kanal o'chirildi", show_alert=True)
    await tv_admin_presets_callback(client, cq)


@Client.on_message(filters.private & ~filters.bot, group=-10)
async def tv_admin_input_handler(client: Client, message: Message):
    """Handle admin input for TV settings."""
    from config import user_states
    from pyrogram import ContinuePropagation
    
    uid = message.from_user.id
    state = user_states.get(uid)
    
    if state == "tv_admin_set_rtmp":
        raw = (message.text or "").strip()
        if "|" in raw:
            parts = raw.split("|", 1)
            rtmp_url = parts[0].strip()
            rtmp_key = parts[1].strip()
            
            await set_rtmp_server_url(rtmp_url)
            await set_rtmp_stream_key(rtmp_key)
            
            user_states.pop(uid, None)
            await message.reply_text(
                f"✅ RTMP sozlandi!\n\n"
                f"Server: `{rtmp_url}`\n"
                f"Key: `***`",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")
                ]]),
                parse_mode="Markdown"
            )
        else:
            await message.reply_text(
                "❌ Noto'g'ri format. `rtmp_url|stream_key` formatida yuboring.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tv")
                ]])
            )
        await message.stop_propagation()
        return
    
    if state == "tv_admin_add_preset_title":
        title = (message.text or "").strip()
        if not title:
            await message.reply_text("❌ Nom bo'sh bo'lishi mumkin emas.")
            return
        
        user_states[uid] = f"tv_admin_add_preset_category|{title}"
        await message.reply_text(
            "Kategoriyani tanlang:\n\n"
            "⚽️ Futbol\n"
            "🎬 Kinolar\n"
            "🧸 Multfilmlar\n"
            "📺 TV Kanallar",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⚽️ Futbol", callback_data="tv_cat_football")],
                [InlineKeyboardButton("🎬 Kinolar", callback_data="tv_cat_movies")],
                [InlineKeyboardButton("🧸 Multfilmlar", callback_data="tv_cat_cartoons")],
                [InlineKeyboardButton("📺 TV Kanallar", callback_data="tv_cat_tv")],
                [InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tv")]
            ])
        )
        await message.stop_propagation()
        return
    
    if isinstance(state, str) and state.startswith("tv_admin_add_preset_category|"):
        parts = state.split("|", 1)
        title = parts[1] if len(parts) > 1 else ""
        user_states[uid] = f"tv_admin_add_preset_url|{title}|{cq.data if hasattr(message, 'data') else ''}"
        await message.reply_text(
            "Stream URL manbasini yuboring:\n\n"
            "Masalan: `https://example.com/stream.m3u8`",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tv")
            ]])
        )
        await message.stop_propagation()
        return
    
    if isinstance(state, str) and state.startswith("tv_admin_add_preset_url|"):
        parts = state.split("|", 2)
        title = parts[1] if len(parts) > 1 else ""
        category = parts[2] if len(parts) > 2 else "tv"
        url = (message.text or "").strip()
        
        # Handle YouTube URLs
        if "youtube.com" in url or "youtu.be" in url:
            await message.reply_text("🔄 YouTube URL aniqlanmoqda...")
            resolved_url = await resolve_youtube_url(url)
            if resolved_url:
                url = resolved_url
                await message.reply_text("✅ URL aniqlandi!")
            else:
                await message.reply_text("❌ URL aniqlab bo'lmadi. Boshqa URL yuboring.")
                return
        
        if not url.startswith("http"):
            await message.reply_text("❌ Noto'g'ri URL. http:// yoki https:// bilan boshlanadigan URL yuboring.")
            return
        
        # Determine stream type
        stream_type = "hls" if ".m3u8" in url else "embed"
        
        await add_stream_preset(title, category, url, stream_type)
        user_states.pop(uid, None)
        
        await message.reply_text(
            f"✅ Kanal qo'shildi!\n\n"
            f"Nom: {title}\n"
            f"Kategoriya: {category}\n"
            f"URL: {url}",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")
            ]])
        )
        await message.stop_propagation()
        return

    if state == "vtv_m3u_url":
        url = text
        if not url.startswith(("http://", "https://")) or ".m3u" not in url:
            await message.reply_text("❌ Noto'g'ri URL. `.m3u` pleylist URL yuboring.")
            return
        await message.reply_text("⏳ Pleylist yuklanmoqda...")
        added, skipped, err = await import_m3u_playlist(url, default_category="Jahon")
        user_states.pop(uid, None)
        if err:
            await message.reply_text(f"❌ Import xatosi: {err}")
        else:
            await message.reply_text(
                f"✅ M3U import tugadi!\n\n"
                f"➕ Qo'shildi: {added} ta kanal\n"
                f"⏭ O'tkazib yuborildi (dublikat): {skipped} ta",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Kanallar", callback_data="vtv_channels")]]),
            )
        await message.stop_propagation()
        return

    if state == "vtv_live_add":
        url = text
        if not ("youtube.com" in url or "youtu.be" in url):
            await message.reply_text("❌ YouTube video havolasi yuboring (youtube.com yoki youtu.be).")
            return
        await message.reply_text("⏳ YouTube ma'lumotlari aniqlanmoqda (yt-dlp)...")
        meta = await get_youtube_metadata(url)
        if not meta:
            await message.reply_text("❌ YouTube ma'lumotini olishda xatolik. Boshqa havola yuboring.")
            return
        from database import add_ventotv_playlist_item
        new_id = await add_ventotv_playlist_item(meta["title"], url, meta["duration_sec"])
        user_states.pop(uid, None)
        if new_id:
            dur = meta["duration_sec"]
            dur_str = f"{dur // 60}:{dur % 60:02d}" if dur else "?"
            await message.reply_text(
                f"✅ Vento TV pleylistiga qo'shildi! (#{new_id})\n\n"
                f"🎬 {meta['title']}\n⏱ {dur_str}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Vento TV", callback_data="vtv_live")]]),
            )
        else:
            await message.reply_text("❌ Saqlashda xatolik.")
        await message.stop_propagation()
        return

    if state.startswith("vtv_epg_input|"):
        cid = int(state.split("|", 1)[1])
        user_states.pop(uid, None)
        await message.reply_text("⏳ EPG saqlanmoqda...")
        saved = await save_manual_epg(cid, text)
        if saved:
            await message.reply_text(
                f"✅ #{cid} uchun {saved} ta dastur saqlandi (bugungi kun, Toshkent vaqti).",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Kanallar", callback_data="vtv_channels")]]),
            )
        else:
            await message.reply_text(
                "❌ Hech qanday to'g'ri qator topilmadi.\nFormat: `HH:MM - Dastur nomi` (har qatorda).",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Kanallar", callback_data="vtv_channels")]]),
            )
        await message.stop_propagation()
        return

    raise ContinuePropagation


# ===================== M3U Import & Vento TV 24/7 Playlist =====================

IPTV_ORG_UZ_M3U = "https://iptv-org.github.io/iptv/countries/uz.m3u"

# Legacy/old channels never imported from M3U playlists
M3U_LEGACY_KEYWORDS = ("navo", "yoshlar", "mahalla", "madaniyat", "tarixi")


def parse_m3u(text: str) -> list:
    """Parse M3U playlist -> [{name, url, group}]."""
    items = []
    pending_name = None
    pending_group = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            pending_name = None
            pending_group = None
            if "," in line:
                pending_name = line.rsplit(",", 1)[1].strip()
            m = re.search(r'group-title="([^"]*)"', line)
            if m:
                pending_group = m.group(1).strip()
            continue
        if line.startswith("#"):
            continue
        if line.startswith(("http://", "https://")):
            name = pending_name or pending_group or "Kanal"
            name = re.sub(r"\s*\(\d{3,4}p\)\s*$", "", name).strip() or name
            items.append({"name": name[:80], "url": line, "group": pending_group or ""})
            pending_name = None
            pending_group = None
    return items


async def import_m3u_playlist(url: str, default_category: str = "Jahon", max_items: int = 300) -> tuple:
    """Fetch + parse M3U, dedupe by stream_url, insert new channels.
    Returns (added, skipped, error)."""
    from database import get_ventotv_channels, add_ventotv_channel
    if _httpx is None:
        return 0, 0, "httpx o'rnatilmagan"
    try:
        async with _httpx.AsyncClient(timeout=30.0, follow_redirects=True,
                                      headers={"User-Agent": "VentoTV/1.0"}) as client:
            r = await client.get(url)
        if r.status_code != 200:
            return 0, 0, f"HTTP {r.status_code}"
        items = parse_m3u(r.text)
    except Exception as e:
        return 0, 0, str(e)[:150]

    existing = {ch["stream_url"] for ch in await get_ventotv_channels(active_only=False)}
    added = 0
    skipped = 0
    for it in items[:max_items]:
        name_lower = it["name"].lower()
        if any(kw in name_lower for kw in M3U_LEGACY_KEYWORDS):
            skipped += 1
            continue
        if it["url"] in existing:
            skipped += 1
            continue
        category = it["group"] if it["group"] else default_category
        if category.lower() in ("general", "entertainment", "news", "kids", "movies", "music", "religious"):
            category = default_category
        new_id = await add_ventotv_channel(
            name=it["name"], category=category, stream_url=it["url"],
            logo_emoji="📺", sort_order=100 + added,
        )
        if new_id:
            added += 1
            existing.add(it["url"])
        else:
            skipped += 1
    return added, skipped, None


async def get_youtube_metadata(url: str) -> Optional[dict]:
    """Extract title + duration via yt-dlp --dump-json --no-download (zero disk)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "yt-dlp", "--dump-json", "--no-download", "--no-playlist", url,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=60)
        if proc.returncode != 0:
            logger.warning(f"yt-dlp metadata failed: {stderr.decode()[:200]}")
            return None
        import json as _json
        data = _json.loads(stdout.decode().strip().split("\n")[0])
        return {
            "title": (data.get("title") or "YouTube video")[:120],
            "duration_sec": int(data.get("duration") or 0),
        }
    except Exception as e:
        logger.error(f"get_youtube_metadata failed: {e}")
        return None


@Client.on_callback_query(filters.regex("^vtv_m3u_menu$"))
async def vtv_m3u_menu_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    await cq.message.edit_text(
        "📥 **M3U pleylist import**\n\n"
        "1-click preset yoki o'z `.m3u` URL'ingizni yuboring.\n"
        "Dublikat kanallar `stream_url` bo'yicha o'tkazib yuboriladi.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🇺🇿 O'zbekiston (iptv-org)", callback_data="vtv_m3u_uz")],
            [InlineKeyboardButton("🔗 Custom .m3u URL", callback_data="vtv_m3u_custom")],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="vtv_channels")],
        ]),
        parse_mode="Markdown",
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^vtv_m3u_uz$"))
async def vtv_m3u_uz_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    await cq.answer("⏳ iptv-org O'zbekiston pleylisti import qilinmoqda...", show_alert=False)
    added, skipped, err = await import_m3u_playlist(IPTV_ORG_UZ_M3U, default_category="O'zbekiston")
    if err:
        await cq.message.edit_text(
            f"❌ Import xatosi: {err}",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 M3U", callback_data="vtv_m3u_menu")]]),
        )
    else:
        await cq.message.edit_text(
            f"✅ **M3U import tugadi!**\n\n"
            f"➕ Qo'shildi: {added} ta kanal\n"
            f"⏭ Dublikat: {skipped} ta",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📺 Kanallar", callback_data="vtv_channels")],
                [InlineKeyboardButton("🔙 M3U", callback_data="vtv_m3u_menu")],
            ]),
            parse_mode="Markdown",
        )


@Client.on_callback_query(filters.regex("^vtv_m3u_custom$"))
async def vtv_m3u_custom_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from config import user_states
    user_states[cq.from_user.id] = "vtv_m3u_url"
    await cq.message.edit_text(
        "🔗 **Custom M3U URL**\n\n"
        ".m3u pleylist havolasini yuboring:\n"
        "Masalan: `https://example.com/tv.m3u`",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vtv_m3u_menu")]]),
        parse_mode="Markdown",
    )
    await cq.answer()


# ---------- Vento TV 24/7 playlist admin ----------

@Client.on_callback_query(filters.regex("^vtv_live$"))
async def vtv_live_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import get_ventotv_playlist
    items = await get_ventotv_playlist(active_only=False)
    lines = ["🎬 **Vento TV (24/7 Efir)**\n"]
    buttons = []
    if not items:
        lines.append("Pleylist bo'sh. YouTube video havolasini qo'shing.")
    for it in items:
        status = "🟢" if it["is_active"] else "🔴"
        dur = it["duration_sec"]
        dur_str = f"{dur // 60}:{dur % 60:02d}" if dur else "?"
        lines.append(f"{status} #{it['id']} {it['title']} — {dur_str}")
        toggle_label = "⏸ O'chirish" if it["is_active"] else "▶️ Yoqish"
        buttons.append([
            InlineKeyboardButton(toggle_label, callback_data=f"vtv_live_toggle_{it['id']}"),
            InlineKeyboardButton("⬆️", callback_data=f"vtv_live_up_{it['id']}"),
            InlineKeyboardButton("⬇️", callback_data=f"vtv_live_down_{it['id']}"),
            InlineKeyboardButton("🗑", callback_data=f"vtv_live_del_{it['id']}"),
        ])
    buttons.append([InlineKeyboardButton("➕ YouTube link qo'shish", callback_data="vtv_live_add")])
    buttons.append([InlineKeyboardButton("🔙 Kanallar", callback_data="vtv_channels")])
    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vtv_live_toggle_(\d+)$"))
async def vtv_live_toggle_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import get_ventotv_playlist, set_ventotv_playlist_active
    iid = int(cq.matches[0].group(1))
    items = await get_ventotv_playlist(active_only=False)
    item = next((x for x in items if x["id"] == iid), None)
    if not item:
        await cq.answer("❌ Topilmadi", show_alert=True)
        return
    await set_ventotv_playlist_active(iid, not item["is_active"])
    await cq.answer("✅ Holat o'zgartirildi", show_alert=True)
    await vtv_live_callback(client, cq)


@Client.on_callback_query(filters.regex(r"^vtv_live_del_(\d+)$"))
async def vtv_live_del_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import delete_ventotv_playlist_item
    iid = int(cq.matches[0].group(1))
    await delete_ventotv_playlist_item(iid)
    await cq.answer("🗑 O'chirildi", show_alert=True)
    await vtv_live_callback(client, cq)


@Client.on_callback_query(filters.regex(r"^vtv_live_(up|down)_(\d+)$"))
async def vtv_live_move_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import move_ventotv_playlist_item
    direction = -1 if cq.matches[0].group(1) == "up" else 1
    iid = int(cq.matches[0].group(2))
    await move_ventotv_playlist_item(iid, direction)
    await cq.answer()
    await vtv_live_callback(client, cq)


@Client.on_callback_query(filters.regex("^vtv_live_add$"))
async def vtv_live_add_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from config import user_states
    user_states[cq.from_user.id] = "vtv_live_add"
    await cq.message.edit_text(
        "➕ **Vento TV — YouTube video qo'shish**\n\n"
        "YouTube video/film havolasini yuboring.\n"
        "Sarlavha va davomiylik `yt-dlp` orqali avtomatik aniqlanadi (diskga yuklanmaydi).",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vtv_live")]]),
        parse_mode="Markdown",
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^tv_cat_(football|movies|cartoons|tv)$"))
async def tv_category_callback(client: Client, cq: CallbackQuery):
    """Handle category selection."""
    from config import user_states
    category = cq.matches[0].group(1)
    uid = cq.from_user.id
    state = user_states.get(uid)
    
    if isinstance(state, str) and state.startswith("tv_admin_add_preset_category|"):
        parts = state.split("|", 1)
        title = parts[1] if len(parts) > 1 else ""
        user_states[uid] = f"tv_admin_add_preset_url|{title}|{category}"
        
        await cq.message.edit_text(
            "Stream URL manbasini yuboring:\n\n"
            "Masalan: `https://example.com/stream.m3u8`\n\n"
            "Yoki video faylni yuboring (forward/upload):",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_tv")
            ]])
        )
    await cq.answer()


@Client.on_message(filters.private & filters.video, group=-10)
async def tv_admin_video_upload_handler(client: Client, message: Message):
    """Handle video file upload for TV presets."""
    from config import user_states
    from pyrogram import ContinuePropagation
    
    uid = message.from_user.id
    state = user_states.get(uid)
    
    if isinstance(state, str) and state.startswith("tv_admin_add_preset_url|"):
        parts = state.split("|", 2)
        title = parts[1] if len(parts) > 1 else ""
        category = parts[2] if len(parts) > 2 else "tv"
        
        video = message.video
        file_id = video.file_id
        duration = video.duration or 0
        
        # Add preset with tg_video type
        preset_id = await add_stream_preset(
            title, category, "", "tg_video", file_id, duration
        )
        
        user_states.pop(uid, None)
        
        await message.reply_text(
            f"✅ Video qo'shildi!\n\n"
            f"Nom: {title}\n"
            f"Kategoriya: {category}\n"
            f"Davomiylik: {duration} sekund",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("🔙 Orqaga", callback_data="admin_tv")
            ]])
        )
        await message.stop_propagation()
        return
    
    raise ContinuePropagation


@Client.on_message(filters.private & filters.text & filters.regex("^📺 VentoTV$"), group=-1)
async def ventotv_menu_handler(client: Client, message: Message):
    """Handle VentoTV menu button."""
    uid = message.from_user.id
    
    try:
        status = await get_stream_status()
    except Exception:
        status = "stopped"
    
    text = "📺 **VentoTV - Jonli Streaming**\n\n"
    
    if status == "running":
        text += "🟢 **Jonli efir:** Faol\n\n"
    else:
        text += "🔴 **Jonli efir:** O'chiq\n\n"
    
    text += (
        "Kategoriyalar:\n"
        "⚽️ Futbol\n"
        "🎬 Kinolar\n"
        "🧸 Multfilmlar\n"
        "📺 TV Kanallar\n\n"
        "Jonli efirni kuzatish uchun yangiliklar kanaliga obuna bo'ling."
    )
    
    keyboard_buttons = []
    _base = await _mini_app_base()
    if _base:
        keyboard_buttons.append([InlineKeyboardButton("📱 Mini App'da ochish (📺 VentoTV)", web_app=WebAppInfo(url=f"{_base}/tv"))])
    keyboard_buttons.append([InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")])
    
    await message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard_buttons), parse_mode="Markdown")
    await message.stop_propagation()


# ===================== VentoTV Mini App Channels (HLS) =====================

async def _mini_app_base() -> str:
    """Return valid HTTPS MINI_APP_URL base (no trailing slash) or ''."""
    try:
        import config as _config
        url = (getattr(_config, "MINI_APP_URL", "") or "").strip()
        if url.startswith("https://"):
            return url.rstrip("/")
    except Exception:
        pass
    return ""


def _is_admin_uid(uid: int) -> bool:
    """Admin/owner guard for VentoTV channel management."""
    try:
        import config as _config
        if _config.is_admin(uid):
            return True
        _owner = getattr(_config, "is_owner", None)
        if callable(_owner) and _owner(uid):
            return True
    except Exception:
        pass
    return False


async def test_channel_url(url: str) -> tuple:
    """Ping an .m3u8 URL. Returns (ok: bool, detail: str)."""
    if not url.startswith(("http://", "https://")):
        return False, "URL http:// yoki https:// bilan boshlanishi kerak"
    if _httpx is None:
        return True, "httpx o'rnatilmagan — tekshiruv o'tkazib yuborildi"
    try:
        async with _httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
            r = await client.get(url, headers={"User-Agent": "VentoTV/1.0"})
        if r.status_code == 200:
            return True, "200 OK"
        return False, f"HTTP {r.status_code}"
    except Exception as e:
        return False, str(e)[:120]


@Client.on_callback_query(filters.regex("^vtv_channels$"))
async def vtv_channels_callback(client: Client, cq: CallbackQuery):
    """List all Mini App TV channels with toggle/test/delete controls."""
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import get_ventotv_channels

    channels = await get_ventotv_channels(active_only=False)
    lines = ["📺 **VentoTV — Mini App Kanallari (HLS)**\n"]
    buttons = []

    if not channels:
        lines.append("Hali kanallar yo'q. ➕ Yangi kanal qo'shing.")
    for ch in channels:
        status = "🟢" if ch["is_active"] else "🔴"
        lines.append(f"{status} #{ch['id']} {ch['logo_emoji']} {ch['name']} — {ch['category']}")
        toggle_label = "⏸ O'chirish" if ch["is_active"] else "▶️ Yoqish"
        buttons.append([
            InlineKeyboardButton(toggle_label, callback_data=f"vtv_toggle_{ch['id']}"),
            InlineKeyboardButton("🧪 Test", callback_data=f"vtv_test_{ch['id']}"),
            InlineKeyboardButton("� EPG", callback_data=f"vtv_epg_{ch['id']}"),
            InlineKeyboardButton("� O'chirish", callback_data=f"vtv_del_{ch['id']}"),
        ])

    buttons.append([InlineKeyboardButton("➕ Yangi kanal", callback_data="vtv_add")])
    buttons.append([InlineKeyboardButton("� M3U pleylist import", callback_data="vtv_m3u_menu")])
    buttons.append([InlineKeyboardButton("🎬 Vento TV (24/7 Efir)", callback_data="vtv_live")])
    buttons.append([InlineKeyboardButton("�🔙 Orqaga", callback_data="admin_tv")])

    await cq.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(buttons), parse_mode="Markdown")
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vtv_toggle_(\d+)$"))
async def vtv_toggle_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import get_ventotv_channel, set_ventotv_channel_active
    cid = int(cq.matches[0].group(1))
    ch = await get_ventotv_channel(cid)
    if not ch:
        await cq.answer("❌ Kanal topilmadi", show_alert=True)
        return
    await set_ventotv_channel_active(cid, not ch["is_active"])
    await cq.answer(f"{'🟢 Yoqildi' if not ch['is_active'] else '🔴 O‘chirildi'}: {ch['name']}", show_alert=True)
    await vtv_channels_callback(client, cq)


@Client.on_callback_query(filters.regex(r"^vtv_del_(\d+)$"))
async def vtv_del_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import delete_ventotv_channel
    cid = int(cq.matches[0].group(1))
    await delete_ventotv_channel(cid)
    await cq.answer("🗑 Kanal o'chirildi", show_alert=True)
    await vtv_channels_callback(client, cq)


@Client.on_callback_query(filters.regex(r"^vtv_test_(\d+)$"))
async def vtv_test_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from database import get_ventotv_channel
    cid = int(cq.matches[0].group(1))
    ch = await get_ventotv_channel(cid)
    if not ch:
        await cq.answer("❌ Kanal topilmadi", show_alert=True)
        return
    await cq.answer("⏳ Tekshirilmoqda...", show_alert=False)
    ok, detail = await test_channel_url(ch["stream_url"])
    await cq.answer(f"{'✅' if ok else '❌'} {ch['name']}: {detail}", show_alert=True)


@Client.on_callback_query(filters.regex("^vtv_add$"))
async def vtv_add_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from config import user_states
    user_states[cq.from_user.id] = "vtv_add_name"
    await cq.message.edit_text(
        "➕ **Yangi VentoTV kanali**\n\n"
        "1/3 — Kanal nomini yuboring (masalan: `Sport TV HD`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vtv_channels")]]),
        parse_mode="Markdown",
    )
    await cq.answer()


@Client.on_message(filters.private & filters.text, group=-9)
async def vtv_add_input_handler(client: Client, message: Message):
    """3-step add flow: name -> category -> .m3u8 URL (with ping test)."""
    from config import user_states
    from pyrogram import ContinuePropagation
    from database import add_ventotv_channel

    uid = message.from_user.id
    if not _is_admin_uid(uid):
        raise ContinuePropagation
    state = user_states.get(uid)
    if not (isinstance(state, str) and (state.startswith("vtv_add_") or state.startswith("vtv_epg_input|") or state in ("vtv_m3u_url", "vtv_live_add"))):
        raise ContinuePropagation

    text = (message.text or "").strip()

    if state == "vtv_add_name":
        if not text:
            await message.reply_text("❌ Nom bo'sh bo'lishi mumkin emas.")
            return
        user_states[uid] = f"vtv_add_cat|{text}"
        await message.reply_text(
            f"2/3 — Kategoriya tanlang (`{text}`):\n\n"
            "Masalan: `O'zbekiston`, `Sport`, `Yangiliklar`, `Kino`, `Musiqa`, `Jahon`",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vtv_channels")]]),
        )
        await message.stop_propagation()
        return

    if state.startswith("vtv_add_cat|"):
        name = state.split("|", 1)[1]
        category = text or "Jahon"
        user_states[uid] = f"vtv_add_url|{name}|{category}"
        await message.reply_text(
            f"3/3 — Ochik `.m3u8` URL yuboring (`{name}` / {category}):\n\n"
            "Masalan: `https://example.com/live/stream.m3u8`",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="vtv_channels")]]),
        )
        await message.stop_propagation()
        return

    if state.startswith("vtv_add_url|"):
        parts = state.split("|", 2)
        name = parts[1] if len(parts) > 1 else "Kanal"
        category = parts[2] if len(parts) > 2 else "Jahon"
        url = text

        if not url.startswith(("http://", "https://")):
            await message.reply_text("❌ Noto'g'ri URL. http:// yoki https:// bilan boshlanadigan `.m3u8` URL yuboring.")
            return

        await message.reply_text("⏳ URL tekshirilmoqda...")
        ok, detail = await test_channel_url(url)
        if not ok:
            await message.reply_text(
                f"❌ URL ishlamayapti: {detail}\n\n"
                "To'g'ri `.m3u8` URL yuboring yoki ❌ Bekor qilish tugmasini bosing."
            )
            return

        new_id = await add_ventotv_channel(name=name, category=category, stream_url=url, logo_emoji="📺")
        user_states.pop(uid, None)
        if new_id:
            await message.reply_text(
                f"✅ Kanal qo'shildi! (#{new_id})\n\n"
                f"Nom: {name}\nKategoriya: {category}\nURL: `{url}`\nTest: {detail}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Kanallar", callback_data="vtv_channels")]]),
                parse_mode="Markdown",
            )
        else:
            await message.reply_text("❌ Kanal saqlashda xatolik.")
        await message.stop_propagation()
        return

    raise ContinuePropagation


# ===================== EPG manual paste + reminder worker =====================

EPG_LINE_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*[-–—:]\s*(.+?)\s*$")


async def save_manual_epg(channel_id: int, text: str) -> int:
    """Parse 'HH:MM - Title' lines and store today's EPG (Tashkent). Returns count saved."""
    from database import clear_ventotv_epg_for_channel, upsert_ventotv_epg
    from datetime import datetime, timedelta, timezone
    tashkent = timezone(timedelta(hours=5))
    today = datetime.now(tashkent).strftime("%Y-%m-%d")

    entries = []
    for line in text.splitlines():
        m = EPG_LINE_RE.match(line)
        if not m:
            continue
        hh, mm, title = int(m.group(1)), int(m.group(2)), m.group(3).strip()
        if hh > 23 or mm > 59 or not title:
            continue
        entries.append((f"{hh:02d}:{mm:02d}", title))
    if not entries:
        return 0
    entries.sort(key=lambda e: e[0])
    await clear_ventotv_epg_for_channel(channel_id, today)
    saved = 0
    for i, (start, title) in enumerate(entries):
        # end_time = next program start, or +30min for the last one
        if i + 1 < len(entries):
            end = entries[i + 1][0]
        else:
            end = (datetime.strptime(start, "%H:%M") + timedelta(minutes=30)).strftime("%H:%M")
        ok = await upsert_ventotv_epg(channel_id, today, start, end, title, "", "manual")
        if ok:
            saved += 1
    return saved


@Client.on_callback_query(filters.regex(r"^vtv_epg_(\d+)$"))
async def vtv_epg_callback(client: Client, cq: CallbackQuery):
    if not _is_admin_uid(cq.from_user.id):
        await cq.answer("⛔️ Admin ruxsati kerak", show_alert=True)
        return
    from config import user_states
    from database import get_ventotv_channels, get_ventotv_epg_for_date
    cid = int(cq.matches[0].group(1))
    channels = await get_ventotv_channels(active_only=False)
    ch = next((c for c in channels if c["id"] == cid), None)
    if not ch:
        await cq.answer("❌ Kanal topilmadi", show_alert=True)
        return
    from datetime import datetime, timedelta, timezone
    today = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d")
    rows = await get_ventotv_epg_for_date(cid, today)
    lines = [f"📋 **EPG — {ch['name']}** ({today}, Toshkent)\n"]
    if rows:
        for r in rows:
            lines.append(f"`{r['start_time']}` — {r['title']}")
    else:
        lines.append("Bugungi dastur hali kiritilmagan.")
    lines.append("\nYangi kunlik dastur kiritish uchun pastga qatorlarni yuboring:")
    lines.append("`HH:MM - Dastur nomi`")
    user_states[cq.from_user.id] = f"vtv_epg_input|{cid}"
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="vtv_channels")],
        ]),
        parse_mode="Markdown",
    )
    await cq.answer()


async def ventotv_reminder_worker(app):
    """Background task: send Telegram reminders ~2 min before show start. Runs every 30s."""
    from database import get_pending_ventotv_reminders, mark_ventotv_reminder_notified
    from config import MINI_APP_URL
    from pyrogram.types import InlineKeyboardMarkup as _IKM, InlineKeyboardButton as _IKB, WebAppInfo as _WAI
    logger.info("VentoTV reminder worker started (30s interval).")
    while True:
        try:
            await asyncio.sleep(30)
            now = int(datetime.now().timestamp())
            pending = await get_pending_ventotv_reminders(now)
            for rem in pending:
                try:
                    await app.send_message(
                        rem["user_id"],
                        f"🔔 <b>Efir eslatmasi!</b>\n"
                        f"📺 Kanal: <b>{rem['channel_name']}</b>\n"
                        f"🎬 Dastur: <b>{rem['program_title']}</b>\n"
                        f"🕒 Hozir boshlanmoqda!",
                        reply_markup=_IKM([[
                            _IKB("▶️ Tomosha qilish", web_app=_WAI(url=f"{MINI_APP_URL}/tv"))
                        ]]),
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.warning(f"VentoTV reminder send failed for {rem['user_id']}: {e}")
                await mark_ventotv_reminder_notified(rem["id"])
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"ventotv_reminder_worker error: {e}")
            await asyncio.sleep(30)
