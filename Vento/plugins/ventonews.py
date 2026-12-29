"""VentoNews - Official News Channel + Automated RSS News Publisher.

Lightweight module using aiohttp + xml.etree.ElementTree + SQLite.
"""
import asyncio
import aiosqlite
import logging
import os
import xml.etree.ElementTree as ET
from typing import Optional, List, Dict, Tuple
from datetime import datetime
import aiohttp
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from pyrogram import ContinuePropagation

logger = logging.getLogger(__name__)

# Database path
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ventonews.db")
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

# Pre-configured RSS feeds
PRESET_RSS_FEEDS = {
    "uzbekistan": [
        "https://kun.uz/uz/rss",
        "https://daryo.uz/uz/rss",
        "https://www.gazeta.uz/rss.xml",
    ],
    "world": [
        "https://feeds.bbci.co.uk/news/rss.xml",
        "https://www.reutersagency.com/feed/",
        "https://techcrunch.com/feed/",
    ],
    "mixed": [
        "https://kun.uz/uz/rss",
        "https://daryo.uz/uz/rss",
        "https://feeds.bbci.co.uk/news/rss.xml",
    ]
}


async def _init_db():
    """Initialize SQLite database with WAL mode."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA foreign_keys=ON")
        
        # News settings
        await db.execute("""
            CREATE TABLE IF NOT EXISTS news_settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        
        # Custom RSS feeds
        await db.execute("""
            CREATE TABLE IF NOT EXISTS custom_rss_feeds (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                category TEXT DEFAULT 'mixed',
                added_at INTEGER DEFAULT 0
            )
        """)
        
        # Posted news deduplication
        await db.execute("""
            CREATE TABLE IF NOT EXISTS posted_news (
                guid TEXT PRIMARY KEY,
                link TEXT,
                title TEXT,
                posted_at INTEGER DEFAULT 0
            )
        """)
        
        # User submissions queue
        await db.execute("""
            CREATE TABLE IF NOT EXISTS news_submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                news_id TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                full_name TEXT,
                username TEXT,
                submission_type TEXT NOT NULL,
                content TEXT,
                media_file_id TEXT,
                media_type TEXT,
                status TEXT DEFAULT 'pending',
                submitted_at INTEGER DEFAULT 0,
                reviewed_at INTEGER,
                admin_notes TEXT
            )
        """)
        
        # Seed default settings
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('news_enabled', '1') ON CONFLICT(key) DO NOTHING"
        )
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('rss_category', 'mixed') ON CONFLICT(key) DO NOTHING"
        )
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('news_channel_id', '') ON CONFLICT(key) DO NOTHING"
        )
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('news_channel_link', '') ON CONFLICT(key) DO NOTHING"
        )
        await db.commit()


async def get_news_enabled() -> bool:
    """Get news enabled status."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM news_settings WHERE key = 'news_enabled'"
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                return row[0].strip().lower() in ("1", "true", "yes", "on")
            return True


async def set_news_enabled(enabled: bool) -> None:
    """Set news enabled status."""
    async with aiosqlite.connect(DB_PATH) as db:
        val = "1" if enabled else "0"
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('news_enabled', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (val, val)
        )
        await db.commit()


async def get_news_channel_id() -> Optional[int]:
    """Get news channel ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM news_settings WHERE key = 'news_channel_id'"
        ) as cursor:
            row = await cursor.fetchone()
            if row and row[0]:
                try:
                    return int(row[0])
                except ValueError:
                    return None
            return None


async def set_news_channel_id(channel_id: int) -> None:
    """Set news channel ID."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('news_channel_id', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (str(channel_id), str(channel_id))
        )
        await db.commit()


async def get_news_channel_link() -> str:
    """Get news channel link."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM news_settings WHERE key = 'news_channel_link'"
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_news_channel_link(link: str) -> None:
    """Set news channel link."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('news_channel_link', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (link, link)
        )
        await db.commit()


async def get_rss_category() -> str:
    """Get RSS category."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT value FROM news_settings WHERE key = 'rss_category'"
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else "mixed"


async def set_rss_category(category: str) -> None:
    """Set RSS category."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO news_settings (key, value) VALUES ('rss_category', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = ?",
            (category, category)
        )
        await db.commit()


async def get_custom_rss_feeds() -> List[Dict]:
    """Get custom RSS feeds."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, url, category FROM custom_rss_feeds ORDER BY added_at DESC"
        ) as cursor:
            rows = await cursor.fetchall()
            return [{"id": r[0], "url": r[1], "category": r[2]} for r in rows]


