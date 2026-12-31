from pyrogram import Client, filters
from pyrogram.enums import ParseMode
from pyrogram.types import (
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    PreCheckoutQuery,
    Message,
    LabeledPrice,
    WebAppInfo
)
from config import SUPER_ADMIN_ID, SECOND_ADMIN_ID, MINI_APP_URL
from database import (
    get_promo_code, use_promo_code, get_penalty, mark_penalty_paid,
    SUBSCRIPTION_PLANS, VC_BUNDLES, can_buy_subscription, get_user_plan_tier,
    get_user_subscription, grant_plan, buy_vc_bundle,
    has_noads, grant_noads, get_bio_state,
    get_plan_configs, get_plan_config, get_enabled_plans, get_plan_stars, is_plan_enabled,
    is_stars_charge_processed, mark_stars_charge_processed,
)
import logging
from datetime import datetime
import time

logger = logging.getLogger(__name__)

async def _plans_kb(uid: int, can_buy: bool) -> InlineKeyboardMarkup:
    rows = []
    if can_buy:
        configs = await get_plan_configs()
        # Subscription plans (plus, pro, max, ultra)
        for key in ("plus", "pro", "max", "ultra"):
            cfg = configs.get(key)
            if not cfg or not cfg.get("enabled", True):
                continue
            stars = int(cfg.get("stars", 0))
            name = cfg.get("name", key.title())
            days_label = cfg.get("days_label", "")
            vc_bonus = int(cfg.get("vc_bonus", 0))
            mult = int(cfg.get("mult", 1))
            mult_str = f" 🔥{mult}x" if mult > 1 else ""
            rows.append([InlineKeyboardButton(
                f"⭐ {name} — {days_label} / {stars}⭐ (+{vc_bonus}🪙){mult_str}",
                callback_data=f"plan_buy_{key}"
            )])
        rows.append([InlineKeyboardButton("💳 Karta orqali (Tez kunda)", callback_data="card_soon")])
    else:
        rows.append([InlineKeyboardButton("🔒 Faol obuna mavjud — muddati tugagach yangilanadi", callback_data="ignore_click")])
    # NoAds button (always visible if enabled)
    noads_cfg = await get_plan_config("noads")
    if noads_cfg and noads_cfg.get("enabled", True):
        noads_stars = int(noads_cfg.get("stars", 50))
        rows.append([InlineKeyboardButton(f"🚫 NoAds ({noads_cfg.get('days_label', '1 oylik')} — {noads_stars}⭐)", callback_data="noads_buy")])
    rows += [
        [InlineKeyboardButton("🪙 VenCoin sotib olish", callback_data="vc_shop")],
        [InlineKeyboardButton("🎟️ Promokodim bor", callback_data="payment_promo_input")],
    ]
    return InlineKeyboardMarkup(rows)


async def _plans_text(uid: int, can_buy: bool) -> str:
    tier = await get_user_plan_tier(uid)
    plan = SUBSCRIPTION_PLANS.get(tier)
    if can_buy:
        status = "Tarif tanlang — Stars orqali to'lov bir zumda:"
    elif plan:
        exp = await get_user_subscription(uid)
        exp_s = time.strftime("%d.%m.%Y", time.localtime(int(exp))) if exp else "—"
        status = f"🔒 **{plan['name']}** tarifingiz faol (gacha {exp_s}) — muddati tugagach yangilaysiz."
    else:
        status = "🔒 Faol obuna mavjud."

    configs = await get_plan_configs()
    lines = ["⭐️ **Obuna tariflari**\n\n", "Botdan to'liq foydalanish uchun tarif tanlang:\n\n"]
    for key in ("plus", "pro", "max", "ultra"):
        cfg = configs.get(key)
        if not cfg or not cfg.get("enabled", True):
            continue
        name = cfg.get("name", key.title())
        days_label = cfg.get("days_label", "")
        stars = int(cfg.get("stars", 0))
        vc_bonus = int(cfg.get("vc_bonus", 0))
        mult = int(cfg.get("mult", 1))
        mult_str = f" · 🔥{mult}x" if mult > 1 else ""
        lines.append(f"• **{name}** — {days_label} · {stars}⭐ · +{vc_bonus}🪙{mult_str}\n")

    # NoAds line
    noads_cfg = configs.get("noads")
    if noads_cfg and noads_cfg.get("enabled", True):
        noads_stars = int(noads_cfg.get("stars", 50))
        noads_days = noads_cfg.get("days_label", "1 oylik")
        lines.append(f"\n🚫 **NoAds** — {noads_days} · {noads_stars}⭐ (reklamasiz)\n")

    lines.append(f"\n{status}")
    return "".join(lines)


