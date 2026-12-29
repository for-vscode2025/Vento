import logging

import database as db

logger = logging.getLogger(__name__)

CATEGORIES = {
    "birthday": "🎂 Tug'ilgan kunlar",
    "transfer": "🪙 O'tkazmalar va Sovg'alar",
    "security": "🛡 Xavfsizlik va Shikoyatlar",
    "system": "📢 Tizim e'lonlari",
}


async def get_support_group_id():
    try:
        gid = await db.get_system_stat("support_group_id")
        return int(gid) if gid else None
    except Exception:
        return None


async def send_admin_log(client, category: str, text: str):
    """Send a categorized log message to the admin support group. Fails silently."""
    try:
        gid = await get_support_group_id()
        if not gid:
            return
        header = CATEGORIES.get(category, category)
        await client.send_message(gid, f"{header}\n\n{text}"[:4000])
    except Exception as e:
        logger.debug(f"Admin log send failed ({category}): {e}")