async def add_custom_rss_feed(url: str, category: str = "mixed") -> None:
    """Add custom RSS feed."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO custom_rss_feeds (url, category, added_at) VALUES (?, ?, ?)",
            (url, category, int(__import__("time").time()))
        )
        await db.commit()


async def remove_custom_rss_feed(feed_id: int) -> None:
    """Remove custom RSS feed."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM custom_rss_feeds WHERE id = ?", (feed_id,))
        await db.commit()


async def is_news_posted(guid: str) -> bool:
    """Check if news item was already posted."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT 1 FROM posted_news WHERE guid = ?", (guid,)
        ) as cursor:
            row = await cursor.fetchone()
            return row is not None


async def mark_news_posted(guid: str, link: str, title: str) -> None:
    """Mark news item as posted."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO posted_news (guid, link, title, posted_at) VALUES (?, ?, ?, ?)",
            (guid, link, title, int(__import__("time").time()))
        )
        await db.commit()


async def fetch_rss_feed(url: str) -> List[Dict]:
    """Fetch and parse RSS feed."""
    items = []
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as response:
                if response.status == 200:
                    xml_content = await response.text()
                    root = ET.fromstring(xml_content)
                    
                    # Handle both RSS and Atom formats
                    if root.tag.endswith("rss"):
                        channel = root.find("channel")
                        if channel:
                            for item in channel.findall("item"):
                                title_elem = item.find("title")
                                link_elem = item.find("link")
                                guid_elem = item.find("guid")
                                desc_elem = item.find("description")
                                pub_date_elem = item.find("pubDate")
                                
                                if title_elem is not None and link_elem is not None:
                                    title = title_elem.text or ""
                                    link = link_elem.text or ""
                                    guid = guid_elem.text if guid_elem is not None else link
                                    description = desc_elem.text if desc_elem is not None else ""
                                    
                                    items.append({
                                        "title": title,
                                        "link": link,
                                        "guid": guid,
                                        "description": description,
                                        "pub_date": pub_date_elem.text if pub_date_elem is not None else ""
                                    })
                    elif root.tag.endswith("feed"):
                        # Atom feed
                        ns = {"atom": "http://www.w3.org/2005/Atom"}
                        for entry in root.findall("atom:entry", ns):
                            title_elem = entry.find("atom:title", ns)
                            link_elem = entry.find("atom:link", ns)
                            id_elem = entry.find("atom:id", ns)
                            summary_elem = entry.find("atom:summary", ns)
                            updated_elem = entry.find("atom:updated", ns)
                            
                            if title_elem is not None and link_elem is not None:
                                title = title_elem.text or ""
                                link = link_elem.get("href", "")
                                guid = id_elem.text if id_elem is not None else link
                                description = summary_elem.text if summary_elem is not None else ""
                                
                                items.append({
                                    "title": title,
                                    "link": link,
                                    "guid": guid,
                                    "description": description,
                                    "pub_date": updated_elem.text if updated_elem is not None else ""
                                })
    except Exception as e:
        logger.warning(f"Failed to fetch RSS feed {url}: {e}")
    
    return items


async def get_all_rss_feeds() -> List[str]:
    """Get all RSS feeds (preset + custom)."""
    category = await get_rss_category()
    feeds = PRESET_RSS_FEEDS.get(category, PRESET_RSS_FEEDS["mixed"]).copy()
    
    custom_feeds = await get_custom_rss_feeds()
    for cf in custom_feeds:
        if category == "mixed" or cf["category"] == category:
            feeds.append(cf["url"])
    
    return feeds


async def fetch_latest_news(limit: int = 5) -> List[Dict]:
    """Fetch latest news from all RSS feeds, deduplicated."""
    all_items = []
    feeds = await get_all_rss_feeds()
    
    for feed_url in feeds:
        items = await fetch_rss_feed(feed_url)
        all_items.extend(items)
    
    # Deduplicate by guid
    seen_guids = set()
    unique_items = []
    for item in all_items:
        if item["guid"] not in seen_guids:
            seen_guids.add(item["guid"])
            unique_items.append(item)
    
    # Sort by pub_date if available (simplified - just return first N)
    return unique_items[:limit]


