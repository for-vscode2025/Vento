import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import get_current_user
import botdb
from botdb import bot_db
from database import fmt_vc, _vc_round

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/settings")
async def transfer_settings(user: dict = Depends(get_current_user)):
    settings = await bot_db.get_vc_transfer_settings()
    is_vip = await botdb.is_admin(user["id"])
    return {
        "fee_percent": settings["fee_percent"],
        "min_amount": settings["min_amount"],
        "is_vip": is_vip,
        "effective_fee_percent": 0.0 if is_vip else settings["fee_percent"],
    }


class TransferRequest(BaseModel):
    receiver: str
    amount: float = Field(gt=0, le=1000000)


@router.post("/transfer")
async def transfer_vencoin(req: TransferRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]
    amount = _vc_round(req.amount)

    receiver = await botdb.resolve_receiver(req.receiver)
    if not receiver:
        raise HTTPException(status_code=400, detail="Foydalanuvchi topilmadi. @username yoki user_id kiriting.")

    ok, err = await botdb.check_receiver_allowed(uid, receiver)
    if not ok:
        raise HTTPException(status_code=400, detail=err)

    settings = await bot_db.get_vc_transfer_settings()
    fee_pct = settings["fee_percent"]
    min_amt = settings["min_amount"]

    if amount < min_amt:
        raise HTTPException(
            status_code=400,
            detail=f"Minimal o'tkazma miqdori: {fmt_vc(min_amt)} 🪙 (siz kiritdingiz: {fmt_vc(amount)})"
        )

    is_vip = await botdb.is_admin(uid)
    effective_fee_pct = 0.0 if is_vip else fee_pct
    fee_vc = _vc_round(amount * effective_fee_pct / 100.0)
    net_vc = _vc_round(amount - fee_vc)
    if net_vc < 0.01:
        net_vc = 0.01
        fee_vc = _vc_round(amount - net_vc)

    p = await bot_db.get_vencoin_profile(uid)
    if _vc_round(p["vencoin"]) < amount:
        raise HTTPException(
            status_code=400,
            detail=f"Balans yetarli emas! Kerak: {fmt_vc(amount)} 🪙"
        )

    # Delivery FIRST (mirror bot logic)
    delivered = await botdb.tg_send_message(
        receiver,
        f"🪙 <b>Sizga VenCoin keldi!</b>\n\n"
        f"+{fmt_vc(net_vc)} 🪙\n\n"
        f"<i>Yuborildi: {fmt_vc(amount)} 🪙 | Komissiya ({fmt_vc(fee_pct)}%): {fmt_vc(fee_vc)} 🪙</i>"
    )
    if not delivered:
        raise HTTPException(status_code=502, detail="Xabar yuborib bo'lmadi (foydalanuvchi botni bloklagan). Mablag' yechilmagan.")

    ok, sender_bal, recv_bal, fee_vc_db, net_vc_db = await bot_db.transfer_vencoin(
        uid, receiver, amount, effective_fee_pct
    )
    if not ok:
        raise HTTPException(status_code=400, detail="Transfer muvaffaqiyatsiz — balans yetarli emas!")

    await botdb.send_support_log(
        "transfer",
        f"🪙 `{uid}` → `{receiver}`: <b>{fmt_vc(amount)}</b> VenCoin (komissiya {fmt_vc(fee_vc)} 🪙 🏦)"
    )

    return {
        "status": "ok",
        "amount": amount,
        "fee_vc": fee_vc,
        "net_vc": net_vc,
        "fee_percent": fee_pct,
        "min_amount": min_amt,
        "receiver": receiver,
        "sender_balance": sender_bal,
        "receiver_balance": recv_bal,
    }
