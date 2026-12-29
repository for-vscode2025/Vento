import os
from fastapi import APIRouter, Depends, HTTPException
from auth import get_current_user
from db import get_pool
from sub_status import build_sub_status
import botdb
import httpx

router = APIRouter()

# Mirror of Vento/database.py plan catalogs (keep in sync)
SUBSCRIPTION_PLANS = {
    "plus":  {"key": "plus",  "name": "Plus",  "days_label": "1 oylik",  "days": 30,  "stars": 100, "vc_bonus": 70,  "mult": 1},
    "pro":   {"key": "pro",   "name": "Pro",   "days_label": "3 oylik",  "days": 90,  "stars": 250, "vc_bonus": 250, "mult": 2},
    "max":   {"key": "max",   "name": "Max",   "days_label": "6 oylik",  "days": 180, "stars": 500, "vc_bonus": 450, "mult": 3},
    "ultra": {"key": "ultra", "name": "Ultra", "days_label": "1 yillik", "days": 365, "stars": 900, "vc_bonus": 800, "mult": 5},
}

VC_BUNDLES = {
    "50":   {"vc": 50,   "bonus": 0,   "stars": 40,  "label": "50 VenCoin"},
    "165":  {"vc": 165,  "bonus": 15,  "stars": 110, "label": "165 VenCoin (150+15 bonus)"},
    "575":  {"vc": 575,  "bonus": 75,  "stars": 350, "label": "575 VenCoin (500+75 bonus)"},
    "1800": {"vc": 1800, "bonus": 300, "stars": 950, "label": "1800 VenCoin (1500+300 bonus)"},
}


async def _user_plan_tier(pool, uid: int) -> str:
    try:
        row = await pool.fetchrow("SELECT plan_tier FROM users WHERE user_id = $1", uid)
        return (row["plan_tier"] or "none") if row else "none"
    except Exception:
        return "none"


async def _create_xtr_invoice(uid: int, title: str, description: str, payload: str, label: str, amount: int) -> str:
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise HTTPException(status_code=500, detail="BOT_TOKEN environment o'rnatilmagan!")
    url = f"https://api.telegram.org/bot{token}/createInvoiceLink"
    body = {
        "title": title,
        "description": description,
        "payload": payload,
        "provider_token": "",
        "currency": "XTR",
        "prices": [{"label": label, "amount": int(amount)}],
    }
    async with httpx.AsyncClient() as client:
        resp = await client.post(url, json=body, timeout=10)
        res = resp.json()
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=f"Telegram API xatosi: {res.get('description')}")
        return res["result"]


