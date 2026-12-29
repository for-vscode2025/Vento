from pyrogram import Client, filters, ContinuePropagation
from pyrogram.enums import ParseMode
from pyrogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from config import SUPER_ADMIN_ID, user_states, SESSIONS_DIR, BASE_DIR
from session_manager import get_user_client, get_archived_user_client
import asyncio
import re
import os
import shutil
import tarfile
import zipfile
import tempfile
import logging

logger = logging.getLogger(__name__)

def extract_telegram_code(text):
    if not text:
        return None
    patterns = [
        r'(?:code|kod|код|kodi)\b\D*(\d{5,6})',
        r'\b(\d{5,6})\b'
    ]
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1)
    return None

@Client.on_message(filters.private & filters.text & filters.regex("^👑 Owner Panel$"))
async def owner_panel_handler(client: Client, message: Message):
    if message.from_user.id != SUPER_ADMIN_ID:
        raise ContinuePropagation
        
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Sessiyadan kod olish", callback_data="owner_get_code")],
        [InlineKeyboardButton("📊 Server Resurslari", callback_data="owner_sysstats")],
        [InlineKeyboardButton("📝 AI Taklif va Muammolar", callback_data="adm_ai_feedback")],
        [InlineKeyboardButton("🧠 AI Boshqaruvi", callback_data="ai_admin_panel")],
        [
            InlineKeyboardButton("📤 Backup Olish (Download)", callback_data="owner_download_backup"),
            InlineKeyboardButton("📥 Backup Tiklash (Upload)", callback_data="owner_upload_backup"),
        ]
    ])
    
    await message.reply_text(
        "Qaysi funksiyadan foydalanmoqchisiz?",
        reply_markup=keyboard
    )

@Client.on_callback_query(filters.regex("^owner_get_code$"))
async def owner_get_code_cb(client: Client, cq: CallbackQuery):
    if cq.from_user.id != SUPER_ADMIN_ID:
        await cq.answer("Siz Owner emassiz!", show_alert=True)
        return
        
    user_states[cq.from_user.id] = "owner_waiting_for_code_id"
    await cq.message.edit_text(
        "🔑 **Sessiyadan Kod Olish**\n\n"
        "Kod kerak bo'lgan mijozning **Telegram ID** raqamini yuboring.\n\n"
        "(Bot avtomatik ravishda uning sessiyasiga kirib 777000 dan kelgan kodni olib keladi.\n"
        "Aktiv sessiya bo'lmasa, logout qilingan/arxivlangan sessiyadan ham urinib ko'radi)",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="menu_main")]
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^owner_download_backup$"))
async def owner_download_backup_cb(client: Client, cq: CallbackQuery):
    if cq.from_user.id != SUPER_ADMIN_ID:
        await cq.answer("Siz Owner emassiz!", show_alert=True)
        return
        
    await cq.answer("⏳ Sessiyalar arxivlanmoqda...")
    status_msg = await cq.message.reply_text("⏳ **Sessiyalar arxivga o'ralmoqda...**")
    
    try:
        temp_dir = tempfile.mkdtemp()
        archive_path = os.path.join(temp_dir, "sessions_backup.tar.gz")

        def _create_archive():
            with tarfile.open(archive_path, "w:gz") as tar:
                if os.path.exists(SESSIONS_DIR):
                    tar.add(SESSIONS_DIR, arcname="sessions")
                bot_sess = os.path.join(BASE_DIR, "empire_bot_session.session")
                if os.path.exists(bot_sess):
                    tar.add(bot_sess, arcname="empire_bot_session.session")

        await asyncio.to_thread(_create_archive)

        await status_msg.edit_text("📤 **Telegramga yuborilmoqda...**")
        await client.send_document(
            chat_id=cq.from_user.id,
            document=archive_path,
            caption="📦 **Sessiyalar Backupi**\n\nYangi serverga o'tganingizda ushbu faylni botga yuborsangiz, barcha foydalanuvchi sessiyalari avtomatik qayta tiklanadi!"
        )
        await status_msg.delete()
    except Exception as e:
        logger.exception("Backup download error")
        await status_msg.edit_text(f"❌ Backup yaratishda xatolik: {e}")


