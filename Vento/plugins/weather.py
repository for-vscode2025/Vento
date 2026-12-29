"""🌤 Ob-havo — free Open-Meteo weather forecast (no API key)."""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

import aiohttp
from pyrogram import Client, filters, ContinuePropagation
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)
from pyrogram.enums import ParseMode

import database as db
from config import user_states

logger = logging.getLogger(__name__)

TZ = timezone(timedelta(hours=5))
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
CACHE_TTL = 900  # 15 min

CITIES = {
    "toshkent":  ("Toshkent", 41.2995, 69.2401),
    "samarqand": ("Samarqand", 39.6542, 66.9597),
    "buxoro":    ("Buxoro", 39.7747, 64.4286),
    "andijon":   ("Andijon", 40.7821, 72.3442),
    "fargona":   ("Farg'ona", 40.3847, 71.7874),
    "namangan":  ("Namangan", 41.0003, 71.6727),
    "qarshi":    ("Qarshi (Qashqadaryo)", 38.8615, 65.7932),
    "termiz":    ("Termiz (Surxondaryo)", 37.2242, 67.2788),
    "jizzax":    ("Jizzax", 40.1158, 67.8422),
    "guliston":  ("Guliston (Sirdaryo)", 40.4894, 68.7844),
    "navoiy":    ("Navoiy", 40.0844, 65.3792),
    "nukus":     ("Nukus (Qoraqalpog'iston)", 42.4619, 59.6103),
    "urganch":   ("Urganch (Xorazm)", 41.5500, 60.6333),
    "hazorasp":  ("Hazorasp (Xorazm)", 41.6833, 61.1167),
}

WMO = {
    0: ("☀️", "Ochiq osmon"), 1: ("🌤", "Asosan ochiq"), 2: ("⛅", "Qisman bulutli"),
    3: ("☁️", "Bulutli"), 45: ("🌫", "Tuman"), 48: ("🌫", "Qirov tuman"),
    51: ("🌦", "Yengil yomg'ir"), 53: ("🌦", "Yomg'ir"), 55: ("🌧", "Kuchli yomg'ir"),
    56: ("🌧", "Muz yomg'ir"), 57: ("🌧", "Kuchli muz yomg'ir"),
    61: ("🌧", "Yengil yomg'ir"), 63: ("🌧", "Yomg'ir"), 65: ("🌧", "Kuchli yomg'ir"),
    66: ("🌧", "Muz yomg'ir"), 67: ("🌧", "Kuchli muz yomg'ir"),
    71: ("🌨", "Yengil qor"), 73: ("🌨", "Qor"), 75: ("❄️", "Kuchli qor"),
    77: ("🌨", "Qor donachalari"),
    80: ("🌦", "Yengil yomg'ir"), 81: ("🌧", "Yomg'ir"), 82: ("⛈", "Kuchli yomg'ir"),
    85: ("🌨", "Yengil qor yomg'ir"), 86: ("❄️", "Kuchli qor yomg'ir"),
    95: ("⛈", "Momaqaldiroq"), 96: ("⛈", "Momaqaldiroq + yomg'ir"), 97: ("⛈", "Kuchli momaqaldiroq"),
}

_cache = {}  # (lat2, lon2) -> (ts, payload)


async def _fetch_json(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=12)) as r:
        if r.status != 200:
            raise RuntimeError(f"HTTP {r.status}")
        return await r.json(content_type=None)


async def _get_weather(lat: float, lon: float):
    key = (round(lat, 2), round(lon, 2))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    params = {
        "latitude": lat, "longitude": lon,
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min",
        "timezone": "Asia/Tashkent",
        "forecast_days": 3,
    }
    async with aiohttp.ClientSession() as s:
        data = await _fetch_json(s, FORECAST_URL, params)
    cur = data.get("current", {})
    daily = data.get("daily", {})
    days = []
    codes = daily.get("weather_code", [])
    tmax = daily.get("temperature_2m_max", [])
    tmin = daily.get("temperature_2m_min", [])
    labels = ["Bugun", "Ertaga", "Indinga"]
    for i in range(min(3, len(codes))):
        emoji, label = WMO.get(int(codes[i]), ("🌡", "Noma'lum"))
        days.append(f"{labels[i]}: {emoji} {int(tmin[i])}..{int(tmax[i])}°")
    out = {
        "temp": cur.get("temperature_2m"),
        "feels": cur.get("apparent_temperature"),
        "code": int(cur.get("weather_code", -1)),
        "wind": cur.get("wind_speed_10m"),
        "hum": cur.get("relative_humidity_2m"),
        "days": days,
    }
    _cache[key] = (time.time(), out)
    return out