async def send_plans_offer(client: Client, chat_id: int):
    """Send plans storefront to a chat (used on unsubscribed /start)."""
    try:
        can_buy = await can_buy_subscription(chat_id)
        if not can_buy:
            return
        text = await _plans_text(chat_id, True)
        kb = await _plans_kb(chat_id, True)
        kb.keyboard.append([InlineKeyboardButton("� Bosh menyu", callback_data="menu_main")])
        await client.send_message(chat_id, text, reply_markup=kb, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.debug(f"send_plans_offer({chat_id}): {e}")


@Client.on_callback_query(filters.regex("^menu_payment$"))
async def payment_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    logger.info(f"[PAYMENT] menu_payment callback received from user {uid}")

    can_buy = await can_buy_subscription(uid)
    text = await _plans_text(uid, can_buy)
    keyboard_buttons = (await _plans_kb(uid, can_buy)).keyboard

    # Add Mini App button only if MINI_APP_URL is a valid HTTPS URL (dynamic read — tunnel may update it)
    try:
        import config as _config
        _mini_url = (getattr(_config, "MINI_APP_URL", "") or "").strip()
    except Exception:
        _mini_url = ""
    if _mini_url.startswith("https://"):
        keyboard_buttons.append([InlineKeyboardButton("📱 Mini App orqali to'lash", web_app=WebAppInfo(url=f"{_mini_url}/subscription"))])

    keyboard_buttons.append([InlineKeyboardButton("🏠 Bosh menyu", callback_data="menu_main")])

    try:
        await cq.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard_buttons), parse_mode=ParseMode.HTML)
        await cq.answer()
        logger.info(f"[PAYMENT] menu_payment callback completed successfully for user {uid}")
    except Exception as e:
        logger.error(f"[PAYMENT] menu_payment callback error for user {uid}: {e}")
        await cq.answer("❌ Xatolik yuz berdi", show_alert=True)


@Client.on_callback_query(filters.regex("^plan_buy_(plus|pro|max|ultra)$"))
async def plan_buy_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    tier = cq.matches[0].group(1)
    if not await can_buy_subscription(uid):
        await cq.answer("🔒 Sizda allaqachon faol tarif mavjud!", show_alert=True)
        return
    # Check if plan is enabled and get dynamic price
    cfg = await get_plan_config(tier)
    if not cfg or not cfg.get("enabled", True):
        await cq.answer("❌ Bu tarif hozircha o'chirilgan.", show_alert=True)
        return
    stars = int(cfg.get("stars", 0))
    name = cfg.get("name", tier.title())
    days_label = cfg.get("days_label", "")
    vc_bonus = int(cfg.get("vc_bonus", 0))
    mult = int(cfg.get("mult", 1))
    try:
        await client.get_users(uid)
        await client.send_invoice(
            chat_id=uid,
            title=f"⭐️ {name} — {days_label}",
            description=f"{days_label} obuna · +{vc_bonus} VenCoin bonus · 🔥{mult}x streak",
            payload=f"plan_{tier}",
            currency="XTR",
            prices=[LabeledPrice(f"⭐️ {name} tarif", stars)],
        )
        await cq.answer("To'lov fakturasi yuborildi!")
    except Exception as e:
        logger.error(f"plan invoice failed for {uid}: {e}")
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex("^vc_shop$"))
async def vc_shop_callback(client: Client, cq: CallbackQuery):
    rows = [
        [InlineKeyboardButton(f"{b['label']} — {b['stars']}⭐", callback_data=f"vc_pack_{k}")]
        for k, b in VC_BUNDLES.items()
    ]
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")])
    await cq.message.edit_text(
        "🪙 <b>VenCoin to'plamlari</b>\n\nHar qanday vaqtda sotib olinadi (obuna shart emas):",
        reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^vc_pack_(\d+)$"))
async def vc_pack_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    key = cq.matches[0].group(1)
    bundle = VC_BUNDLES.get(key)
    if not bundle:
        await cq.answer("❌ To'plam topilmadi.", show_alert=True)
        return
    try:
        await client.get_users(uid)
        await client.send_invoice(
            chat_id=uid,
            title=f"🪙 {bundle['label']}",
            description=f"{bundle['vc']} VenCoin balansingizga qo'shiladi.",
            payload=f"vc_{key}",
            currency="XTR",
            prices=[LabeledPrice(f"🪙 {bundle['vc']} VenCoin", int(bundle["stars"]))],
        )
        await cq.answer("To'lov fakturasi yuborildi!")
    except Exception as e:
        logger.error(f"vc invoice failed for {uid}: {e}")
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex("^noads_buy$"))
async def noads_buy_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    if await has_noads(uid):
        await cq.answer("✅ Sizda allaqachon NoAds faol!", show_alert=True)
        return
    # Check if NoAds plan is enabled and get dynamic price
    cfg = await get_plan_config("noads")
    if not cfg or not cfg.get("enabled", True):
        await cq.answer("❌ NoAds hozircha o'chirilgan.", show_alert=True)
        return
    stars = int(cfg.get("stars", 50))
    days_label = cfg.get("days_label", "1 oylik")
    try:
        await client.get_users(uid)
        await client.send_invoice(
            chat_id=uid,
            title=f"🚫 NoAds — {days_label} (Reklamasiz)",
            description=f"{days_label} davomida profilingiz bio'siga reklama qo'yilmaydi va VentoTag reklamasi ko'rsatilmaydi.",
            payload="noads_30",
            currency="XTR",
            prices=[LabeledPrice(f"🚫 NoAds {days_label}", stars)],
        )
        await cq.answer("To'lov fakturasi yuborildi!")
    except Exception as e:
        logger.error(f"noads invoice failed for {uid}: {e}")
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex("^card_soon$"))
async def card_soon_callback(client: Client, cq: CallbackQuery):
    await cq.answer("💳 Karta orqali to'lov tez kunda qo'shiladi!", show_alert=True)