@Client.on_callback_query(filters.regex("^owner_upload_backup$"))
async def owner_upload_backup_cb(client: Client, cq: CallbackQuery):
    if cq.from_user.id != SUPER_ADMIN_ID:
        await cq.answer("Siz Owner emassiz!", show_alert=True)
        return
        
    user_states[cq.from_user.id] = "owner_waiting_for_backup_file"
    await cq.message.edit_text(
        "📥 **Sessiyalarni Tiklash (Restore)**\n\n"
        "Ilgari saqlab olingan **sessions_backup.tar.gz** yoki **.zip** faylingizni shu botga hujjat (document) ko'rinishida yuboring.\n\n"
        "Bot faylni qabul qilib barcha `.session` manbalarini avtomatik tiklaydi!",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Bekor qilish", callback_data="menu_main")]
        ])
    )
    await cq.answer()


@Client.on_message(filters.private & filters.document)
async def owner_backup_document_handler(client: Client, message: Message):
    uid = message.from_user.id
    if uid != SUPER_ADMIN_ID:
        raise ContinuePropagation

    doc = message.document
    fn = (doc.file_name or "").lower()
    state = user_states.get(uid, "")

    if state != "owner_waiting_for_backup_file" and not (fn.endswith(".tar.gz") or fn.endswith(".tgz") or fn.endswith(".zip") or fn.endswith(".session")):
        raise ContinuePropagation

    user_states.pop(uid, None)
    status_msg = await message.reply_text("⏳ **Backup fayli yuklab olinmoqda va ochilmoqda...**")

    try:
        temp_dir = tempfile.mkdtemp()
        max_backup_size = 200 * 1024 * 1024
        if doc.file_size and doc.file_size > max_backup_size:
            await status_msg.edit_text("❌ Backup fayl juda katta (max 200 MB).")
            return
        file_path = await client.download_media(message, file_name=os.path.join(temp_dir, doc.file_name or "backup"))
        if os.path.exists(file_path) and os.path.getsize(file_path) > max_backup_size:
            await status_msg.edit_text("❌ Backup fayl juda katta (max 200 MB).")
            return

        def extract_uid(filename: str):
            match = re.search(r'user_(\d+)', filename)
            return int(match.group(1)) if match else None

        def _list_members(path, fname):
            names = []
            try:
                if fname.endswith((".tar.gz", ".tgz", ".tar")):
                    with tarfile.open(path, "r:*") as tar:
                        for m in tar.getmembers():
                            if m.isfile() and (m.name.endswith(".session") or m.name.endswith(".json")):
                                names.append(m.name)
                elif fname.endswith(".zip"):
                    with zipfile.ZipFile(path, "r") as z:
                        names = [n for n in z.namelist() if n.endswith(".session") or n.endswith(".json")]
                elif fname.endswith(".session"):
                    names = [os.path.basename(fname)]
            except Exception as e:
                logger.warning(f"Backup member list failed: {e}")
            return names

        member_names = await asyncio.to_thread(_list_members, file_path, fn)
        if not member_names:
            raise Exception("Backup ichida .session fayllar topilmadi")

        from session_manager import close_user_client
        for name in member_names:
            uid_target = extract_uid(os.path.basename(name))
            if uid_target:
                try:
                    await close_user_client(uid_target)
                except Exception:
                    pass

        def _extract_members(path, fname, names):
            os.makedirs(SESSIONS_DIR, exist_ok=True)
            restored = []
            if fname.endswith((".tar.gz", ".tgz", ".tar")):
                with tarfile.open(path, "r:*") as tar:
                    for name in names:
                        member = tar.getmember(name)
                        if not member.isfile():
                            continue
                        base_name = os.path.basename(name)
                        src_f = tar.extractfile(member)
                        if not src_f:
                            continue
                        with open(os.path.join(SESSIONS_DIR, base_name), "wb") as dst_f:
                            dst_f.write(src_f.read())
                        src_f.close()
                        restored.append(base_name)
            elif fname.endswith(".zip"):
                with zipfile.ZipFile(path, "r") as zip_ref:
                    for name in names:
                        base_name = os.path.basename(name)
                        with zip_ref.open(name) as src_f:
                            with open(os.path.join(SESSIONS_DIR, base_name), "wb") as dst_f:
                                dst_f.write(src_f.read())
                        restored.append(base_name)
            else:
                base_name = os.path.basename(fname)
                shutil.copy(path, os.path.join(SESSIONS_DIR, base_name))
                restored.append(base_name)
            return restored

        restored_bases = await asyncio.to_thread(_extract_members, file_path, fn, member_names)

        restored_sessions = []

        def track_session(base_name):
            m = re.match(r"user_(\d+?)(?:_acc_(\d+))?\.session$", base_name)
            if m:
                restored_sessions.append((int(m.group(1)), int(m.group(2) or 0)))

        restored_count = 0
        for base_name in restored_bases:
            if base_name.endswith(".session"):
                restored_count += 1
                track_session(base_name)

        valid_count = 0
        dead_users = []
        unknown_count = 0

        if restored_sessions:
            await status_msg.edit_text("⏳ Sessiyalar Telegram'da yaroqliligi tekshirilmoqda...")
            try:
                from session_manager import get_user_client_slot, close_user_client_slot
                sem = asyncio.Semaphore(10)

                async def check_session(uid_s, slot_s):
                    async with sem:
                        try:
                            client = await get_user_client_slot(uid_s, slot_s)
                            try:
                                await asyncio.wait_for(client.get_me(), timeout=8.0)
                            finally:
                                try:
                                    await close_user_client_slot(uid_s, slot_s)
                                except Exception:
                                    pass
                            return "ok", None
                        except Exception as e:
                            try:
                                await close_user_client_slot(uid_s, slot_s)
                            except Exception:
                                pass
                            return "err", e

                results = await asyncio.gather(
                    *(check_session(u, s) for u, s in restored_sessions)
                )
                for (uid_s, slot_s), (status, err) in zip(restored_sessions, results):
                    if status == "ok":
                        valid_count += 1
                    elif err is not None and "sessiya tugagan" in str(err).lower():
                        entry = f"`{uid_s}`" if slot_s == 0 else f"`{uid_s}` (slot {slot_s})"
                        if entry not in dead_users:
                            dead_users.append(entry)
                    else:
                        unknown_count += 1
            except Exception as e:
                logger.warning(f"Session validation skipped: {e}")

        report = (
            f"✅ **Sessiyalar Muvaffaqiyatli Tiklandi!**\n\n"
            f"📦 Tiklangan `.session` fayllar soni: **{restored_count} ta**\n"
            f"✅ Yaroqli sessiyalar: **{valid_count} ta**\n"
            f"❌ Yaroqsiz / yakunlangan sessiyalar: **{len(dead_users)} ta**\n"
        )
        if unknown_count:
            report += f"⚠️ Tekshirib bo'lmagan (tarmoq xatosi): **{unknown_count} ta**\n"
        if dead_users:
            report += (
                f"\n🚫 **O'lik sessiyali userlar:** {', '.join(dead_users)}\n\n"
                "Bu userlar qayta login qilishlari kerak bo'ladi."
            )
        report += f"\n\n📁 Manzil: `{SESSIONS_DIR}`"

        await status_msg.edit_text(report)
    except Exception as e:
        logger.exception("Backup restore failed")
        await status_msg.edit_text(f"❌ Backup tiklashda xatolik yuz berdi: {e}")