def _card_text(city: str, w: dict, alert_on: bool) -> str:
    emoji, label = WMO.get(w["code"], ("🌡", "Noma'lum"))
    days = "\n".join(f"📅 {d}" for d in w["days"])
    return (
        f"🌤 **Ob-havo — {city}**\n\n"
        f"{emoji} **{label}**\n"
        f"🌡 Harorat: **{w['temp']}°C** (his qilinsa: {w['feels']}°C)\n"
        f"💨 Shamol: **{w['wind']} m/s**\n"
        f"💧 Namlik: **{w['hum']}%**\n\n"
        f"{days}\n\n"
        f"🔔 Ertalabki eslatma (07:30): {'✅ Yoqilgan' if alert_on else '❌ O‘chirilgan'}"
    )


def _card_kb(alert_on: bool) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Yangilash", callback_data="weather_refresh")],
        [
            InlineKeyboardButton("📍 Shaharni o'zgartirish", callback_data="weather_cities"),
            InlineKeyboardButton("🔔 Ertalabki: " + ("Yoqilgan" if alert_on else "O'chirilgan"),
                                 callback_data="weather_toggle_daily"),
        ],
        [InlineKeyboardButton("🏠 Bosh menyu", callback_data="menu_main")],
    ])


async def _send_card(client: Client, chat_id: int, message=None):
    prefs = await db.get_weather_prefs(chat_id)
    try:
        w = await _get_weather(prefs["lat"], prefs["lon"])
    except Exception as e:
        logger.warning(f"weather fetch failed for {chat_id}: {e}")
        text = "⚠️ Ob-havo ma'lumotini olishda xatolik. Keyinroq urinib ko'ring."
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🔄 Qayta urinish", callback_data="weather_refresh")]])
        if message:
            await message.reply_text(text, reply_markup=kb)
        else:
            await client.send_message(chat_id, text, reply_markup=kb)
        return
    text = _card_text(prefs["city_name"], w, bool(prefs["daily_alert"]))
    kb = _card_kb(bool(prefs["daily_alert"]))
    if message:
        await message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        await client.send_message(chat_id, text, reply_markup=kb, parse_mode=ParseMode.HTML)


async def show_weather(client: Client, message: Message):
    await _send_card(client, message.from_user.id, message)


@Client.on_message(filters.command(["weather", "obhavo"]) & filters.private, group=-6)
async def weather_cmd(client: Client, message: Message):
    await show_weather(client, message)


@Client.on_message(filters.location & filters.private, group=-4)
async def weather_location_handler(client: Client, message: Message):
    uid = message.from_user.id
    if user_states.get(uid) != "weather_gps":
        raise ContinuePropagation
    user_states.pop(uid, None)
    loc = message.location
    lat, lon = float(loc.latitude), float(loc.longitude)
    await db.set_weather_prefs(uid, "📍 GPS lokatsiya", lat, lon)
    await message.reply_text("📍 GPS lokatsiya saqlandi! Ob-havo yangilanmoqda...")
    await _send_card(client, uid, message)


@Client.on_callback_query(filters.regex(r"^weather_refresh$"))
async def weather_refresh_cb(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    prefs = await db.get_weather_prefs(uid)
    _cache.pop((round(prefs["lat"], 2), round(prefs["lon"], 2)), None)
    try:
        w = await _get_weather(prefs["lat"], prefs["lon"])
        await cq.message.edit_text(
            _card_text(prefs["city_name"], w, bool(prefs["daily_alert"])),
            reply_markup=_card_kb(bool(prefs["daily_alert"])), parse_mode=ParseMode.HTML,
        )
    except Exception:
        await cq.answer("⚠️ Yangilashda xatolik", show_alert=True)
        return
    await cq.answer("🔄 Yangilandi!")


@Client.on_callback_query(filters.regex(r"^weather_cities$"))
async def weather_cities_cb(client: Client, cq: CallbackQuery):
    rows = []
    keys = list(CITIES.keys())
    for i in range(0, len(keys), 3):
        rows.append([
            InlineKeyboardButton(CITIES[k][0].split(" (")[0], callback_data=f"weather_set_{k}")
            for k in keys[i:i + 3]
        ])
    rows.append([
        InlineKeyboardButton("📍 GPS lokatsiya", callback_data="weather_gps"),
        InlineKeyboardButton("✏️ Boshqa shahar", callback_data="weather_custom"),
    ])
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="weather_back")])
    await cq.message.edit_text(
        "📍 **Shaharni tanlang** yoki o'zingiznikini kiriting / GPS yuboring:",
        reply_markup=InlineKeyboardMarkup(rows), parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^weather_set_([a-z_]+)$"))
async def weather_set_cb(client: Client, cq: CallbackQuery):
    key = cq.matches[0].group(1)
    if key not in CITIES:
        await cq.answer("❌ Shahar topilmadi.", show_alert=True)
        return
    name, lat, lon = CITIES[key]
    await db.set_weather_prefs(cq.from_user.id, name, lat, lon)
    await cq.answer(f"📍 {name} saqlandi!")
    prefs = await db.get_weather_prefs(cq.from_user.id)
    try:
        w = await _get_weather(lat, lon)
        await cq.message.edit_text(
            _card_text(name, w, bool(prefs["daily_alert"])),
            reply_markup=_card_kb(bool(prefs["daily_alert"])), parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^weather_gps$"))
async def weather_gps_cb(client: Client, cq: CallbackQuery):
    user_states[cq.from_user.id] = "weather_gps"
    await cq.message.edit_text(
        "📍 Iltimos, Telegram'da **lokatsiya** yuboring (📎 → Joylashuv):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="weather_cities")]]),
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^weather_custom$"))
async def weather_custom_cb(client: Client, cq: CallbackQuery):
    user_states[cq.from_user.id] = "weather_city"
    await cq.message.edit_text(
        "✏️ Shahar yoki tumanni yozing (masalan: `Nukus`, `Denov`, `Shahrisabz`):",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="weather_cities")]]),
        parse_mode=ParseMode.HTML,
    )
    await cq.answer()


