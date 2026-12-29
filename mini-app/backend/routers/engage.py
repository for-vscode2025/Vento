import logging
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from auth import get_current_user
import botdb
from botdb import bot_db, BOT_TOKEN

logger = logging.getLogger(__name__)
promo_router = APIRouter()
quests_router = APIRouter()

TZ = timezone(timedelta(hours=5))


class PromoRedeemRequest(BaseModel):
    code: str = Field(min_length=1, max_length=32)


@promo_router.post("/redeem")
async def redeem_promo(req: PromoRedeemRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]
    ok, res = await bot_db.redeem_vc_promo(req.code, uid)
    if not ok:
        detail = {
            "already": "Bu promokodni allaqachon ishlatgansiz!",
            "invalid": "Promokod yaroqsiz, muddati o'tgan yoki limit tugagan.",
        }.get(res, "Xatolik yuz berdi.")
        raise HTTPException(status_code=400, detail=detail)
    p = await bot_db.get_vencoin_profile(uid)
    await botdb.send_support_log(
        "system", f"🎟 User `{uid}` promokod ishlatdi: `{req.code.strip().upper()}` (+{res} 🪙)"
    )
    return {"status": "ok", "reward": res, "balance": p["vencoin"]}


async def _tg_chat_member_status(chat: str, user_id: int):
    """Bot API getChatMember — works when the bot is a member/admin of the chat."""
    if not BOT_TOKEN:
        return None
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(
                f"https://api.telegram.org/bot{BOT_TOKEN}/getChatMember",
                params={"chat_id": chat, "user_id": int(user_id)},
            )
            if r.status_code != 200:
                return None
            return ((r.json().get("result") or {}).get("status") or "").lower()
    except Exception as e:
        logger.debug(f"getChatMember failed: {e}")
        return None


async def _quest_status_for(user: dict, quest: dict) -> bool:
    uid = user["id"]
    qtype = quest.get("quest_type")
    tv = str(quest.get("target_value") or "").strip()
    try:
        if qtype == "channel":
            if not tv:
                return False
            status = await _tg_chat_member_status(tv, uid)
            return status in ("member", "administrator", "creator")
        if qtype == "gift":
            need = int(tv) if tv.isdigit() and int(tv) > 0 else 1
            day_start = int(datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            return await bot_db.count_user_gifts_today(uid, day_start) >= need
        if qtype == "utag":
            need = int(tv) if tv.isdigit() and int(tv) > 0 else 1
            p = await bot_db.get_vencoin_profile(uid)
            return int(p.get("daily_utag_count", 0)) >= need
    except Exception as e:
        logger.warning(f"quest status failed ({qtype}): {e}")
    return False


@quests_router.get("")
async def list_quests(user: dict = Depends(get_current_user)):
    uid = user["id"]
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    quests = await bot_db.list_quests(active_only=True)
    out = []
    for q in quests:
        cdate = "once" if q["quest_type"] == "channel" else today
        done = await bot_db.is_quest_done(q["id"], uid, cdate)
        status_ok = await _quest_status_for(user, q) if not done else False
        out.append({
            **q,
            "completed": done,
            "eligible": status_ok,
            "completed_date": cdate,
        })
    return {"quests": out}


class QuestClaimRequest(BaseModel):
    quest_id: int = Field(ge=1)


@quests_router.post("/claim")
async def claim_quest(req: QuestClaimRequest, user: dict = Depends(get_current_user)):
    uid = user["id"]
    quests = await bot_db.list_quests(active_only=True)
    quest = next((q for q in quests if q["id"] == req.quest_id), None)
    if not quest:
        raise HTTPException(status_code=404, detail="Vazifa topilmadi.")
    cdate = "once" if quest["quest_type"] == "channel" else datetime.now(TZ).strftime("%Y-%m-%d")
    if await bot_db.is_quest_done(req.quest_id, uid, cdate):
        raise HTTPException(status_code=400, detail="Bu vazifa allaqachon bajarilgan!")
    if not await _quest_status_for(user, quest):
        raise HTTPException(status_code=400, detail="Shart hali bajarilmagan. Avval vazifani bajaring!")
    done = await bot_db.complete_quest(req.quest_id, uid, cdate)
    if not done:
        raise HTTPException(status_code=400, detail="Bu vazifa allaqachon bajarilgan!")
    reward = int(quest["reward"])
    p = await bot_db.add_vencoin(uid, reward)
    await botdb.send_support_log(
        "system", f"🎯 User `{uid}` vazifani bajardi: **{quest['title']}** (+{reward} 🪙)"
    )
    return {"status": "ok", "reward": reward, "balance": p["vencoin"], "quest": quest["title"]}