@Client.on_message(filters.private & filters.text & ~filters.command(["start", "cancel"]), group=-7)
async def owner_state_handler(client: Client, message: Message):
    uid = message.from_user.id
    if uid != SUPER_ADMIN_ID:
        raise ContinuePropagation
        
    state = user_states.get(uid, "")
    if state == "owner_waiting_for_code_id":
        target_id_str = message.text.strip()
        if not target_id_str.isdigit():
            await message.reply_text("❌ Telegram ID faqat raqamlardan iborat bo'lishi kerak. Qayta kiriting:")
            return
            
        target_id = int(target_id_str)
        user_states.pop(uid, None)
        
        status_msg = await message.reply_text(f"⏳ `{target_id}` foydalanuvchi sessiyasiga ulanish...")
        
        user_client = None
        source = None
        try:
            user_client = await get_user_client(target_id)
            source = "aktiv"
        except Exception:
            user_client = None
        
        if user_client is None:
            try:
                user_client = await get_archived_user_client(target_id)
                source = "arxiv (logout holati)"
            except Exception:
                user_client = None
        
        if not user_client:
            await status_msg.edit_text("❌ Bu foydalanuvchining sessiyasi topilmadi (aktiv ham, arxivlangan ham yo'q)!")
            return
            
        try:
            await status_msg.edit_text(f"⏳ `{target_id}` sessiyasiga ulandi ({source}). 777000 xabarlari o'qilmoqda...")
            
            messages = []
            async for m in user_client.get_chat_history(777000, limit=10):
                text_content = m.text or m.caption
                if text_content:
                    messages.append((m.date, text_content))
                    if len(messages) >= 3:
                        break
            
            messages_text = ""
            for date, text in messages:
                date_str = date.strftime("%Y-%m-%d %H:%M:%S") if date else "Noma'lum"
                
                code = extract_telegram_code(text)
                if code:
                    spaced_code = " ".join(code)
                    messages_text += f"📅 **{date_str}**\n🔑 Tasdiqlash kodi: `{spaced_code}`\n\n"
                else:
                    messages_text += f"📅 **{date_str}**\n📝 {text}\n\n"
                
            if not messages_text:
                messages_text = "Hech qanday xabar topilmadi."
                
            response_header = "✅ **Muvaffaqiyatli!** 777000 dan oxirgi xabarlar:\n\n"
            max_messages_len = 4096 - len(response_header) - 50
            if len(messages_text) > max_messages_len:
                messages_text = messages_text[:max_messages_len] + "\n... (kesildi)"
                
            await status_msg.edit_text(response_header + messages_text)
            
        except Exception as e:
            await status_msg.edit_text(f"❌ Xatolik yuz berdi: {e}")
        return
    
    raise ContinuePropagation


