import asyncio
import sys
import logging
import time
import os

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

if sys.platform != "win32":
    asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())

from pyrogram import Client, idle
from pyrogram.types import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats, MenuButtonWebApp, WebAppInfo
import fork_recovery  # noqa: E402
import vento_supervision  # noqa: E402
from config import API_ID, API_HASH, BOT_TOKEN, BASE_DIR, SESSIONS_DIR, bot_client
import config
from database import init_db, get_all_users, remove_user, mark_user_warned, get_known_user
from locales import get_text
from queue_manager import queue_manager
from plugins.utag import utag_timer_background_task
from plugins.timer import shutdown_timers
from login_system import login_service
from service_initializer import initialize_services
from refresh_sessions import daily_session_refresh_task

try:
    from eco_mode import get_limits as _eco_lim, is_eco_sync as _eco_sync
    _ECO_WORKERS = int(_eco_lim(_eco_sync()).get("workers", 4))
except Exception:
    _ECO_WORKERS = 4

app = Client(
    "empire_bot_session",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=BASE_DIR,
    plugins=dict(root="plugins"),
    workers=_ECO_WORKERS,
    device_model="iPhone",
    app_version="11.7.2",
    system_version="iOS 17.5.1"
)

async def subscription_checker():
    while True:
        try:
            now = int(time.time())
            users = await get_all_users()
            for user in users:
                user_id = user["user_id"]
                expiry = user["expiry_date"]
                warned = user["warned"]
                
                user_info = await get_known_user(user_id)
                lang = user_info.get("language", "uz") if user_info else "uz"
                
                if 0 < expiry < now:
                    try:
                        await app.send_message(
                            user_id, 
                            get_text("subscription_expired", lang)
                        )
                    except Exception:
                        pass
                    
                    await remove_user(user_id)
                    logger.info(f"Foydalanuvchi {user_id} obunasi tugadi va o'chirildi.")
                
                elif 0 < expiry - now <= 86400 and not warned:
                    try:
                        await app.send_message(
                            user_id,
                            get_text("subscription_warning", lang)
                        )
                        await mark_user_warned(user_id)
                    except Exception:
                        pass
                        
                await asyncio.sleep(0.5)
        except Exception as e:
            logger.error(f"Subscription checker xatosi: {e}")
        
        await asyncio.sleep(3600)

async def register_bot_commands():
    default_commands = [
        BotCommand("start", "Botni ishga tushirish / menyuni ochish"),
        BotCommand("giveaway", "Konkurs yaratish va boshqarish"),
        BotCommand("stats", "Guruh statistikasi va Top-20 faollar"),
        BotCommand("statssettings", "Guruh aktivligi va reyting sozlamalari (Adminlar)"),
        BotCommand("rank", "Foydalanuvchi darajasi va XP statistikasi"),
        BotCommand("top", "Guruhning Top-10 faol a'zolari reytingi"),
        BotCommand("challenge", "Guruh maqsadi va faoliyat rejasi"),
        BotCommand("setchallenge", "Yangi guruh maqsadi o'rnatish"),
        BotCommand("xpsettings", "Guruh XP va Level sozlamalari"),
        BotCommand("checkxp", "Foydalanuvchi XP paneli (Bot adminlari)"),
        BotCommand("atag", "Guruh a'zolarini tegish (utag jarayoni)"),
        BotCommand("taymer", "Taymer o'rnatish: /taymer <soniya> <xabar>"),
        BotCommand("cancel", "Faol taymerni bekor qilish"),
        BotCommand("stop", "Utug jarayonini to'xtatish"),
        BotCommand("pause", "Utug jarayonini pauza qilish"),
        BotCommand("resume", "Pauzadagi jarayonni davom ettirish"),
    ]
    private_commands = [
        BotCommand("start", "Botni ishga tushirish / menyuni ochish"),
        BotCommand("giveaway", "Konkurs yaratish va boshqarish"),
        BotCommand("admin", "Admin panelini ochish (faqat adminlar uchun)"),
        BotCommand("rank", "Foydalanuvchi darajasi va XP statistikasi"),
        BotCommand("top", "Guruhning Top-10 faol a'zolari reytingi"),
        BotCommand("challenge", "Guruh maqsadi va faoliyat rejasi"),
        BotCommand("setchallenge", "Yangi guruh maqsadi o'rnatish"),
        BotCommand("atag", "Guruh a'zolarini tegish (utag jarayoni)"),
        BotCommand("taymer", "Taymer o'rnatish: /taymer <soniya> <xabar>"),
        BotCommand("cancel", "Faol taymerni bekor qilish"),
        BotCommand("stop", "Utug jarayonini to'xtatish"),
        BotCommand("pause", "Utug jarayonini pauza qilish"),
        BotCommand("resume", "Pauzadagi jarayonni davom ettirish"),
    ]
    try:
        await app.delete_bot_commands()

        await app.set_bot_commands(default_commands)

        await app.set_bot_commands(default_commands, scope=BotCommandScopeAllGroupChats())

        await app.set_bot_commands(private_commands, scope=BotCommandScopeAllPrivateChats())
        
        logger.info("Bot commands registered successfully (default, group & private scopes)")
    except Exception as e:
        logger.warning("Bot command registration failed: %r", e)


    try:
        import json
        import urllib.request
        from config import MINI_APP_URL, BOT_TOKEN as _BOT_TOKEN
        url = f"https://api.telegram.org/bot{_BOT_TOKEN}/setChatMenuButton"
        payload = {
            "menu_button": {
                "type": "web_app",
                "text": "Mini App",
                "web_app": {"url": MINI_APP_URL}
            }
        }
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        def _post_menu_button():
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))

        result = await asyncio.to_thread(_post_menu_button)
        if result.get("ok"):
            logger.info("Menu button set to Mini App: %s", MINI_APP_URL)
        else:
            logger.warning("Menu button API response: %s", result)
    except Exception as e:
        logger.warning("Menu button setup failed: %r", e)