async def create_news_submission(
    user_id: int,
    full_name: str,
    username: str,
    submission_type: str,
    content: str,
    media_file_id: Optional[str] = None,
    media_type: Optional[str] = None
) -> str:
    """Create a news submission and return the news_id."""
    async with aiosqlite.connect(DB_PATH) as db:
        # Get next ID
        async with db.execute("SELECT COALESCE(MAX(id), 0) FROM news_submissions") as cursor:
            max_id = (await cursor.fetchone())[0]
            next_id = max_id + 1
            news_id = f"NEWS_{next_id}"
        
        await db.execute("""
            INSERT INTO news_submissions 
            (news_id, user_id, full_name, username, submission_type, content, media_file_id, media_type, submitted_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (news_id, user_id, full_name, username, submission_type, content, media_file_id, media_type, int(__import__("time").time())))
        await db.commit()
    
    return news_id


async def get_submission(news_id: str) -> Optional[Dict]:
    """Get submission by news_id."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT * FROM news_submissions WHERE news_id = ?", (news_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if row:
                return {
                    "id": row[0],
                    "news_id": row[1],
                    "user_id": row[2],
                    "full_name": row[3],
                    "username": row[4],
                    "submission_type": row[5],
                    "content": row[6],
                    "media_file_id": row[7],
                    "media_type": row[8],
                    "status": row[9],
                    "submitted_at": row[10],
                    "reviewed_at": row[11],
                    "admin_notes": row[12],
                }
            return None


async def update_submission_status(news_id: str, status: str, admin_notes: Optional[str] = None) -> None:
    """Update submission status."""
    async with aiosqlite.connect(DB_PATH) as db:
        if admin_notes:
            await db.execute("""
                UPDATE news_submissions 
                SET status = ?, reviewed_at = ?, admin_notes = ?
                WHERE news_id = ?
            """, (status, int(__import__("time").time()), admin_notes, news_id))
        else:
            await db.execute("""
                UPDATE news_submissions 
                SET status = ?, reviewed_at = ?
                WHERE news_id = ?
            """, (status, int(__import__("time").time()), news_id))
        await db.commit()


# Initialize database on module load
async def init_ventonews():
    await _init_db()
    logger.info("VentoNews module initialized")


# ===================== Message Handlers =====================

@Client.on_message(filters.command("news") & filters.private)
async def news_menu_handler(client: Client, message: Message):
    """Handle news menu command."""
    uid = message.from_user.id
    
    if not await get_news_enabled():
        await message.reply_text("❌ Yangiliklar xizmati vaqtinchalik o'chirilgan.")
        return
    
    channel_link = await get_news_channel_link()
    
    # Fetch latest headlines
    latest_news = await fetch_latest_news(limit=3)
    
    headlines = ""
    if latest_news:
        headlines = "**So'nggi yangiliklar:**\n\n"
        for i, item in enumerate(latest_news, 1):
            headlines += f"{i}. {item['title']}\n"
    
    buttons = []
    if channel_link:
        buttons.append([InlineKeyboardButton("📢 Yangiliklar kanaliga o'tish", url=channel_link)])
    
    buttons.append([InlineKeyboardButton("📰 Yangilik e'lon qilish", callback_data="news_submit_tip")])
    buttons.append([InlineKeyboardButton("🎉 Tabrik / E'lon buyurtma berish", callback_data="news_submit_celebration")])
    buttons.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_main")])
    
    kb = InlineKeyboardMarkup(buttons)
    
    await message.reply_text(
        f"📰 **Dunyo Yangiliklari**\n\n{headlines}",
        reply_markup=kb,
        parse_mode="Markdown"
    )


@Client.on_callback_query(filters.regex("^news_submit_tip$"))
async def news_submit_tip_callback(client: Client, cq: CallbackQuery):
    """Handle news tip submission start."""
    uid = cq.from_user.id
    
    # Set user state for submission
    from plugins.menu import user_states
    user_states[uid] = "news_tip_content"
    
    await cq.message.edit_text(
        "📰 **Yangilik e'lon qilish**\n\n"
        "Yangilik matnini yuboring (ixtiyoriy ravishda rasm/video bilan birga).\n\n"
        "Bekor qilish uchun: /cancel",
        parse_mode="Markdown"
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^news_submit_celebration$"))
async def news_submit_celebration_callback(client: Client, cq: CallbackQuery):
    """Handle celebration submission start."""
    uid = cq.from_user.id
    
    # Set user state for submission
    from plugins.menu import user_states
    user_states[uid] = "news_celebration_content"
    
    await cq.message.edit_text(
        "🎉 **Tabrik / E'lon buyurtma berish**\n\n"
        "Tabrik yoki e'lon matnini yuboring (ixtiyoriy ravishda rasm/video bilan birga).\n\n"
        "Bekor qilish uchun: /cancel",
        parse_mode="Markdown"
    )
    await cq.answer()


async def _news_section_menu():
    """Build text + keyboard for the VentoNews section menu."""
    channel_id = await get_news_channel_id()
    channel_link = await get_news_channel_link()

    text = "📰 **Dunyo Yangiliklari**\n\n"
    if channel_id and channel_link:
        text += f"📢 **Yangiliklar kanali:** {channel_link}\n\n"
    else:
        text += "📢 **Yangiliklar kanali:** ❌ Sozlanmagan\n\n"

    text += (
        "Quyidagi bo'limlardan birini tanlang:\n\n"
        "📰 - Oxirgi yangiliklar\n"
        "📝 - Xalq yangiliklari e'lon qilish\n"
        "🎉 - Tabrik buyurtmasi"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📰 Oxirgi yangiliklar", callback_data="news_latest")],
        [InlineKeyboardButton("📝 Xalq yangiliklari e'lon qilish", callback_data="news_submit")],
        [InlineKeyboardButton("🎉 Tabrik buyurtmasi", callback_data="news_greeting")],
        [InlineKeyboardButton("🔙 Bosh menyu", callback_data="menu_main")],
    ])
    return text, keyboard


@Client.on_callback_query(filters.regex("^news_home$"))
async def news_home_callback(client: Client, cq: CallbackQuery):
    """Return to VentoNews section menu."""
    if not await get_news_enabled():
        await cq.answer("⛔ Dunyo yangiliklari bo'limi vaqtinchalik o'chirilgan.", show_alert=True)
        return
    text, keyboard = await _news_section_menu()
    await cq.message.edit_text(text, reply_markup=keyboard, parse_mode="Markdown")
    await cq.answer()


@Client.on_callback_query(filters.regex("^news_latest$"))
async def news_latest_callback(client: Client, cq: CallbackQuery):
    """Show latest RSS news."""
    if not await get_news_enabled():
        await cq.answer("⛔ Dunyo yangiliklari bo'limi vaqtinchalik o'chirilgan.", show_alert=True)
        return
    items = await fetch_latest_news(limit=5)
    if not items:
        text = "📰 **Oxirgi yangiliklar**\n\nHozircha yangilik topilmadi."
    else:
        text = "📰 **Oxirgi yangiliklar**\n\n"
        for i, item in enumerate(items, 1):
            title = (item.get("title") or "").strip()
            link = (item.get("link") or "").strip()
            if link:
                text += f"{i}. [{title}]({link})\n"
            else:
                text += f"{i}. {title}\n"
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="news_home")]])
    await cq.message.edit_text(text, reply_markup=kb, parse_mode="Markdown", disable_web_page_preview=True)
    await cq.answer()