# Promo code input state
promo_input_states = {}


@Client.on_callback_query(filters.regex("^payment_promo_input$"))
async def payment_promo_input_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    promo_input_states[uid] = True
    
    await cq.message.edit_text(
        "🎟️ **Promokodni kiriting**\n\n"
        "Promokodingizni quyiga yozing:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")]
        ])
    )
    await cq.answer()


@Client.on_callback_query(filters.regex("^payment_promo_cancel$"))
async def payment_promo_cancel_callback(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    promo_input_states.pop(uid, None)
    await payment_callback(client, cq)


@Client.on_message(filters.private & filters.text)
async def payment_promo_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    if uid not in promo_input_states:
        return
    
    promo_code = message.text.strip().upper()
    promo_input_states.pop(uid, None)
    
    promo = await get_promo_code(promo_code)
    
    if not promo:
        await message.reply_text(
            "❌ **Promokod topilmadi!**\n\n"
            "Kodni tekshirib, qaytadan urinib ko'ring.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")]
            ])
        )
        return
    
    if not promo["is_active"]:
        await message.reply_text(
            "❌ **Promokod faol emas!**\n\n"
            "Bu promokod o'chirilgan yoki bloklangan.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")]
            ])
        )
        return
    
    if promo["used_count"] >= promo["max_uses"]:
        await message.reply_text(
            "❌ **Promokod tugab qolgan!**\n\n"
            "Bu promokod allaqachon maksimal ishlatish soniga yetgan.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")]
            ])
        )
        return
    
    if time.time() > promo["expires_at"]:
        await message.reply_text(
            "❌ **Promokod muddati tugagan!**\n\n"
            "Bu promokodning amal qilish muddati tugagan.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")]
            ])
        )
        return
    
    # Apply discount
    discount_percent = promo["discount_percent"]
    original_price = 100
    discounted_price = int(original_price * (1 - discount_percent / 100))
    
    # Store promo code in session for payment
    promo_input_states[uid] = {"code": promo_code, "discount": discount_percent, "price": discounted_price}
    
    await message.reply_text(
        f"✅ **Promokod qabul qilindi!**\n\n"
        f"Chegirma: {discount_percent}%\n"
        f"Asl narx: {original_price} Stars\n"
        f"Chegirmali narx: {discounted_price} Stars\n\n"
        f"To'lovni davom ettirish uchun quyidagi tugmani bosing.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⭐️ To'lash", callback_data=f"pay_stars_promo_{uid}_{promo['id']}")],
            [InlineKeyboardButton("🔙 Orqaga", callback_data="menu_payment")]
        ])
    )


@Client.on_callback_query(filters.regex(r"^pay_stars_(\d+)$"))
async def pay_stars_callback(client: Client, cq: CallbackQuery):
    uid = int(cq.matches[0].group(1))
    caller_id = cq.from_user.id
    
    if caller_id != uid:
        await cq.answer("⛔️ Ruxsat yo'q!", show_alert=True)
        return
    
    try:
        # Force resolve the entity into Pyrogram storage matrix to prevent PEER_ID_INVALID
        await client.get_users(uid)
        prices = [LabeledPrice("⭐️ Obuna sotib olish", 100)]
        payload = f"stars_payment_{uid}"
        
        await client.send_invoice(
            chat_id=uid,
            title="⭐️ Obuna sotib olish",
            description="Vento botidan 30 kun to'liq foydalanish uchun Stars orqali to'lov qiling.",
            payload=payload,
            currency="XTR",
            prices=prices
        )
        await cq.answer("To'lov fakturasi yuborildi!")
    except Exception as e:
        logger.error(f"Fakturani yuborishda xatolik user_id={uid}: {e}")
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_callback_query(filters.regex(r"^pay_stars_promo_(\d+)_(\d+)$"))
async def pay_stars_promo_callback(client: Client, cq: CallbackQuery):
    uid = int(cq.matches[0].group(1))
    promo_id = int(cq.matches[0].group(2))
    caller_id = cq.from_user.id
    
    if caller_id != uid:
        await cq.answer("⛔️ Ruxsat yo'q!", show_alert=True)
        return
    
    # Get promo info from state
    if uid not in promo_input_states or not isinstance(promo_input_states[uid], dict):
        await cq.answer("❌ Promokod ma'lumotlari topilmadi. Qaytadan urinib ko'ring.", show_alert=True)
        return
    
    promo_state = promo_input_states[uid]
    discounted_price = promo_state["price"]
    
    try:
        # Force resolve the entity into Pyrogram storage matrix to prevent PEER_ID_INVALID
        await client.get_users(uid)
        prices = [LabeledPrice("⭐️ Obuna sotib olish (Chegirmali)", discounted_price)]
        payload = f"stars_payment_promo_{uid}_{promo_id}"
        
        await client.send_invoice(
            chat_id=uid,
            title="⭐️ Obuna sotib olish (Chegirmali)",
            description=f"Vento botidan 30 kun to'liq foydalanish uchun Stars orqali to'lov qiling. Chegirma: {promo_state['discount']}%",
            payload=payload,
            currency="XTR",
            prices=prices
        )
        await cq.answer("To'lov fakturasi yuborildi!")
    except Exception as e:
        logger.error(f"Fakturani yuborishda xatolik user_id={uid}: {e}")
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)


