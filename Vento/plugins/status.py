import logging
import time

import psutil
from pyrogram import Client, filters
from pyrogram.types import Message

import database as db
from config import is_admin

logger = logging.getLogger(__name__)

START_TIME = time.time()

_MEDALS = ["🥇", "🥈", "🥉", "4.", "5.", "6.", "7."]


@Client.on_message(filters.command("status") & filters.private)
async def status_command(client: Client, message: Message):
    uid = message.from_user.id if message.from_user else 0
    is_adm = is_admin(uid)

    try:
        stats = await db.get_platform_stats()
    except Exception as e:
        logger.error(f"/status stats failed: {e}")
        await message.reply_text("❌ Statistika olishda xatolik.")
        return

    lines = [
        "📊 **Vento Statistika**\n",
        f"👥 Jami foydalanuvchilar: **{stats['total']}**",
        f"🟢 Hozir faol (5 daqiqa): **{stats['active_5m']}**",
        f"💰 Muomaladagi VenCoin: **{db.fmt_vc(stats['total_vencoin'])}** 🪙",
        f"🏦 Bot g'aznasi: **{db.fmt_vc(stats['treasury'])}** 🪙\n",
        "🏆 **Eng boy 7 ta:**",
    ]
    if stats["top"]:
        for i, u in enumerate(stats["top"]):
            medal = _MEDALS[i] if i < len(_MEDALS) else f"{i+1}."
            name = u.get("first_name") or (f"@{u['username']}" if u.get("username") else f"ID {u['user_id']}")
            lines.append(f"{medal} {name} — **{db.fmt_vc(u['vencoin'])}** 🪙")
    else:
        lines.append("Hozircha VenCoin egasi yo'q.")

    if is_adm:
        try:
            mem = psutil.virtual_memory()
            cpu = psutil.cpu_percent(interval=0.3)
            uptime = int(time.time() - START_TIME)
            h, rem = divmod(uptime, 3600)
            m, s = divmod(rem, 60)
            lines += [
                "\n⚙️ **Tizim (admin):**",
                f"🧠 RAM: {mem.percent}% ({mem.used // (1024*1024)} / {mem.total // (1024*1024)} MB)",
                f"⚡ CPU: {cpu}%",
                f"⏱ Uptime: {h}s {m}d {s}h",
            ]
        except Exception:
            pass

    await message.reply_text("\n".join(lines))