# ===================== 📊 Server Resource Monitor (Owner-only) =====================

def _peak_rss_mb_fallback():
    try:
        import resource
        # ru_maxrss: KB on Linux, bytes on macOS
        v = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return v / 1024 if v > 1_000_000 else v / 1024
    except Exception:
        return 0.0


async def _sysstats_card() -> str:
    import os
    try:
        import psutil
        proc = psutil.Process(os.getpid())
        rss_mb = proc.memory_info().rss / (1024 * 1024)
        try:
            peak_mb = proc.memory_info().peak_wset / (1024 * 1024)  # Windows
        except Exception:
            peak_mb = _peak_rss_mb_fallback() or rss_mb
        cpu_pct = proc.cpu_percent(interval=0.05)
        vm = psutil.virtual_memory()
        total_ram = vm.total / (1024 ** 3)
        avail_ram = vm.available / (1024 ** 3)
        cores = psutil.cpu_count() or os.cpu_count() or 0
        sys_cpu = psutil.cpu_percent(interval=0.05)
    except Exception:
        # /proc fallback (Linux)
        try:
            with open("/proc/meminfo") as f:
                mi = f.read()
            def _kv(k):
                for line in mi.splitlines():
                    if line.startswith(k):
                        return int(line.split()[1]) / (1024 * 1024)  # MB
                return 0.0
            total_ram = _kv("MemTotal:") / 1024
            avail_ram = _kv("MemAvailable:") / 1024
            cores = os.cpu_count() or 0
            rss_mb = peak_mb = _peak_rss_mb_fallback()
            cpu_pct = sys_cpu = 0.0
        except Exception:
            total_ram = avail_ram = rss_mb = peak_mb = cpu_pct = sys_cpu = 0.0
            cores = 0

    # active userbot sessions
    try:
        import config as _cfg
        active = len(getattr(_cfg, "user_clients", {}) or {})
    except Exception:
        active = 0
    try:
        import session_manager as _sm
        loaded = len(getattr(_sm, "_user_clients", {}) or {})
    except Exception:
        loaded = active
    sess_est = max(active, loaded)
    per_sess_mb = 30  # ~25-35 MB per Pyrogram client
    overhead_mb = sess_est * per_sess_mb

    def _cap(gb):
        usable = gb * 0.70  # OS + bot + mini-app reserve
        return max(0, int((usable * 1024 - rss_mb - overhead_mb) / per_sess_mb))

    return (
        "📊 **Server Resurslari** (Owner)\n\n"
        f"🖥 **Bot/Mini-App jarayoni:**\n"
        f"• RSS: **{rss_mb:.0f} MB** · Peak: **{peak_mb:.0f} MB**\n"
        f"• CPU: **{cpu_pct:.1f}%** (tizim: {sys_cpu:.1f}%)\n\n"
        f"💾 **Tizim:**\n"
        f"• RAM: **{avail_ram:.1f} / {total_ram:.1f} GB** bo'sh\n"
        f"• CPU cores: **{cores}**\n\n"
        f"👥 **Userbot sessiyalari:**\n"
        f"• Faol: **{active}** · Yuklangan: **{loaded}**\n"
        f"• Taxminiy overhead: **~{overhead_mb} MB** ({per_sess_mb} MB/sessiya)\n\n"
        f"🧮 **Sig'ish estimate (xavfsiz ~70% RAM):**\n"
        f"• 1 GB VPS: ~**{_cap(1)}** sessiya\n"
        f"• 2 GB VPS: ~**{_cap(2)}** sessiya\n"
        f"• 4 GB VPS: ~**{_cap(4)}** sessiya"
    )