@Client.on_message(filters.private & filters.text, group=-4)
async def weather_city_input(client: Client, message: Message):
    uid = message.from_user.id
    state = user_states.get(uid)
    if state != "weather_city":
        raise ContinuePropagation
    text = (message.text or "").strip()
    if text.startswith("/") or len(text) < 2:
        user_states.pop(uid, None)
        raise ContinuePropagation
    user_states.pop(uid, None)
    try:
        async with aiohttp.ClientSession() as s:
            data = await _fetch_json(s, GEOCODE_URL, {"name": text, "count": 1, "language": "uz"})
        results = data.get("results") or []
        if not results:
            await message.reply_text("❌ Shahar topilmadi. Boshqa nom kiriting:")
            user_states[uid] = "weather_city"
            return
        r = results[0]
        name = r.get("name", text)
        admin1 = r.get("admin1")
        if admin1 and admin1 != name:
            name = f"{name} ({admin1})"
        await db.set_weather_prefs(uid, name[:64], float(r["latitude"]), float(r["longitude"]))
        await message.reply_text(f"📍 {name} saqlandi! Ob-havo:")
        await _send_card(client, uid, message)
    except Exception as e:
        logger.warning(f"geocode failed for '{text}': {e}")
        await message.reply_text("⚠️ Shaharni topib bo'lmadi. Keyinroq urinib ko'ring.")


@Client.on_callback_query(filters.regex(r"^weather_toggle_daily$"))
async def weather_toggle_cb(client: Client, cq: CallbackQuery):
    uid = cq.from_user.id
    prefs = await db.get_weather_prefs(uid)
    new_val = 0 if prefs["daily_alert"] else 1
    await db.set_weather_daily_alert(uid, new_val)
    await cq.answer(
        "✅ Ertalabki eslatma yoqildi (har kuni 07:30)" if new_val
        else "❌ Ertalabki eslatma o'chirildi",
        show_alert=True,
    )
    try:
        w = await _get_weather(prefs["lat"], prefs["lon"])
        await cq.message.edit_text(
            _card_text(prefs["city_name"], w, bool(new_val)),
            reply_markup=_card_kb(bool(new_val)), parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


@Client.on_callback_query(filters.regex(r"^weather_back$"))
async def weather_back_cb(client: Client, cq: CallbackQuery):
    prefs = await db.get_weather_prefs(cq.from_user.id)
    try:
        w = await _get_weather(prefs["lat"], prefs["lon"])
        await cq.message.edit_text(
            _card_text(prefs["city_name"], w, bool(prefs["daily_alert"])),
            reply_markup=_card_kb(bool(prefs["daily_alert"])), parse_mode=ParseMode.HTML,
        )
    except Exception:
        await cq.answer("⚠️ Xatolik", show_alert=True)
        return
    await cq.answer()


# ===================== Morning scheduler (07:30 Asia/Tashkent) =====================

async def weather_scheduler_task(client: Client):
    """Send 07:30 daily weather to users with daily_alert enabled."""
    logger.info("Weather scheduler started (07:30 Asia/Tashkent)")
    while True:
        try:
            await asyncio.sleep(60)
            now = datetime.now(TZ)
            today = now.strftime("%Y-%m-%d")
            if now.hour != 7 or now.minute < 30:
                continue
            users = await db.get_weather_alert_users()
            for u in users:
                if u["last_alert_date"] == today:
                    continue
                try:
                    w = await _get_weather(u["lat"], u["lon"])
                    emoji, label = WMO.get(w["code"], ("🌡", "Noma'lum"))
                    days = "\n".join(f"📅 {d}" for d in w["days"])
                    await client.send_message(
                        u["user_id"],
                        f"🌤 **Ob-havo — {u['city_name']}**\n\n"
                        f"{emoji} **{label}** · {w['temp']}°C (his: {w['feels']}°C)\n"
                        f"💨 {w['wind']} m/s · 💧 {w['hum']}%\n\n{days}",
                        parse_mode=ParseMode.HTML,
                    )
                    await db.set_weather_last_alert(u["user_id"], today)
                except Exception as e:
                    logger.debug(f"weather alert to {u['user_id']}: {e}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning(f"weather scheduler error: {e}")
            await asyncio.sleep(30)