@Client.on_pre_checkout_query()
async def pre_checkout_handler(client: Client, pcq: PreCheckoutQuery):
    try:
        payload = pcq.invoice_payload
        # ⚖️ Penalty fine payment: fine_<penalty_id>
        if payload and payload.startswith("fine_"):
            try:
                pid = int(payload.split("_", 1)[1])
                pen = await get_penalty(pid)
            except Exception:
                pen = None
            if (pen and pen["status"] == "unpaid"
                    and int(pen["user_id"]) == pcq.from_user.id
                    and pcq.currency == "XTR"
                    and pcq.total_amount == int(pen["amount_stars"])):
                await pcq.answer(ok=True)
            else:
                await pcq.answer(ok=False, error_message="Jarima to'lov ma'lumotlari mos kelmadi.")
            return
        # 🚫 NoAds purchase: noads_30
        if payload == "noads_30":
            noads_cfg = await get_plan_config("noads")
            expected = int(noads_cfg.get("stars", 50)) if noads_cfg else 50
            if pcq.currency == "XTR" and pcq.total_amount == expected:
                await pcq.answer(ok=True)
            else:
                await pcq.answer(ok=False, error_message="NoAds to'lov ma'lumotlari mos kelmadi.")
            return
        # ⭐ Plan purchase: plan_<tier>
        if payload and payload.startswith("plan_"):
            tier = payload.split("_", 1)[1]
            cfg = await get_plan_config(tier)
            if not cfg or not cfg.get("enabled", True):
                await pcq.answer(ok=False, error_message="Bu tarif hozircha o'chirilgan.")
                return
            expected_stars = int(cfg.get("stars", 0))
            if (pcq.currency == "XTR"
                    and pcq.total_amount == expected_stars):
                if await can_buy_subscription(pcq.from_user.id):
                    await pcq.answer(ok=True)
                else:
                    await pcq.answer(ok=False, error_message="Sizda faol tarif mavjud.")
            else:
                await pcq.answer(ok=False, error_message="Tarif ma'lumotlari mos kelmadi.")
            return
        # 🪙 VenCoin bundle: vc_<key>
        if payload and payload.startswith("vc_"):
            bundle = VC_BUNDLES.get(payload.split("_", 1)[1])
            if bundle and pcq.currency == "XTR" and pcq.total_amount == int(bundle["stars"]):
                await pcq.answer(ok=True)
            else:
                await pcq.answer(ok=False, error_message="To'plam ma'lumotlari mos kelmadi.")
            return
        if not payload or not payload.startswith("stars_payment_"):
            await pcq.answer(ok=False, error_message="Xato to'lov ma'lumoti.")
            return
            
        parts = payload.split("_")
        
        # Handle promo code payments: stars_payment_promo_{uid}_{promo_id}
        if len(parts) == 4 and parts[1] == "promo":
            try:
                payload_uid = int(parts[2])
                promo_id = int(parts[3])
            except ValueError:
                await pcq.answer(ok=False, error_message="Xato ma'lumot.")
                return
            
            if pcq.from_user.id != payload_uid:
                await pcq.answer(ok=False, error_message="Foydalanuvchi mos kelmadi.")
                return
            
            if pcq.currency != "XTR":
                await pcq.answer(ok=False, error_message="Noto'g'ri valyuta.")
                return
            
            # Validate promo code and expected price
            if payload_uid in promo_input_states and isinstance(promo_input_states[payload_uid], dict):
                expected_price = promo_input_states[payload_uid]["price"]
                if pcq.total_amount != expected_price:
                    await pcq.answer(ok=False, error_message="Noto'g'ri to'lov miqdori.")
                    return
            else:
                await pcq.answer(ok=False, error_message="Promokod ma'lumotlari topilmadi.")
                return
            
            await pcq.answer(ok=True)
            return
        
        # Regular payment: stars_payment_{uid}
        if len(parts) != 3:
            await pcq.answer(ok=False, error_message="Xato to'lov formati.")
            return
            
        try:
            payload_uid = int(parts[2])
        except ValueError:
            await pcq.answer(ok=False, error_message="Xato foydalanuvchi identifikatori.")
            return
            
        if pcq.from_user.id != payload_uid:
            await pcq.answer(ok=False, error_message="Foydalanuvchi mos kelmadi.")
            return
            
        if pcq.currency != "XTR":
            await pcq.answer(ok=False, error_message="Noto'g'ri valyuta.")
            return
            
        if pcq.total_amount != 100:
            await pcq.answer(ok=False, error_message="Noto'g'ri to'lov miqdori.")
            return
            
        await pcq.answer(ok=True)
    except Exception as e:
        logger.error(f"PreCheckoutQuery xatosi: {e}")
        try:
            await pcq.answer(ok=False, error_message="Tizim xatoligi yuz berdi.")
        except:
            pass