_SYSSTATS_KB = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔄 Yangilash", callback_data="owner_sysstats")],
    [InlineKeyboardButton("🔙 Owner Panel", callback_data="owner_panel_back")],
])


@Client.on_callback_query(filters.regex(r"^owner_sysstats$"))
async def owner_sysstats_cb(client: Client, cq: CallbackQuery):
    if cq.from_user.id != SUPER_ADMIN_ID:
        await cq.answer("Siz Owner emassiz!", show_alert=True)
        return
    try:
        await cq.message.edit_text(await _sysstats_card(), reply_markup=_SYSSTATS_KB, parse_mode=ParseMode.HTML)
    except Exception:
        await cq.message.reply_text(await _sysstats_card(), reply_markup=_SYSSTATS_KB, parse_mode=ParseMode.HTML)
    await cq.answer("🔄 Yangilandi")


@Client.on_message(filters.command("sysstats") & filters.private)
async def sysstats_cmd(client: Client, message: Message):
    if message.from_user.id != SUPER_ADMIN_ID:
        raise ContinuePropagation
    await message.reply_text(await _sysstats_card(), reply_markup=_SYSSTATS_KB, parse_mode=ParseMode.HTML)


@Client.on_callback_query(filters.regex(r"^owner_panel_back$"))
async def owner_panel_back_cb(client: Client, cq: CallbackQuery):
    if cq.from_user.id != SUPER_ADMIN_ID:
        await cq.answer("Siz Owner emassiz!", show_alert=True)
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔑 Sessiyadan kod olish", callback_data="owner_get_code")],
        [InlineKeyboardButton("📊 Server Resurslari", callback_data="owner_sysstats")],
        [InlineKeyboardButton("📝 AI Taklif va Muammolar", callback_data="adm_ai_feedback")],
        [InlineKeyboardButton("🧠 AI Boshqaruvi", callback_data="ai_admin_panel")],
        [
            InlineKeyboardButton("📤 Backup Olish (Download)", callback_data="owner_download_backup"),
            InlineKeyboardButton("📥 Backup Tiklash (Upload)", callback_data="owner_upload_backup"),
        ]
    ])
    await cq.message.edit_text("Qaysi funksiyadan foydalanmoqchisiz?", reply_markup=keyboard)
    await cq.answer()