async def main():
    logger.info("Ma'lumotlar bazasi tayyorlanmoqda...")
    await init_db()

    try:
        from eco_mode import get_mode, get_limits_by_mode, get_mode_description
        _mode = await get_mode()
        _lim = get_limits_by_mode(_mode)
        logger.info(f"Mode: {get_mode_description(_mode)} | limits={_lim}")
    except Exception as e:
        logger.warning(f"Mode o'qilmadi: {e}")
    
    logger.info("Ma'lumotlar bazasi jadvallari tayyorlanmoqda...")
    from database import init_database_tables
    await init_database_tables()
    
    logger.info("Adminlar ro'yxati yuklanmoqda...")
    await config.load_admin_ids_from_db()
    logger.info(f"Jami {len(config.ADMIN_IDS)} ta admin yuklandi.")
    
    logger.info("Modular xizmatlar ishga tushmoqda...")
    services_initialized = await initialize_services()
    if not services_initialized:
        logger.error("Xizmatlarni ishga tushirish muvaffaqiyatsiz tugadi!")
        return
    
    logger.info("Bot ishga tushmoqda...")
    config.bot_client = app
    
    vento_supervision.install_vento_supervision(app)
    logger.info("Vento diagnostic supervision installed.")
    
    await app.start()
    
    await register_bot_commands()
    
    logger.info("Bot tayyor! Smart plaginlar yuklandi.")


    await _spawn_guarded("Subscription Checker", subscription_checker())
    logger.info("Obuna tekshiruvchi (Subscription Checker) ishga tushdi.")
    
    await _spawn_guarded("UTAG Timer", utag_timer_background_task(app))
    logger.info("UTAG Timer ishga tushdi.")
    
    await queue_manager.start()
    logger.info("Queue manager ishga tushdi.")

    await _spawn_guarded("Login Cleanup", _login_cleanup_task())
    logger.info("Login system cleanup task ishga tushdi.")

    await _spawn_guarded("Daily Session Refresh", daily_session_refresh_task())
    logger.info("Daily session refresh ishga tushdi.")
    
    try:
        await idle()
    except Exception as e:
        error_str = str(e).upper()
        # Bot sessiyasi uzilganda
        if any(kw in error_str for kw in ["AUTH_KEY_UNREGISTERED", "AUTH_KEY_INVALID", "SESSION_EXPIRED", "SESSION_REVOKED", "AUTH_KEY_DUPLICATED"]):
            logger.error(f"Bot sessiyasi uzildi: {e}")
            try:
                from database import get_all_users
                users = await get_all_users()
                for user in users:
                    user_id = user["user_id"]
                    try:
                        await app.send_message(
                            user_id,
                            "❌ **Bot akkauntingizdan uzildi!**\n\n"
                            "Telegram bot sessiyasi kutilmaganda tugagan yoki chiqarib yuborilgan.\n\n"
                            "🔧 **Yechim:**\n"
                            "Ishlatishda davom etish uchun qayta ulang - /start"
                        )
                    except Exception:
                        pass
            except Exception:
                pass
        else:
            logger.exception(f"Bot kutilmagan xatolik bilan to'xtadi: {e}")
    finally:
        await shutdown_timers()

        current = asyncio.current_task()
        tasks_to_cancel = [
            task for task in list(_background_tasks)
            if task is not current and not task.done()
        ]
        for task in tasks_to_cancel:
            task.cancel()
        if tasks_to_cancel:
            await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

        if app.is_connected:
            await app.stop()
        logger.info("Bot to'xtatildi.")


_background_tasks: set = set()


def _log_task_failure(future: asyncio.Task):
    if future.cancelled():
        logger.warning("[BACKGROUND] A background task was cancelled.")
        return
    exc = future.exception()
    if exc is not None:
        logger.exception(
            "[BACKGROUND] A background task died with an unhandled exception. "
            "The affected subsystem is no longer running: %r", exc,
            exc_info=(type(exc), exc, exc.__traceback__)
        )
    _background_tasks.discard(future)


async def _spawn_guarded(name: str, coroutine) -> asyncio.Task:
    task = asyncio.create_task(coroutine)
    _background_tasks.add(task)
    task.add_done_callback(_log_task_failure)
    logger.info("Background task started: %s", name)
    return task


async def _login_cleanup_task():
    while True:
        try:
            await login_service.state_manager.cleanup_expired_sessions()
        except Exception as e:
            logger.error(f"Login cleanup error: {e}")
        await asyncio.sleep(300)

if __name__ == "__main__":
    loop = asyncio.get_event_loop()
    try:
        loop.run_until_complete(main())
    except KeyboardInterrupt:
        logger.info("Dastur foydalanuvchi tomonidan to'xtatildi.")