@Client.on_message(filters.successful_payment & filters.private)
async def successful_payment_handler(client: Client, message: Message):
    sp = message.successful_payment
    user_id = message.from_user.id
    
    logger.info(f"Received successful_payment from user_id={user_id}, payload={sp.invoice_payload}")
    
    if sp.currency != "XTR":
        logger.warning(f"Payment validation failed for user {user_id}: currency is {sp.currency}, expected XTR")
        return
    
    payload = sp.invoice_payload

    # ⚖️ Penalty fine payment: fine_<penalty_id>
    if payload and payload.startswith("fine_"):
        try:
            pid = int(payload.split("_", 1)[1])
        except ValueError:
            return
        pen = await get_penalty(pid)
        if (pen and pen["status"] == "unpaid"
                and int(pen["user_id"]) == user_id
                and sp.total_amount == int(pen["amount_stars"])):
            paid_pen = await mark_penalty_paid(pid, method="stars")
            uid = int(paid_pen["user_id"])
            _ts = time.strftime("%d.%m.%Y %H:%M")
            try:
                await message.reply_text(
                    "✅ Jarima to'landi! Botdan qayta foydalanishingiz mumkin.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
            # Audit receipt to issuer + support group
            receipt = (
                "⚖️ **Jarima Stars orqali to'landi**\n\n"
                f"👤 {message.from_user.mention} `<code>{uid}</code>\n"
                f"💰 {paid_pen['amount_stars']} ⭐ · Jarima #{pid}\n"
                f"🧾 Charge: `{sp.telegram_payment_charge_id}`\n"
                f"🕒 `{_ts}`"
            )
            try:
                if paid_pen.get("issued_by_id"):
                    await client.send_message(int(paid_pen["issued_by_id"]), receipt, parse_mode=ParseMode.HTML)
            except Exception:
                pass
            try:
                from database import get_system_stat
                gid = await get_system_stat("support_group_id")
                if gid:
                    await client.send_message(int(gid), receipt, parse_mode=ParseMode.HTML)
            except Exception:
                pass
        return

    # 🚫 NoAds purchase: noads_30
    if payload == "noads_30":
        noads_cfg = await get_plan_config("noads")
        expected_stars = int(noads_cfg.get("stars", 50)) if noads_cfg else 50
        if sp.total_amount != expected_stars:
            logger.warning(f"noads payment validation failed for {user_id}")
            return
        until = await grant_noads(user_id, 30)
        exp_s = time.strftime("%d.%m.%Y", time.localtime(int(until))) if until else "—"
        # Restore original bio via userbot session
        try:
            state = await get_bio_state(user_id)
            if state["bio_ad_active"] and state["original_bio"]:
                from session_manager import get_user_client, has_active_sessions
                if has_active_sessions(user_id):
                    uc = await get_user_client(user_id)
                    await uc.update_profile(bio=state["original_bio"])
                    from database import set_bio_ad_active, reset_bio_tamper
                    await set_bio_ad_active(user_id, False)
                    await reset_bio_tamper(user_id)
        except Exception as e:
            logger.warning(f"noads bio restore failed for {user_id}: {e}")
        try:
            await message.reply_text(
                f"✅ **NoAds faollashtirildi!**\n\n"
                f"📅 Gacha: {exp_s}\n"
                f"🚫 30 kun davomida reklama bio'si va VentoTag reklamasi ko'rsatilmaydi.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        try:
            from database import get_system_stat
            gid = await get_system_stat("support_group_id")
            if gid:
                await client.send_message(int(gid),
                    f"🚫 **NoAds sotildi**\n\n"
                    f"👤 {message.from_user.mention} `<code>{user_id}</code>\n"
                    f"💰 {expected_stars} ⭐ · 30 kun\n"
                    f"🧾 `{sp.telegram_payment_charge_id}`\n"
                    f"🕒 `{time.strftime('%d.%m.%Y %H:%M')}`",
                    parse_mode=ParseMode.HTML)
        except Exception:
            pass
        return

    # ⭐ Subscription plan purchase: plan_<tier>
    if payload and payload.startswith("plan_"):
        tier = payload.split("_", 1)[1]
        cfg = await get_plan_config(tier)
        if not cfg or not cfg.get("enabled", True):
            logger.warning(f"plan payment validation failed for {user_id}: {payload} (disabled)")
            return
        expected_stars = int(cfg.get("stars", 0))
        if sp.total_amount != expected_stars:
            logger.warning(f"plan payment validation failed for {user_id}: {payload}")
            return
        name = cfg.get("name", tier.title())
        days_label = cfg.get("days_label", "")
        vc_bonus = int(cfg.get("vc_bonus", 0))
        mult = int(cfg.get("mult", 1))
        expiry, _ = await grant_plan(user_id, tier)
        exp_s = time.strftime("%d.%m.%Y", time.localtime(int(expiry))) if expiry else "—"
        try:
            await message.reply_text(
                f"✅ **{name} tarifi faollashtirildi!**\n\n"
                f"📅 Gacha: {exp_s}\n"
                f"🪙 Bonus: +{vc_bonus} VenCoin\n"
                f"🔥 Streak multiplikatori: {mult}x",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        try:
            from database import get_system_stat
            gid = await get_system_stat("support_group_id")
            if gid:
                await client.send_message(int(gid),
                    f"⭐ **Obuna sotildi: {name}**\n\n"
                    f"👤 {message.from_user.mention} `<code>{user_id}</code>\n"
                    f"💰 {expected_stars} ⭐ · {days_label}\n"
                    f"🪙 +{vc_bonus} VenCoin bonus\n"
                    f"🧾 `{sp.telegram_payment_charge_id}`\n"
                    f"🕒 `{time.strftime('%d.%m.%Y %H:%M')}`",
                    parse_mode=ParseMode.HTML)
        except Exception:
            pass
        return

    # 🪙 VenCoin bundle purchase: vc_<key>
    if payload and payload.startswith("vc_"):
        bundle = VC_BUNDLES.get(payload.split("_", 1)[1])
        if not bundle or sp.total_amount != int(bundle["stars"]):
            logger.warning(f"vc payment validation failed for {user_id}: {payload}")
            return
        charge_id = sp.telegram_payment_charge_id
        if charge_id and await is_stars_charge_processed(charge_id):
            logger.info(f"Duplicate vc payment {charge_id} for user {user_id} — skipping credit")
            try:
                await message.reply_text("✅ Bu to'lov allaqachon qayd etilgan.")
            except Exception:
                pass
            return
        await buy_vc_bundle(user_id, payload.split("_", 1)[1])
        if charge_id:
            await mark_stars_charge_processed(charge_id, user_id, payload)
        try:
            await message.reply_text(
                f"✅ <b>{bundle['vc']} VenCoin balansingizga qo'shildi!</b>\n💰 Balansni 🪙 VenCoin menyusida ko'ring.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        try:
            from database import get_system_stat
            gid = await get_system_stat("support_group_id")
            if gid:
                await client.send_message(int(gid),
                    f"🪙 **VenCoin sotildi: {bundle['vc']}**\n\n"
                    f"👤 {message.from_user.mention} `<code>{user_id}</code>\n"
                    f"💰 {bundle['stars']} ⭐\n"
                    f"🧾 `{sp.telegram_payment_charge_id}`\n"
                    f"🕒 `{time.strftime('%d.%m.%Y %H:%M')}`",
                    parse_mode=ParseMode.HTML)
        except Exception:
            pass
        return

    if not payload or not payload.startswith("stars_payment_"):
        logger.warning(f"Payment validation failed for user {user_id}: invalid payload {payload}")
        return
    
    parts = payload.split("_")
    
    # Handle promo code payments
    promo_id = None
    if len(parts) == 4 and parts[1] == "promo":
        try:
            payload_uid = int(parts[2])
            promo_id = int(parts[3])
        except ValueError:
            logger.warning(f"Payment validation failed for user {user_id}: invalid payload format {payload}")
            return
        
        # Validate price from promo state
        if user_id in promo_input_states and isinstance(promo_input_states[user_id], dict):
            expected_price = promo_input_states[user_id]["price"]
            if sp.total_amount != expected_price:
                logger.warning(f"Payment validation failed for user {user_id}: amount mismatch")
                return
        else:
            logger.warning(f"Payment validation failed for user {user_id}: promo state not found")
            return
    else:
        # Regular payment validation
        if len(parts) != 3:
            logger.warning(f"Payment validation failed for user {user_id}: invalid payload format {payload}")
            return
        
        try:
            payload_uid = int(parts[2])
        except ValueError:
            logger.warning(f"Payment validation failed for user {user_id}: invalid user ID in payload {payload}")
            return
        
        if sp.total_amount != 100:
            logger.warning(f"Payment validation failed for user {user_id}: amount is {sp.total_amount}, expected 100")
            return
    
    if payload_uid != user_id:
        logger.warning(f"Payment validation failed for user {user_id}: user ID {user_id} does not match payload user ID {payload_uid}")
        return
        
    charge_id = sp.telegram_payment_charge_id
    if not charge_id:
        logger.warning(f"Payment validation failed for user {user_id}: charge_id is missing")
        return
    
    # Record promo code usage if applicable
    if promo_id:
        try:
            await use_promo_code(promo_id, user_id)
            logger.info(f"Promo code {promo_id} used by user {user_id}")
            # Clear promo state
            promo_input_states.pop(user_id, None)
        except Exception as e:
            logger.error(f"Failed to record promo code usage: {e}")
        
    from database import (
        record_payment,
        is_payment_granted,
        grant_subscription,
        mark_payment_granted
    )
    from database_adapter import LoginDatabaseAdapter
    
    is_new = await record_payment(
        payment_id=charge_id,
        user_id=user_id,
        amount=sp.total_amount,
        currency=sp.currency,
        invoice_payload=sp.invoice_payload
    )
    
    if not is_new:
        logger.info(f"Duplicate payment received for charge_id {charge_id}. Skipping.")
        if await is_payment_granted(charge_id):
            await message.reply_text("✅ To'lovingiz qabul qilingan va obuna allaqachon faollashtirilgan.")
        else:
            await message.reply_text("✅ Bu to'lov allaqachon qayd etilgan. Admin tasdiqlashini kuting.")
        return

    logger.info(f"Payment {charge_id} recorded as PENDING admin approval for user {user_id}.")

    check_kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Tasdiqlashni tekshirish", callback_data="check_login_approval")]
    ])
    await message.reply_text(
        "✅ **To'lovingiz qabul qilindi!**\n\n"
        "🔒 Xavfsizlik tekshiruvi uchun to'lov admin tasdiqlashidan o'tishi kerak.\n"
        "Tasdiqlangach sizga xabar yuboramiz.",
        reply_markup=check_kb
    )

    uname = f"@{message.from_user.username}" if message.from_user.username else "yo'q"

    referrer_line = ""
    try:
        from database import get_referrer, _get_user_display
        referrer_id = await get_referrer(user_id)
        if referrer_id:
            r_username, r_first_name = await _get_user_display(referrer_id)
            r_label = f"@{r_username}" if r_username else (r_first_name or str(referrer_id))
            referrer_line = f"👥 Taklif qilgan: {r_label} ([`{referrer_id}`])\n"
    except Exception as e:
        logger.warning(f"Failed to resolve referrer for payment card {user_id}: {e}")

    admin_kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Tasdiqlash", callback_data=f"payok_{user_id}"),
            InlineKeyboardButton("❌ Rad etish (refund)", callback_data=f"payno_{user_id}"),
        ]
    ])
    admin_text = (
        "💰 **Yangi to'lov — tasdiqlash kutilmoqda!**\n\n"
        f"Foydalanuvchi: {message.from_user.mention} ([`{user_id}`])\n"
        f"Username: {uname}\n"
        f"{referrer_line}"
        f"Miqdor: **{sp.total_amount} {sp.currency}**\n"
        f"Tranzaksiya ID: `{charge_id}`\n\n"
        "✅ Tasdiqlangach 30 kunlik obuna faollashadi.\n"
        "❌ Rad etilsa to'lov avtomatik qaytariladi (refund)."
    )

    for admin_id in [SUPER_ADMIN_ID, SECOND_ADMIN_ID]:
        if not admin_id:
            continue
        try:
            await client.send_message(admin_id, admin_text, reply_markup=admin_kb)
        except Exception as e:
            logger.error(f"Failed to notify admin {admin_id} about pending payment: {e}")