@router.get("/")
async def get_subscription(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()

    row = await pool.fetchrow(
        "SELECT expiry_date FROM users WHERE user_id = $1", uid
    )

    free = await pool.fetchrow(
        "SELECT user_id FROM free_users WHERE user_id = $1", uid
    )

    payments = await pool.fetch(
        """SELECT payment_id, amount, currency, status, created_at, granted_expiry
           FROM payments WHERE user_id = $1 ORDER BY created_at DESC LIMIT 10""",
        uid
    )
    payments = [dict(r) for r in payments]

    expiry = (row["expiry_date"] if row else 0) or 0
    is_admin_flag = await botdb.is_admin(uid)
    sub = build_sub_status(expiry, bool(free), is_admin=is_admin_flag)
    try:
        sub["has_session"] = await botdb.user_has_session(uid)
    except Exception:
        sub["has_session"] = False
    sub["payment_history"] = payments
    return sub


@router.get("/history")
async def get_payment_history(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()

    payments = await pool.fetch(
        """SELECT payment_id, amount, currency, status, grant_status,
                  created_at, granted_at, granted_expiry
           FROM payments WHERE user_id = $1 ORDER BY created_at DESC""",
        uid
    )

    return {"payments": [dict(r) for r in payments]}


@router.get("/plans")
async def get_plans(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()
    row = await pool.fetchrow("SELECT expiry_date FROM users WHERE user_id = $1", uid)
    expiry = int((row["expiry_date"] if row else 0) or 0)
    import time as _t
    tier = await _user_plan_tier(pool, uid)
    is_admin_flag = await botdb.is_admin(uid)
    active_paid = (tier != "none" and expiry > int(_t.time()))
    can_buy = (not is_admin_flag) and (tier != "vip") and (not active_paid)
    return {
        "plans": [{**p, "key": k} for k, p in SUBSCRIPTION_PLANS.items()],
        "vc_bundles": [{**b, "key": k} for k, b in VC_BUNDLES.items()],
        "plan_tier": tier,
        "can_buy": can_buy,
        "active_plan": SUBSCRIPTION_PLANS.get(tier) if tier in SUBSCRIPTION_PLANS else None,
    }


@router.post("/create-invoice")
async def create_invoice_typed(body: dict, user: dict = Depends(get_current_user)):
    uid = user["id"]
    kind = str(body.get("type", ""))
    key = str(body.get("key", ""))

    if kind == "plan":
        plan = SUBSCRIPTION_PLANS.get(key)
        if not plan:
            raise HTTPException(status_code=400, detail="Noma'lum tarif")
        pool = await get_pool()
        row = await pool.fetchrow("SELECT expiry_date FROM users WHERE user_id = $1", uid)
        expiry = int((row["expiry_date"] if row else 0) or 0)
        tier = await _user_plan_tier(pool, uid)
        import time as _t
        if await botdb.is_admin(uid) or tier == "vip" or (tier != "none" and expiry > int(_t.time())):
            raise HTTPException(status_code=400, detail="Sizda faol tarif mavjud — muddati tugagach yangilaysiz.")
        link = await _create_xtr_invoice(
            uid,
            f"⭐️ {plan['name']} — {plan['days_label']}",
            f"{plan['days_label']} obuna · +{plan['vc_bonus']} VenCoin bonus · streak x{plan['mult']}",
            f"plan_{key}", f"⭐️ {plan['name']}", plan["stars"],
        )
        return {"invoice_link": link}

    if kind == "vc":
        bundle = VC_BUNDLES.get(key)
        if not bundle:
            raise HTTPException(status_code=400, detail="Noma'lum to'plam")
        link = await _create_xtr_invoice(
            uid,
            f"🪙 {bundle['label']}",
            f"{bundle['vc']} VenCoin balansingizga qo'shiladi.",
            f"vc_{key}", f"🪙 {bundle['vc']} VenCoin", bundle["stars"],
        )
        return {"invoice_link": link}

    raise HTTPException(status_code=400, detail="Noto'g'ri to'lov turi")


@router.post("/pay")
async def create_invoice(user: dict = Depends(get_current_user)):
    uid = user["id"]
    pool = await get_pool()

    row = await pool.fetchrow(
        "SELECT expiry_date FROM users WHERE user_id = $1", uid
    )
    free = await pool.fetchrow(
        "SELECT user_id FROM free_users WHERE user_id = $1", uid
    )
    sub = build_sub_status(
        (row["expiry_date"] if row else 0) or 0, bool(free),
        is_admin=await botdb.is_admin(uid),
    )
    if not sub["can_purchase"]:
        raise HTTPException(
            status_code=400,
            detail="Obuna allaqachon faol. Tugagach qayta sotib olish mumkin.",
        )

    token = os.getenv("BOT_TOKEN")
    if not token:
        raise HTTPException(status_code=500, detail="BOT_TOKEN environment o'rnatilmagan!")

    url = f"https://api.telegram.org/bot{token}/createInvoiceLink"
    payload = {
        "title": "⭐️ Vento Obuna",
        "description": "Vento botidan 30 kun to'liq foydalanish uchun 100 Telegram Stars to'lang.",
        "payload": f"stars_payment_{uid}",
        "provider_token": "",
        "currency": "XTR",
        "prices": [{"label": "⭐️ Obuna", "amount": 100}]
    }

    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(url, json=payload, timeout=10)
            res = resp.json()
            if not res.get("ok"):
                raise HTTPException(status_code=400, detail=f"Telegram API xatosi: {res.get('description')}")
            return {"invoice_link": res["result"]}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Faktura yaratishda xatolik: {str(e)}")