@Client.on_callback_query(filters.regex("^news_submit$"))
async def news_submit_callback(client: Client, cq: CallbackQuery):
    """Choose news submission type."""
    if not await get_news_enabled():
        await cq.answer("⛔ Dunyo yangiliklari bo'limi vaqtinchalik o'chirilgan.", show_alert=True)
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📰 Yangilik e'lon qilish", callback_data="news_submit_tip")],
        [InlineKeyboardButton("🎉 Tabrik / E'lon buyurtma berish", callback_data="news_submit_celebration")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="news_home")],
    ])
    await cq.message.edit_text(
        "📝 **Xalq yangiliklari**\n\nQaysi turda e'lon bermoqchisiz?",
        reply_markup=kb,
        parse_mode="Markdown"
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^news_greeting$"))
async def news_greeting_callback(client: Client, cq: CallbackQuery):
    """Handle celebration order — delegates to celebration submission flow."""
    if not await get_news_enabled():
        await cq.answer("⛔ Dunyo yangiliklari bo'limi vaqtinchalik o'chirilgan.", show_alert=True)
        return
    await news_submit_celebration_callback(client, cq)


@Client.on_message(filters.text | filters.photo | filters.video & filters.private)
async def news_submission_handler(client: Client, message: Message):
    """Handle news submission content."""
    uid = message.from_user.id
    from plugins.menu import user_states
    
    state = user_states.get(uid)
    
    if state not in ("news_tip_content", "news_celebration_content"):
        raise ContinuePropagation
    
    submission_type = "news" if state == "news_tip_content" else "celebration"
    
    # Get content
    text = message.text or message.caption or ""
    if not text:
        await message.reply_text("❌ Iltimos, matn yuboring.")
        return
    
    # Get media if any
    media_file_id = None
    media_type = None
    if message.photo:
        media_file_id = message.photo.file_id
        media_type = "photo"
    elif message.video:
        media_file_id = message.video.file_id
        media_type = "video"
    
    # Get user info
    user = message.from_user
    full_name = user.first_name + (f" {user.last_name}" if user.last_name else "")
    username = user.username if user.username else ""
    
    # Create submission
    news_id = await create_news_submission(
        uid, full_name, username, submission_type, text, media_file_id, media_type
    )
    
    # Clear state
    user_states.pop(uid, None)
    
    await message.reply_text(
        f"✅ Sizning e'loningiz qabul qilindi! ID: #{news_id}\n\n"
        "Adminlar tomonidan ko'rib chiqiladi. Natija haqida xabardor qilinadi."
    )
    
    # Send to admin moderation queue
    await send_to_admin_moderation(client, news_id, uid, full_name, username, submission_type, text, media_file_id, media_type)


async def send_to_admin_moderation(
    client: Client,
    news_id: str,
    user_id: int,
    full_name: str,
    username: str,
    submission_type: str,
    content: str,
    media_file_id: Optional[str],
    media_type: Optional[str]
):
    """Send submission to admin moderation queue."""
    from config import ADMIN_IDS
    
    type_emoji = "📰" if submission_type == "news" else "🎉"
    type_label = "Yangilik" if submission_type == "news" else "Tabrik / E'lon"
    
    username_display = f"@{username}" if username else "yo'q"
    text = (
        f"{type_emoji} **Yangi e'lon: #{news_id}**\n\n"
        f"👤 **Yuboruvchi:** {full_name}\n"
        f"🔗 **Username:** {username_display}\n"
        f"🆔 **User ID:** `{user_id}`\n"
        f"📋 **Turi:** {type_label}\n"
        f"📅 **Vaqt:** {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
        f"**Matn:**\n{content}"
    )
    
    buttons = [
        [InlineKeyboardButton("✅ Qabul qilish", callback_data=f"news_approve_{news_id}")],
        [InlineKeyboardButton("🔍 Ko'rib chiqish", callback_data=f"news_review_{news_id}")],
        [InlineKeyboardButton("❌ Rad etish", callback_data=f"news_reject_{news_id}")],
    ]
    kb = InlineKeyboardMarkup(buttons)
    
    for admin_id in ADMIN_IDS:
        try:
            if media_file_id and media_type == "photo":
                await client.send_photo(admin_id, media_file_id, caption=text, reply_markup=kb, parse_mode="Markdown")
            elif media_file_id and media_type == "video":
                await client.send_video(admin_id, media_file_id, caption=text, reply_markup=kb, parse_mode="Markdown")
            else:
                await client.send_message(admin_id, text, reply_markup=kb, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Failed to send moderation to admin {admin_id}: {e}")


@Client.on_callback_query(filters.regex("^news_approve_"))
async def news_approve_callback(client: Client, cq: CallbackQuery):
    """Handle news approval."""
    news_id = cq.data.replace("news_approve_", "")
    uid = cq.from_user.id
    
    submission = await get_submission(news_id)
    if not submission:
        await cq.answer("❌ E'lon topilmadi.", show_alert=True)
        return
    
    # Update status
    await update_submission_status(news_id, "approved")
    
    # Notify user
    user_id = submission["user_id"]
    try:
        await client.send_message(
            user_id,
            "✅ Sizning e'loningiz adminlar tomonidan qabul qilindi! Tez orada yangiliklar kanalida joylanadi, kuzatishda davom eting."
        )
    except Exception as e:
        logger.error(f"Failed to notify user {user_id}: {e}")
    
    # Remove buttons from admin message
    await cq.message.edit_reply_markup(reply_markup=None)
    await cq.answer("✅ Qabul qilindi!")


@Client.on_callback_query(filters.regex("^news_review_"))
async def news_review_callback(client: Client, cq: CallbackQuery):
    """Handle news review."""
    news_id = cq.data.replace("news_review_", "")
    
    submission = await get_submission(news_id)
    if not submission:
        await cq.answer("❌ E'lon topilmadi.", show_alert=True)
        return
    
    # Update status
    await update_submission_status(news_id, "reviewing")
    
    # Notify user
    user_id = submission["user_id"]
    try:
        await client.send_message(
            user_id,
            "🔍 Sizning e'loningiz ko'rib chiqilmoqda. Ayrim ma'lumotlarga aniqlik kiritish uchun admin siz bilan aloqaga chiqishi mumkin."
        )
    except Exception as e:
        logger.error(f"Failed to notify user {user_id}: {e}")
    
    await cq.message.edit_reply_markup(reply_markup=None)
    await cq.answer("🔍 Ko'rib chiqilmoqda deb belgilandi!")


@Client.on_callback_query(filters.regex("^news_reject_"))
async def news_reject_callback(client: Client, cq: CallbackQuery):
    """Handle news rejection."""
    news_id = cq.data.replace("news_reject_", "")
    
    submission = await get_submission(news_id)
    if not submission:
        await cq.answer("❌ E'lon topilmadi.", show_alert=True)
        return
    
    # Update status
    await update_submission_status(news_id, "rejected")
    
    # Notify user
    user_id = submission["user_id"]
    try:
        await client.send_message(
            user_id,
            "❌ E'lon so'rovingiz adminlar tomonidan rad etildi."
        )
    except Exception as e:
        logger.error(f"Failed to notify user {user_id}: {e}")
    
    await cq.message.edit_reply_markup(reply_markup=None)
    await cq.answer("❌ Rad etildi!")


# ===================== RSS Auto-Poster Background Task =====================

async def rss_auto_poster_task(client: Client):
    """Background task to fetch and post RSS news to the channel."""
    while True:
        try:
            if not await get_news_enabled():
                await asyncio.sleep(3600)  # Check every hour
                continue
            
            channel_id = await get_news_channel_id()
            if not channel_id:
                await asyncio.sleep(3600)
                continue
            
            # Fetch latest news
            latest_news = await fetch_latest_news(limit=10)
            
            for item in latest_news:
                # Check if already posted
                if await is_news_posted(item["guid"]):
                    continue
                
                # Post to channel
                try:
                    text = (
                        f"📰 **{item['title']}**\n\n"
                        f"{item['description'][:500]}...\n\n"
                        f"🔗 [Batafsil]({item['link']})"
                    )
                    
                    await client.send_message(channel_id, text, parse_mode="Markdown")
                    
                    # Mark as posted
                    await mark_news_posted(item["guid"], item["link"], item["title"])
                    
                    logger.info(f"Posted news to channel: {item['title']}")
                    
                    # Small delay between posts
                    await asyncio.sleep(10)
                    
                except Exception as e:
                    logger.error(f"Failed to post news {item['title']}: {e}")
            
            # Wait 1 hour before next check
            await asyncio.sleep(3600)
            
        except Exception as e:
            logger.error(f"RSS auto-poster error: {e}")
            await asyncio.sleep(3600)


# ===================== Admin News Management =====================

async def admin_news_menu(client: Client, cq: CallbackQuery):
    """Show VentoNews admin management menu."""
    from config import user_states
    
    enabled = await get_news_enabled()
    status_label = "🟢 Yoniq" if enabled else "🔴 O'chiq"
    
    channel_id = await get_news_channel_id()
    channel_link = await get_news_channel_link()
    
    if channel_id:
        channel_info = f"📢 Kanal: `{channel_id}`\n"
        if channel_link:
            channel_info += f"🔗 Havola: {channel_link}\n"
    else:
        channel_info = "📢 Kanal: ⚠️ Sozlanmagan\n"
    
    category = await get_rss_category()
    category_labels = {
        "uzbekistan": "🇺🇿 O'zbekiston",
        "world": "🌍 Dunyo",
        "mixed": "🌐 Aralash"
    }
    category_label = category_labels.get(category, category)
    
    custom_feeds = await get_custom_rss_feeds()
    
    # Get pending submissions count
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM news_submissions WHERE status = 'pending'"
        ) as cursor:
            pending_count = (await cursor.fetchone())[0]
    
    lines = [
        "📰 **Yangiliklar boshqaruvi**\n",
        f"📰 Holati: {status_label}",
        "",
        channel_info,
        "",
        f"🌐 RSS Toifa: {category_label}",
        f"📋 Custom RSS manbalar: {len(custom_feeds)} ta",
        f"📋 Kutilayotgan taklif va tabriklar: {pending_count} ta",
    ]
    
    buttons = [
        [InlineKeyboardButton(f"📰 Holati: {status_label}", callback_data="news_admin_toggle")],
        [InlineKeyboardButton("📢 Kanal ulash / o'zgartirish", callback_data="news_admin_set_channel")],
    ]
    
    if channel_id:
        buttons.append([InlineKeyboardButton("🔌 Kanalni uzish", callback_data="news_admin_disconnect_channel")])
    
    buttons.append([InlineKeyboardButton(f"🌐 RSS Toifa: {category_label}", callback_data="news_admin_category")])
    buttons.append([InlineKeyboardButton("➕ Custom RSS qo'shish", callback_data="news_admin_add_rss")])
    
    if custom_feeds:
        for cf in custom_feeds[:5]:
            buttons.append([InlineKeyboardButton(f"🗑 {cf['url'][:30]}...", callback_data=f"news_admin_del_rss_{cf['id']}")])
    
    buttons.append([InlineKeyboardButton("📋 Kutilayotgan takliflar", callback_data="news_admin_pending")])
    buttons.append([InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")])
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown"
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^news_admin_toggle$"))
async def news_admin_toggle_callback(client: Client, cq: CallbackQuery):
    """Toggle news enabled status."""
    current = await get_news_enabled()
    new_val = not current
    await set_news_enabled(new_val)
    status = "🟢 YONIQ" if new_val else "🔴 O'CHIQ"
    await cq.answer(f"📰 Yangiliklar: {status}", show_alert=True)
    await admin_news_menu(client, cq)


@Client.on_callback_query(filters.regex("^news_admin_set_channel$"))
async def news_admin_set_channel_callback(client: Client, cq: CallbackQuery):
    """Start channel setup process."""
    from config import user_states
    user_states[cq.from_user.id] = "news_admin_set_channel"
    
    await cq.message.edit_text(
        "📢 **Kanal ulash / o'zgartirish**\n\n"
        "Kanal ID (masalan: `-1001234567890`) va havola (masalan: `https://t.me/mychannel`) "
        "ni quyidagi formatda yuboring:\n\n"
        "`channel_id|channel_link`\n\n"
        "Masalan: `-1001234567890|https://t.me/mychannel`\n\n"
        "Faqat havolani yuborish uchun: `|https://t.me/mychannel`",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_news")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^news_admin_disconnect_channel$"))
async def news_admin_disconnect_channel_callback(client: Client, cq: CallbackQuery):
    """Disconnect news channel."""
    await set_news_channel_id(0)
    await set_news_channel_link("")
    await cq.answer("🔌 Kanal uzildi", show_alert=True)
    await admin_news_menu(client, cq)


@Client.on_callback_query(filters.regex("^news_admin_category$"))
async def news_admin_category_callback(client: Client, cq: CallbackQuery):
    """Change RSS category."""
    current = await get_rss_category()
    categories = ["uzbekistan", "world", "mixed"]
    current_idx = categories.index(current) if current in categories else 0
    next_idx = (current_idx + 1) % len(categories)
    next_category = categories[next_idx]
    
    await set_rss_category(next_category)
    
    category_labels = {
        "uzbekistan": "🇺🇿 O'zbekiston",
        "world": "🌍 Dunyo",
        "mixed": "🌐 Aralash"
    }
    await cq.answer(f"🌐 RSS Toifa: {category_labels[next_category]}", show_alert=True)
    await admin_news_menu(client, cq)


@Client.on_callback_query(filters.regex("^news_admin_add_rss$"))
async def news_admin_add_rss_callback(client: Client, cq: CallbackQuery):
    """Start custom RSS addition."""
    from config import user_states
    user_states[cq.from_user.id] = "news_admin_add_rss"
    
    await cq.message.edit_text(
        "➕ **Custom RSS qo'shish**\n\n"
        "RSS URL manbasini yuboring:\n\n"
        "Masalan: `https://example.com/feed.xml`",
        reply_markup=InlineKeyboardMarkup([[
            InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_news")
        ]])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^news_admin_del_rss_(\d+)$"))
async def news_admin_del_rss_callback(client: Client, cq: CallbackQuery):
    """Delete custom RSS feed."""
    feed_id = int(cq.matches[0].group(1))
    await remove_custom_rss_feed(feed_id)
    await cq.answer("🗑 RSS o'chirildi", show_alert=True)
    await admin_news_menu(client, cq)


@Client.on_callback_query(filters.regex("^news_admin_pending$"))
async def news_admin_pending_callback(client: Client, cq: CallbackQuery):
    """Show pending submissions."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT * FROM news_submissions WHERE status = 'pending' ORDER BY submitted_at DESC LIMIT 10"
        ) as cursor:
            rows = await cursor.fetchall()
    
    if not rows:
        await cq.answer("📋 Kutilayotgan takliflar yo'q", show_alert=True)
        return
    
    lines = ["📋 **Kutilayotgan taklif va tabriklar**\n"]
    
    for row in rows:
        news_id = row[1]
        user_id = row[2]
        full_name = row[3]
        submission_type = row[5]
        content = row[6][:100] + "..." if len(row[6]) > 100 else row[6]
        submitted_at = row[10]
        
        type_emoji = "📰" if submission_type == "news" else "🎉"
        type_label = "Yangilik" if submission_type == "news" else "Tabrik / E'lon"
        
        lines.append(f"\n{type_emoji} #{news_id}")
        lines.append(f"👤 {full_name} ({user_id})")
        lines.append(f"📋 {type_label}")
        lines.append(f"📅 {datetime.fromtimestamp(submitted_at).strftime('%Y-%m-%d %H:%M')}")
        lines.append(f"💬 {content}")
    
    buttons = [[InlineKeyboardButton("🔙 Orqaga", callback_data="admin_news")]]
    
    await cq.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(buttons)
    )
    await cq.answer()


@Client.on_message(filters.private & ~filters.bot, group=-10)
async def news_admin_input_handler(client: Client, message: Message):
    """Handle admin input for news settings."""
    from config import user_states
    from pyrogram import ContinuePropagation
    
    uid = message.from_user.id
    state = user_states.get(uid)
    
    if state == "news_admin_set_channel":
        raw = (message.text or "").strip()
        if "|" in raw:
            parts = raw.split("|", 1)
            channel_id_str = parts[0].strip()
            channel_link = parts[1].strip()
            
            try:
                channel_id = int(channel_id_str) if channel_id_str else 0
            except ValueError:
                channel_id = 0
            
            if channel_id:
                await set_news_channel_id(channel_id)
            if channel_link:
                await set_news_channel_link(channel_link)
            
            user_states.pop(uid, None)
            await message.reply_text(
                f"✅ Kanal sozlandi!\n\n"
                f"ID: `{channel_id}`\n"
                f"Havola: {channel_link}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Orqaga", callback_data="admin_news")
                ]]),
                parse_mode="Markdown"
            )
        else:
            await message.reply_text(
                "❌ Noto'g'ri format. `channel_id|channel_link` formatida yuboring.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_news")
                ]])
            )
        await message.stop_propagation()
        return
    
    if state == "news_admin_add_rss":
        url = (message.text or "").strip()
        if url.startswith("http"):
            await add_custom_rss_feed(url)
            user_states.pop(uid, None)
            await message.reply_text(
                f"✅ RSS qo'shildi!\n\n{url}",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔙 Orqaga", callback_data="admin_news")
                ]])
            )
        else:
            await message.reply_text(
                "❌ Noto'g'ri URL. http:// yoki https:// bilan boshlanadigan URL yuboring.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("❌ Bekor qilish", callback_data="admin_news")
                ]])
            )
        await message.stop_propagation()
        return
    
    raise ContinuePropagation


@Client.on_message(filters.private & filters.text & filters.regex("^📰 Dunyo yangiliklari$"), group=-1)
async def news_menu_handler(client: Client, message: Message):
    """Handle VentoNews menu button."""
    uid = message.from_user.id
    
    if not await get_news_enabled():
        await message.reply_text("⛔ Dunyo yangiliklari bo'limi vaqtinchalik o'chirilgan.")
        await message.stop_propagation()
        return
    
    # Get news channel info
    text, keyboard = await _news_section_menu()

    await message.reply_text(text, reply_markup=keyboard, parse_mode="Markdown")
    await message.stop_propagation()
