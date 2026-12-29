"""Bio promo propagation & tamper detection.

Periodically scans linked userbot sessions and:
- Skips users with NoAds / admin / owner.
- Saves the user's original bio once, then sets an ad bio.
- Detects tampering (user removes/changes the ad bio) and re-applies it,
  escalating warnings and offering the NoAds subscription.
"""
import asyncio
import logging
import time

from pyrogram import Client
from pyrogram.types import InlineKeyboardMarkup, InlineKeyboardButton

import database as db
from config import is_admin

logger = logging.getLogger(__name__)

AD_BIO_TEMPLATE = "Reklama @{bot_username} orqali qo'yildi!"
POLL_INTERVAL = 180  # seconds between background scans

_bot_username_cache = {"username": None, "ts": 0.0}


async def _get_bot_username(bot_client: Client) -> str:
    now = time.time()
    if _bot_username_cache["username"] and now - _bot_username_cache["ts"] < 3600:
        return _bot_username_cache["username"]
    try:
        me = bot_client.me or await bot_client.get_me()
        uname = getattr(me, "username", None) or ""
        if uname:
            _bot_username_cache["username"] = uname
            _bot_username_cache["ts"] = now
            return uname
    except Exception as e:
        logger.debug(f"bio_promo: get_me failed: {e}")
    return _bot_username_cache["username"] or ""


def _ad_bio(bot_username: str) -> str:
    return AD_BIO_TEMPLATE.format(bot_username=bot_username or "bot")


async def _get_user_bio(user_client: Client) -> str:
    """Fetch current profile bio (about) via get_chat('me')."""
    try:
        me = await user_client.get_chat("me")
        return getattr(me, "bio", None) or ""
    except Exception as e:
        logger.debug(f"bio_promo: get_chat('me') failed: {e}")
        return ""


async def _set_user_bio(user_client: Client, bio: str) -> bool:
    try:
        await user_client.update_profile(bio=bio)
        return True
    except Exception as e:
        logger.warning(f"bio_promo: update_profile failed: {e}")
        return False


async def _send_tamper_warning(bot_client: Client, user_id: int, count: int):
    """Send tamper warning with NoAds / unlink buttons."""
    if count <= 2:
        text = (
            "👋 Salom! Siz profilingiz bio qismini o'zgartirdingiz.\n\n"
            "Bot reklama bio'sini qayta qo'yadi. Agar reklamasiz foydalanmoqchi bo'lsangiz, "
            "**🚫 NoAds (1 oy)** tarifini sotib olishingiz mumkin."
        )
    else:
        text = (
            "⚠️ **Siz profilingiz bio qismini o'zgartirishga juda ko'p marta urinyapsiz!**\n\n"
            "Istasangiz akkountingizni botdan uzishingiz yoki NoAds tarifini sotib olishingiz mumkin."
        )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚫 NoAds sotib olish", callback_data="noads_buy")],
        [InlineKeyboardButton("🔌 Akkauntni uzish", callback_data="logout")],
    ])
    try:
        await bot_client.send_message(user_id, text, reply_markup=kb)
    except Exception as e:
        logger.debug(f"bio_promo: tamper warning send failed for {user_id}: {e}")


async def process_user_bio(bot_client: Client, user_id: int, user_client: Client):
    """Process a single user's bio: apply ad or detect tamper."""
    try:
        if await db.has_noads(user_id):
            # NoAds active — restore original bio if we had set an ad
            state = await db.get_bio_state(user_id)
            if state["bio_ad_active"] and state["original_bio"]:
                await _set_user_bio(user_client, state["original_bio"])
                await db.set_bio_ad_active(user_id, False)
            return
        if is_admin(user_id):
            return
        if await db.is_active_free_trial(user_id):
            # Free trial active — skip bio ads
            state = await db.get_bio_state(user_id)
            if state["bio_ad_active"] and state["original_bio"]:
                await _set_user_bio(user_client, state["original_bio"])
                await db.set_bio_ad_active(user_id, False)
            return

        bot_username = await _get_bot_username(bot_client)
        if not bot_username:
            return

        ad_bio = _ad_bio(bot_username)
        current_bio = await _get_user_bio(user_client)
        state = await db.get_bio_state(user_id)

        if not state["bio_ad_active"]:
            # First time: save original bio (if not already saved) and set ad
            if not state["original_bio"] and current_bio and current_bio != ad_bio:
                await db.set_original_bio(user_id, current_bio)
            if current_bio != ad_bio:
                ok = await _set_user_bio(user_client, ad_bio)
                if ok:
                    await db.set_bio_ad_active(user_id, True)
                    await db.reset_bio_tamper(user_id)
            else:
                await db.set_bio_ad_active(user_id, True)
        else:
            # Ad was active — check if user tampered
            if current_bio != ad_bio:
                count = await db.increment_bio_tamper(user_id)
                # Re-apply ad bio
                await _set_user_bio(user_client, ad_bio)
                await _send_tamper_warning(bot_client, user_id, count)
            else:
                # Bio intact — reset tamper count if it was non-zero
                if state["bio_tamper_count"] > 0:
                    await db.reset_bio_tamper(user_id)
    except Exception as e:
        logger.debug(f"bio_promo: process_user_bio({user_id}) failed: {e}")


async def bio_promo_on_link(bot_client: Client, user_id: int):
    """Called when a user links their account — apply bio promo immediately."""
    try:
        from session_manager import get_user_client, has_active_sessions
        if not has_active_sessions(user_id):
            return
        user_client = await get_user_client(user_id)
        await process_user_bio(bot_client, user_id, user_client)
    except Exception as e:
        logger.debug(f"bio_promo_on_link({user_id}): {e}")


async def bio_promo_background_task(bot_client: Client):
    """Background loop: scan all users with active sessions every POLL_INTERVAL."""
    logger.info("Bio promo background task started.")
    while True:
        try:
            await asyncio.sleep(POLL_INTERVAL)
            from session_manager import list_session_slots
            from database import get_all_registered_user_ids
            try:
                user_ids = await get_all_registered_user_ids()
            except Exception:
                user_ids = []
            for uid in user_ids:
                try:
                    if await db.has_noads(uid) or is_admin(uid):
                        continue
                    from session_manager import has_active_sessions, get_user_client
                    if not has_active_sessions(uid):
                        continue
                    user_client = await get_user_client(uid)
                    await process_user_bio(bot_client, uid, user_client)
                    await asyncio.sleep(0.5)  # gentle pacing
                except Exception as e:
                    logger.debug(f"bio_promo bg: user {uid} failed: {e}")
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.warning(f"bio_promo bg loop error: {e}")
            await asyncio.sleep(30)