def _payment_admin_filter(_, __, query):
    from config import is_admin
    return bool(query and query.from_user and is_admin(query.from_user.id))


_payment_admin_cb_filter = filters.create(_payment_admin_filter)


@Client.on_callback_query(filters.regex(r"^payok_(\d+)$") & _payment_admin_cb_filter)
async def payment_approve_callback(client: Client, cq: CallbackQuery):
    import time as _time
    from config import can_manage_users
    from database import get_latest_pending_payment, claim_pending_payment, grant_subscription, get_db_connection
    from database_adapter import LoginDatabaseAdapter

    admin_id = cq.from_user.id
    if not await can_manage_users(admin_id):
        await cq.answer("❌ Sizda foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    target_id = int(cq.matches[0].group(1))
    payment = await get_latest_pending_payment(target_id)
    if not payment:
        await cq.answer("❌ Tasdiqlanmagan to'lov topilmadi.", show_alert=True)
        return

    payment_id = payment["payment_id"]
    new_expiry = int(_time.time()) + 30 * 86400
    if not await claim_pending_payment(payment_id, "granted", new_expiry):
        await cq.answer("❌ Bu to'lov allaqachon ko'rib chiqilgan.", show_alert=True)
        return

    try:
        await grant_subscription(target_id, days=30)
    except Exception as e:
        logger.error(f"Failed to grant subscription after approval for {target_id}: {e}")
        try:
            async with get_db_connection() as db:
                await db.execute(
                    "UPDATE payments SET grant_status = 'pending', granted_expiry = 0, granted_at = 0 WHERE payment_id = ?",
                    (payment_id,)
                )
                await db.commit()
        except Exception as e2:
            logger.error(f"Failed to revert payment claim {payment_id}: {e2}")
        await cq.answer("❌ Obunani faollashtirishda xatolik. Qaytadan urinib ko'ring.", show_alert=True)
        return

    try:
        await LoginDatabaseAdapter.set_user_active_status(target_id, True)
    except Exception as e:
        logger.error(f"Failed to set active status for {target_id}: {e}")

    try:
        from login_system.login_handlers import login_service
        from config import user_states
        session = await login_service.state_manager.get_session(target_id)
        if session:
            await login_service.approve_login(target_id)
        user_states.pop(target_id, None)
        logger.info(f"Payment approval completed login state for user {target_id}.")
    except Exception as e:
        logger.error(f"Failed to auto-complete login state for user {target_id}: {e}")

    try:
        from feature_flags import is_referral_enabled
        from database import get_referrer, apply_referral_bonus, REFERRAL_BONUS_PAYMENT_DAYS
        if not await is_referral_enabled():
            return
        referrer_id = await get_referrer(target_id)
        if referrer_id and await apply_referral_bonus(referrer_id, REFERRAL_BONUS_PAYMENT_DAYS):
            try:
                await client.send_message(
                    referrer_id,
                    f"💰 **Taklif bonusi!**\n\n"
                    f"Siz taklif qilgan foydalanuvchi obuna sotib oldi.\n"
                    f"🎁 Sizga +{REFERRAL_BONUS_PAYMENT_DAYS} kun obuna qo'shildi!",
                )
            except Exception:
                pass
    except Exception as e:
        logger.error(f"Referral payment bonus failed for {target_id}: {e}")

    try:
        await cq.message.edit_text(
            f"{cq.message.text}\n\n✅ **Tasdiqlandi!** `{target_id}` uchun 30 kunlik obuna faollashtildi."
        )
    except Exception:
        pass

    try:
        from plugins.menu import get_main_keyboard
        await client.send_message(
            target_id,
            "🎉 **To'lovingiz tasdiqlandi!** Sizga **30 kunlik** obuna berildi.\n\nVento Botga xush kelibsiz!",
        )
        kb_reply = await get_main_keyboard(target_id)
        await client.send_message(target_id, "🏠 **Bosh menyu**", reply_markup=kb_reply)
    except Exception as e:
        logger.error(f"Failed to notify user {target_id} about payment approval: {e}")

    await cq.answer("Tasdiqlandi!")


@Client.on_callback_query(filters.regex(r"^payno_(\d+)$") & _payment_admin_cb_filter)
async def payment_reject_callback(client: Client, cq: CallbackQuery):
    from config import can_manage_users
    from database import get_latest_pending_payment, claim_pending_payment

    admin_id = cq.from_user.id
    if not await can_manage_users(admin_id):
        await cq.answer("❌ Sizda foydalanuvchilarni boshqarish huquqi yo'q!", show_alert=True)
        return

    target_id = int(cq.matches[0].group(1))
    payment = await get_latest_pending_payment(target_id)
    if not payment:
        await cq.answer("❌ Tasdiqlanmagan to'lov topilmadi.", show_alert=True)
        return

    payment_id = payment["payment_id"]
    if not await claim_pending_payment(payment_id, "rejected"):
        await cq.answer("❌ Bu to'lov allaqachon ko'rib chiqilgan.", show_alert=True)
        return

    try:
        await client.refund_star_payment(target_id, payment_id)
        refund_note = "💰 To'lov foydalanuvchiga qaytarildi (refund)."
    except Exception as e:
        logger.error(f"Refund failed for payment {payment_id} user {target_id}: {e}")
        refund_note = (
            "⚠️ Refund avtomatik amalga oshmadi.\n"
            f"Qo'lda qaytarish uchun charge ID: `{payment_id}`\n"
            f"(User ID: `{target_id}`)"
        )

    try:
        await cq.message.edit_text(f"{cq.message.text}\n\n❌ **Rad etildi!**\n{refund_note}")
    except Exception:
        pass

    try:
        await client.send_message(
            target_id,
            "❌ Afsuski, to'lovingiz xavfsizlik tekshiruvidan o'tmadi va yulduzlar akkauntingizga qaytarildi.\n\n"
            "Savollar bo'lsa, admin bilan bog'lanish tugmasidan yozing.",
        )
    except Exception:
        pass

    await cq.answer("Rad etildi!")
