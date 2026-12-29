import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from auth import get_current_user
import botdb
from botdb import bot_db
from database import fmt_vc, _vc_round

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/catalog")
async def gift_catalog(user: dict = Depends(get_current_user)):
    try:
        return {"gifts": await bot_db.get_gift_catalog()}
    except Exception as e:
        logger.warning(f"gift catalog failed: {e}")
        raise HTTPException(status_code=500, detail="Katalog yuklanmadi")


@router.get("/my")
async def my_gifts(user: dict = Depends(get_current_user)):
    uid = user["id"]
    try:
        received = await bot_db.get_user_gifts_received(uid, 50)
        pct = await bot_db.get_gift_convert_percent()
        for g in received:
            if g.get("status") == "active":
                g["convert_percent"] = pct
                g["converted_preview"] = _vc_round(g.get("price_vc", 0) * pct / 100.0)
        return {"received": received, "convert_percent": pct}
    except Exception as e:
        logger.warning(f"my gifts failed: {e}")
        raise HTTPException(status_code=500, detail="Sovg'alar yuklanmadi")


class GiftSendRequest(BaseModel):
    receiver: str
    gift_id: int
    message: Optional[str] = None


@router.post("/send")
async def send_gift(req: GiftSendRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]

    receiver = await botdb.resolve_receiver(req.receiver)
    if not receiver:
        raise HTTPException(status_code=400, detail="Foydalanuvchi topilmadi. @username yoki user_id kiriting.")

    ok, err = await botdb.check_receiver_allowed(uid, receiver)
    if not ok:
        raise HTTPException(status_code=400, detail=err)

    gift = await bot_db.get_gift(req.gift_id)
    if not gift:
        raise HTTPException(status_code=404, detail="Sovg'a topilmadi")

    price_vc = _vc_round(gift["price"])
    p = await bot_db.get_vencoin_profile(uid)
    if _vc_round(p["vencoin"]) < price_vc:
        raise HTTPException(status_code=400, detail=f"Balans yetarli emas! Kerak: {fmt_vc(price_vc)} 🪙")

    # Delivery FIRST (mirror bot logic): notify receiver, then charge
    sender_name = user.get("first_name") or str(uid)
    greet = (req.message or "").strip()[:500] or f"{gift['emoji']} {gift['name']}!"
    convert_pct = await bot_db.get_gift_convert_percent()
    converted_preview = _vc_round(price_vc * convert_pct / 100.0)
    receiver_text = (
        f"🎁 <b>Sizga sovg'a!</b>\n\n"
        f"{gift['emoji']} <b>{gift['name']}</b> — {sender_name} sizga yubordi!\n\n"
        f"✉️ <i>{greet}</i>\n\n"
        f"💡 Bu sovg'ani <b>{fmt_vc(converted_preview)} 🪙 VenCoin</b>'ga aylantirishingiz mumkin!"
    )
    delivered = await botdb.tg_send_message(receiver, receiver_text)
    if not delivered:
        raise HTTPException(status_code=502, detail="Xabar yuborib bo'lmadi (foydalanuvchi botni bloklagan). Mablag' yechilmagan.")

    new_balance = await bot_db.spend_vencoin(uid, price_vc)
    if new_balance is None:
        raise HTTPException(status_code=400, detail=f"Balans yetarli emas! Kerak: {fmt_vc(price_vc)} VenCoin")

    gift_record_id = None
    try:
        gift_record_id = await bot_db.save_user_gift(
            uid, receiver, gift["id"], greet,
            gift_key=str(gift["id"]), gift_name=gift["name"], gift_emoji=gift["emoji"],
            price_vc=price_vc, is_anonymous=0
        )
    except Exception as e:
        logger.warning(f"save_user_gift failed: {e}")

    # Notify receiver with convert button via Bot API
    if gift_record_id:
        convert_kb = {
            "inline_keyboard": [[
                {"text": f"🪙 VenCoin'ga aylantirish (+{fmt_vc(converted_preview)} 🪙)",
                 "callback_data": f"vc_gift_convert_{gift_record_id}"},
            ], [
                {"text": "🎁 Sovg'alarim", "callback_data": "vc_my_gifts"},
            ]]
        }
        try:
            await botdb.tg_send_message(
                receiver,
                f"💡 Bu sovg'ani **{fmt_vc(converted_preview)} 🪙 VenCoin**'ga aylantirishingiz mumkin!",
                reply_markup=convert_kb
            )
        except Exception as e:
            logger.debug(f"Gift convert notify failed ({receiver}): {e}")

    await botdb.send_support_log(
        "transfer",
        f"🎁 {sender_name} (`{uid}`) → `{receiver}`\n"
        f"Sovg'a: {gift['emoji']} {gift['name']} ({fmt_vc(price_vc)} 🪙)\n"
        f"Xabar: {greet[:200]}"
    )

    return {
        "status": "ok",
        "gift": gift,
        "receiver": receiver,
        "new_balance": new_balance,
        "gift_record_id": gift_record_id,
        "converted_preview": converted_preview,
    }


class GiftConvertRequest(BaseModel):
    gift_id: int


@router.post("/convert")
async def convert_gift(req: GiftConvertRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]
    ok, converted, err = await bot_db.convert_gift_to_vencoin(req.gift_id, uid)
    if not ok:
        raise HTTPException(status_code=400, detail=err)
    p = await bot_db.get_vencoin_profile(uid)
    return {
        "status": "ok",
        "converted_vc": converted,
        "new_balance": p["vencoin"],
    }
