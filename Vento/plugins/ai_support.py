from pyrogram import StopPropagation
"""🤖 AI Yordamchi — multi-provider AI support with trust score, quotas, memory."""
import asyncio
import html
import json
import logging
import os
import re
import time
from datetime import datetime

import aiohttp
from pyrogram import Client, filters, ContinuePropagation
from pyrogram.enums import ParseMode, ChatAction
from pyrogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
)

import database as db
from config import user_states, BASE_DIR, is_admin, can_manage_ai

logger = logging.getLogger(__name__)

MEMORY_DIR = os.path.join(BASE_DIR, "data", "ai_memory")
os.makedirs(MEMORY_DIR, exist_ok=True)

KB_BASE_PATH = os.path.join(BASE_DIR, "data", "vento_knowledge_base.md")
KB_CUSTOM_PATH = os.path.join(BASE_DIR, "data", "ai_kb_custom.json")

OFFTOPIC_REPLY = "Men support botiman, chatbot emas, iltimos faqat muhim savollaringiz bo'lsa bering!"

# -------------------- Knowledge base (user-facing only) --------------------

# -------------------- RAG Engine (Section-Based Retrieval) --------------------

def _normalize_text(text: str) -> str:
    """Simple normalization for Uzbek/Russian/English: lowercase, remove punctuation."""
    import string
    text = text.lower()
    text = text.translate(str.maketrans("", "", string.punctuation))
    return " ".join(text.split())


def _load_kb_sections() -> list[dict]:
    """Load all ## sections from vento_knowledge_base.md."""
    sections = []
    try:
        with open(KB_BASE_PATH, "r", encoding="utf-8") as f:
            content = f.read()
        lines = content.splitlines()
        current_title = None
        current_content = []
        for line in lines:
            if line.startswith("## "):
                if current_title is not None:
                    full_text = "\n".join(current_content).strip()
                    if full_text:
                        sections.append({"title": current_title, "content": full_text})
                current_title = line[3:].strip()
                current_content = []
            elif current_title is not None:
                current_content.append(line)
        if current_title is not None:
            full_text = "\n".join(current_content).strip()
            if full_text:
                sections.append({"title": current_title, "content": full_text})
    except Exception as e:
        logger.warning(f"Failed to load KB sections: {e}")
    return sections


def _load_custom_kb() -> list[dict]:
    """Load custom entries from ai_kb_custom.json (list or dict format)."""
    entries = []
    try:
        if not os.path.exists(KB_CUSTOM_PATH):
            return entries
        with open(KB_CUSTOM_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and "title" in item and "content" in item:
                    entries.append(item)
        elif isinstance(data, dict):
            for title, content in data.items():
                if isinstance(content, str):
                    entries.append({"title": title, "content": content})
    except Exception as e:
        logger.warning(f"Failed to load custom KB: {e}")
    return entries


def _score_section(section: dict, query: str) -> float:
    """Score section by keyword/stem overlap (simple word overlap) with title-match boost."""
    query_norm = _normalize_text(query)
    title_norm = _normalize_text(section.get("title", ""))
    content_norm = _normalize_text(section.get("content", ""))
    
    query_words = set(query_norm.split())
    title_words = set(title_norm.split())
    content_words = set(content_norm.split())
    
    # Title matches weighted higher (exact title match gets massive boost)
    title_score = len(query_words & title_words) * 5
    content_score = len(query_words & content_words)
    
    # Exact title match bonus
    if query_norm == title_norm:
        title_score += 100
    
    return title_score + content_score


def _retrieve_top_sections(query: str, top_k: int = 5) -> list[dict]:
    """Retrieve top-k most relevant sections from base + custom KB."""
    base_sections = _load_kb_sections()
    custom_sections = _load_custom_kb()
    all_sections = base_sections + custom_sections
    
    if not all_sections:
        return []
    
    scored = [(s, _score_section(s, query)) for s in all_sections]
    scored.sort(key=lambda x: x[1], reverse=True)
    return [s for s, score in scored[:top_k] if score > 0]


def _build_rag_context(query: str, client: Client = None) -> str:
    """Build RAG context string with top 5 relevant sections and dynamic placeholder substitution."""
    sections = _retrieve_top_sections(query, 5)
    if not sections:
        return ""
    
    # Get dynamic values
    bot_username = ""
    admin_contact = ""
    
    try:
        if client and hasattr(client, "me") and client.me:
            bot_username = client.me.username or ""
    except Exception:
        pass
    
    try:
        # Try to get admin contact from config or force_join plugin
        from plugins.force_join import ADMIN_CONTACT
        admin_contact = ADMIN_CONTACT
    except Exception:
        admin_contact = "{admin_contact}"
    
    lines = ["\n\n=== RASMIY VENTO BILIMLAR BAZASI BO'LICHLARI ===\n"]
    for i, sec in enumerate(sections, 1):
        content = sec.get("content", "")
        # Substitute placeholders
        if bot_username:
            content = content.replace("@{bot_username}", f"@{bot_username}")
        if admin_contact and admin_contact != "{admin_contact}":
            content = content.replace("{admin_contact}", admin_contact)
        lines.append(f"## {sec['title']}\n{content}\n")
    lines.append("=== BILIMLAR BAZASI TUGADI ===\n")
    return "\n".join(lines)


def _get_kb_stats() -> dict:
    """Get KB statistics for admin panel."""
    base_sections = _load_kb_sections()
    custom_sections = _load_custom_kb()
    base_chars = sum(len(s.get("content", "")) for s in base_sections)
    custom_chars = sum(len(s.get("content", "")) for s in custom_sections)
    return {
        "base_count": len(base_sections),
        "custom_count": len(custom_sections),
        "total_count": len(base_sections) + len(custom_sections),
        "base_chars": base_chars,
        "custom_chars": custom_chars,
        "total_chars": base_chars + custom_chars,
    }


VENTO_KEYWORDS = [
    "vento", "bot", "obuna", "vencoin", "ven coin", "sovg'a", "sovg\'a", "utag",
    "scraper", "mass dm", "massdm", "budilnik", "ob-havo", "obhavo", "ob havo",
    "bayram", "tug'ilgan", "tug\'ilgan", "promokod", "promo", "vazifa", "quest",
    "taklif", "referal", "akkaunt", "sessiya", "session", "jarima", "penalty",
    "profil", "/me", "tarif", "plan", "plus", "pro", "max", "ultra", "stars",
    "guruh", "chat", "kanal", "yangilik", "aloqa", "help", "yordam",
]

OFFTOPIC_HINTS = [
    "qandaysiz", "qayerdasiz", "ismingiz", "yosh", "sevgi", "sevgilim", "qiz", "o'g'il",
    "hazil", "she'r", "hikoya", "seni", "sen kimsan", "kimisan", "teng", "raqam top",
    "boshqa til", "english", "rust", "tarjima", "weather tomorrow", "joke",
]

FAQ = [
    ("ob-havo", "🌤 **Ob-havo:** 'Ob-havo' tugmasini bosing, shahringizni tanlang — bugun va 2 kunlik prognoz, 07:30 da eslatma ham yoqishingiz mumkin."),
    ("budilnik", "⏰ **Budilnik:** 'Budilnik' tugmasi → soat tanlang. Vaqtida Telegram qo'ng'irog'i + ovozli salom keladi, Snooze +5 daqiqa."),
    ("vencoin", "🪙 **VenCoin:** Har kuni kirish +1/+2/+3 VC. Promokodlar, vazifalar, sovg'alar va Top-7 reyting mavjud."),
    ("sovg'a", "🎁 **Sovg'alar:** VenCoin menyusida katalog — Rose, Cake, Diamond, Crown. Do'stingiz ID'sini kiriting, 3D sovg'a yetib boradi."),
    ("utag", "🏷 **Utag:** Guruhda admin bo'ling → 'Utag' bo'limi → a'zolarni tanlang/chaqiring. Taymerlar ham bor."),
    ("scraper", "🔍 **Scraper:** 'Scraper' → 'Bazalar' → ochiq guruhlardan a'zolarni yig'ish."),
    ("mass dm", "📨 **Mass DM:** 'Mass DM' bo'limida auditoriyaga rejalashtirilgan xabarlar yuboriladi."),
    ("obuna", "💳 **Obuna:** '⭐️ Obuna sotib olish' — Plus/Pro/Max/Ultra tariflar Telegram Stars bilan."),
    ("promokod", "🎟 **Promokod:** VenCoin menyusidagi 'Promokod'ga kodni kiriting — bonus VC oling."),
    ("vazifa", "🎯 **Vazifalar:** VenCoin menyusida kunlik vazifalar — bajaring, bonus oling."),
    ("taklif", "👥 **Takliflar:** 'Takliflar' tugmasi — havolangizni ulashing: +3 VC va do'stingiz sessiya ulaganda +5 VC bonus."),
    ("bayram", "🎉 **Bayramlar:** Profilga tug'ilgan kun kiriting (+5 VC), bayramlarda avtomatik tabriklar."),
    ("sessiya", "📱 **Sessiya:** 'Akkaunt ulash' tugmasi → telefon raqam → kod → 2FA. Bot funksiyalari shundan keyin ishlaydi."),
    ("jarima", "⚖️ **Jarima:** Faol jarima bo'lsa faqat to'lov tugmasi ko'rinadi — Stars orqali to'lang."),
    ("profil", "👤 **Profil:** '/me' yozing — to'liq profilingiz, VenCoin, obuna va jarima statistikasi."),
    ("guruh qidirish", "🔎 **Guruh qidirish:** Sozlamalardagi bo'limdan sizga kerakli ochiq guruhlarni toping."),
    ("konkurs", "🎁 **Konkirs:** ASOSIY menyuning 3-qatoridagi '🎁 Konkirs' tugmasini bosing (⚙️ Funksiyalar ichida EMAS) → g'oliblar soni va shartlarni kiriting."),
    ("baza", "🗂 **Bazalar:** Asosiy menyudagi '🗂 Bazalar' tugmasi — 🔍 Scraper orqali yig'ilgan guruhlar/a'zolar ro'yxati."),
    ("chat", "💬 **Chatlar:** Asosiy menyudagi '💬 Chatlar' tugmasidan anonim suhbat oching."),
    ("tarif", "💳 **Tariflar:** Plus 100⭐, Pro 250⭐ (2x), Max 500⭐ (3x), Ultra 900⭐ (5x) — Telegram Stars."),
]

# constructive feedback detection (bug reports / suggestions about Vento)
FEEDBACK_JSONL = os.path.join(BASE_DIR, "data", "ai_feedback.jsonl")


def _detect_feedback(text: str) -> str | None:
    """Return 'bug' or 'suggestion' if the message is constructive Vento feedback."""
    t = text.lower()
    bug_hits = ["xato", "xatolik", "ishlamayapti", "ishlamaydi", "muammo", "bug", "nosozlik", "buzildi", "qotib"]
    sug_hits = ["taklif", "suggestion", "yaxshilash", "yaxshilab", "improve", "shikoyat", "report"]
    if any(k in t for k in bug_hits):
        return "bug"
    if any(k in t for k in sug_hits):
        return "suggestion"
    return None


async def _record_feedback(uid: int, username: str, ftype: str, text: str) -> int:
    """Persist feedback to JSONL + user memory; returns new feedback_count."""
    entry = {
        "user_id": int(uid),
        "username": username or "",
        "timestamp": datetime.now().isoformat(),
        "type": ftype,
        "text": text[:1000],
    }
    try:
        os.makedirs(os.path.dirname(FEEDBACK_JSONL), exist_ok=True)
        with open(FEEDBACK_JSONL, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        logger.warning(f"ai_feedback.jsonl write failed: {e}")
    try:
        mem = _load_memory(uid)
        mem.setdefault("feedback_suggestions", []).append(entry)
        _save_memory(uid, mem)
    except Exception:
        pass
    return await db.bump_feedback_count(uid)


PLAN_QUOTAS = {"none": 10, "plus": 10, "pro": 50, "max": 100, "ultra": -1, "vip": -1}

VENTO_MAP = (
    "ASOSIY MENYU (reply tugmalar, /start dan keyin):\n"
    "Qator1: 🔍 Scraper | 🗂 Bazalar | 📨 Mass DM\n"
    "Qator2: 🏷 Utag | 💬 Chatlar | 🔍 Guruh qidirish\n"
    "Qator3: 🎁 Konkirs | 📊 Darajamni ko'rish | 🎉 Bayramlar\n"
    "Qator4: 🪙 VenCoin & Sovg'alar | 🌤 Ob-havo | ⏰ Budilnik (akkount ulangan bo'lsa)\n"
    "Qator5: 🔒 Maxfiylik va Sozlamalar (+ bepul foydalanuvchilarga ⭐️ Obuna sotib olish)\n"
    "Qator6: 👥 Takriflar | 👤 Akkaunt | 🤖 AI Yordamchi\n"
    "AKKAUNT ULAMAGAN: 📱 Akkaunt ulash | ⭐️ Obuna haqida | 👥 Takriflar.\n\n"
    "TOG'RILANGAN YO'LLAR:\n"
    "🔍 Scraper: asosiy menyu tugmasi → guruh havolasini yuborish (ochiq guruh yoki a'zolik) → turi → tugagach.\n"
    "🗂 Bazalar: asosiy menyu tugmasi — scraper'da yig'ilgan guruhlar/a'zolar ro'yxati.\n"
    "📨 Mass DM: asosiy menyu tugmasi → baza/ro'yxat tanlash → xabar matni (akkaunt ulangan bo'lishi shart).\n"
    "🏷 Utag: asosiy menyu tugmasi → guruhda a'zolarni belgilash, custom komandalar, avto-taymerlar.\n"
    "🎁 Konkirs: ASOSIY MENYUNING UCHINCHI QATORIDA to'g'ridan-to'g'ri — ⚙️ Funksiyalar ICHIDA EMAS "
    "(⚙️ Funksiyalar faqat adminlar uchun funksiya flaglari paneli). G'oliblar soni + shartlarni kiriting.\n"
    "💬 Chatlar: asosiy menyu tugmasi — anonim suhbat. 🔎 Guruh qidirish: asosiy menyu tugmasi.\n"
    "📊 Darajamni ko'rish: asosiy menyu tugmasi — XP/daraja. 🎉 Bayramlar: asosiy menyu tugmasi.\n"
    "🪙 VenCoin & Sovg'alar: asosiy menyu tugmasi → ichki menyuda: kunlik streak +1/+2/+3 VC, "
    "3D sovg'alar (Rose/Cake/Diamond/Crown), 🎟 Promokod, 🎯 Kunlik vazifalar, Top-7 reyting.\n"
    "🌤 Ob-havo: asosiy menyu tugmasi → shahar tanlash, 07:30 avto-xabar.\n"
    "⏰ Budilnik: asosiy menyu tugmasi (faqat tayyor bo'lsa) → soat → tonggi ovozli qo'ng'iroq + Snooze +5daq.\n"
    "🔒 Maxfiylik va Sozlamalar: asosiy menyu tugmasi — maxfiylik, til, bildirishnomalar.\n"
    "⭐️ Obuna sotib olish / ⭐️ Obuna haqida: asosiy menyu tugmalari — Plus 100⭐/30k, Pro 250⭐/90k (2x), "
    "Max 500⭐/180k (3x), Ultra 900⭐/365k (5x).\n"
    "👥 Takriflar: asosiy menyu tugmasi — havola, +3 VC startda, +5 VC akkaunt ulanganda.\n"
    "👤 Akkaunt: asosiy menyu tugmasi — ulangan akkauntlar, qo'shish/almashtirish/logout.\n"
    "📱 Akkaunt ulash: akkaunt YO'Q payt asosiy menyu tugmasi → raqam → kod → 2FA.\n"
    "/me yoki /id: buyruq — ID, DC, tarif, ishonchlilik reytingi.\n"
    "📣 Yangiliklar | 📞 Bog'lanish | 🔙 Bosh menyu: asosiy pastki tugmalar."
)

SYSTEM_PROMPT = (
    "Sen 'Vento' Telegram botining rasmiy AI yordamchisisan. Foydalanuvchilarga "
    "Vento botining imkoniyatlari haqida qisqa, aniq va do'stona javob ber.\n\n"
    "MENTAL MAP:\n" + VENTO_MAP + "\n\n"
    "QATTIQ QOIDALAR:\n"
    "1. Har javobing BIRINCHI qatorida SINFLASH TAGI qo'y: [VENTO_OK] (Vento bo'yicha foydali savol), "
    "[FEEDBACK_BUG] (xato/muammo haqida), [FEEDBACK_IDEA] (taklif/shikoyat), yoki [OFF_TOPIC] (Vento bilan umuman aloqasiz).\n"
    "2. Faqat Vento mavzusida javob ber; tag'dan keyingi matn 1-4 gapda, o'zbek tilida.\n"
    "3. Ichki arxitektura, ML, database, admin/owner panel haqida HECH QACHON aytma.\n"
    "4. Salomlashuv va xayrlashuvlarga iliq javob ber."
)


# -------------------- Memory files --------------------

def _memory_path(uid: int) -> str:
    return os.path.join(MEMORY_DIR, f"{uid}.json")


def _load_memory(uid: int) -> dict:
    try:
        with open(_memory_path(uid), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"history": [], "notes": [], "feedback_suggestions": []}


def _save_memory(uid: int, mem: dict):
    try:
        mem["history"] = mem.get("history", [])[-6:]
        mem.setdefault("feedback_suggestions", [])
        with open(_memory_path(uid), "w", encoding="utf-8") as f:
            json.dump(mem, f, ensure_ascii=False)
    except Exception as e:
        logger.debug(f"ai memory save failed {uid}: {e}")


# -------------------- Classification --------------------

def _is_offtopic(text: str) -> bool:
    t = text.lower()
    if any(k in t for k in OFFTOPIC_HINTS):
        return True
    if not any(k in t for k in VENTO_KEYWORDS):
        return True
    return False


GREETING_PATTERNS = [
    "salom", "assalomu alaykum", "assalom", "qandaysiz", "qandaysiz",
    "yaxshimisiz", "yaxshi", "rahmat", "xayr", "ko'rishguncha", "ko'rishguncha",
    "salomlashuv", "hush kelibsiz", "xush kelibsiz", "good morning", "good evening",
]

GREETING_REPLIES = [
    "👋 **Vaalaykum assalom!** Men Vento yordamchisiman — botning istalgan imkoniyati haqida bemalol so'rang!",
    "😊 **Yaxshi kun!** Vento bo'yicha savol bering — yordam berishga tayyorman.",
    "🤖 **Salom!** Men Vento botining AI yordamchisi. Masalan: ob-havo, budilnik, VenCoin, Utag haqida so'rang.",
]


def _is_greeting(text: str) -> bool:
    t = text.lower().strip(".!?, ")
    if len(t) > 40:
        return False
    return any(p in t for p in GREETING_PATTERNS)


def _greeting_reply() -> str:
    return GREETING_REPLIES[int(time.time()) % len(GREETING_REPLIES)]


_TAG_RE = re.compile(r"^\s*\[(VENTO_OK|FEEDBACK_BUG|FEEDBACK_IDEA|OFF_TOPIC)\]\s*", re.IGNORECASE)


def _parse_ai_tag(raw: str):
    """Return (tag, body). tag=None if untagged."""
    m = _TAG_RE.match(raw or "")
    if not m:
        return None, (raw or "").strip()
    return m.group(1).upper(), raw[m.end():].strip()


def _md_bold(text: str) -> str:
    """Convert **bold** markdown to HTML <b> for ParseMode.HTML alerts."""
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text or "")


MILD_RUDE_MSG = "⚠️ **Ogohlantirish (-5 ball)!** Iltimos, muloqot madaniyatiga rioya qiling."
SEVERE_MSG = ("🚫 **Qoidalar buzildi (-15 ball)!** Shaxsiyat va oilaga qaratilgan "
              "haqorat qat'iyan taqiqlanadi. Holat moderatorlarga yuborildi.")

MODERATION_PROMPT = (
    "Sen Telegram support chatining moderatorisan. Quyidagi foydalanuvchi xabarini "
    "TON bo'yicha BIR tag bilan baholang (boshqa hech narsa yozma):\n"
    "[CASUAL_FRUSTRATION] — kundalik salbiy his-tuyg'u, kabih so'zlar lekin hech kimga qaratilmagan "
    "(masalan: 'bla, ishlamayapti', 'juda yomon', 'xmm afsus'). Yordam so'rash, xato xabari berish ham shu.\n"
    "[MILD_RUDE] — muloyim hurmatsizlik/trollik, lekin og'ir so'kinishsiz.\n"
    "[SEVERE_INSULT] — shaxsga qaratilgan haqorat, oilaga/din/sha'naga qaratilgan og'ir so'kinish.\n\n"
    "Xabar: "
)

_MOD_TAG_RE = re.compile(r"\[(CASUAL_FRUSTRATION|MILD_RUDE|SEVERE_INSULT)\]", re.IGNORECASE)


async def _classify_tone(client: Client, text: str) -> str | None:
    """LLM tone classification. Returns tag or None when unavailable."""
    raw = await _ai_ask(client, [{"role": "user", "content": MODERATION_PROMPT + text[:800]}])
    if not raw:
        return None
    m = _MOD_TAG_RE.search(raw)
    return m.group(1).upper() if m else "CASUAL_FRUSTRATION"


async def _get_quota_limit(uid: int) -> int:
    if is_admin(uid):
        return -1
    try:
        tier = await db.get_user_plan_tier(uid)
    except Exception:
        tier = "none"
    return PLAN_QUOTAS.get(tier, 10)


async def _get_trust(uid: int) -> int:
    try:
        return await db.get_trust_score(uid)
    except Exception:
        return 50


# -------------------- AI providers + control store --------------------

CONTROL_PATH = os.path.join(BASE_DIR, "data", "ai_control.json")

PROVIDERS = {
    "groq": {
        "env": "GROQ_API_KEYS", "openai": True,
        "default_model": "llama-3.3-70b-versatile",
        "presets": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "gemma2-9b-it"],
        "label": "Groq",
    },
    "gemini": {
        "env": "GEMINI_API_KEYS", "openai": False,
        "default_model": "gemini-2.5-flash",
        "presets": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "label": "Gemini",
    },
    "openrouter": {
        "env": "OPENROUTER_API_KEYS", "openai": True,
        "default_model": "meta-llama/llama-3.3-70b-instruct:free",
        "presets": ["meta-llama/llama-3.3-70b-instruct:free", "meta-llama/llama-3.1-8b-instruct:free"],
        "label": "OpenRouter",
    },
}
PROVIDER_ORDER = ["groq", "gemini", "openrouter"]

_key_cooldowns: dict[str, float] = {}  # "provider:idx" -> cooldown_until epoch


def _load_control() -> dict:
    try:
        with open(CONTROL_PATH, "r", encoding="utf-8") as f:
            c = json.load(f)
        c.setdefault("keys", {})
        c.setdefault("models", {})
        return c
    except Exception:
        return {"keys": {}, "models": {}}


def _save_control(ctrl: dict):
    try:
        os.makedirs(os.path.dirname(CONTROL_PATH), exist_ok=True)
        with open(CONTROL_PATH, "w", encoding="utf-8") as f:
            json.dump(ctrl, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.warning(f"ai_control save failed: {e}")


def _parse_keys(raw: str) -> list:
    if not raw:
        return []
    return [k for k in re.split(r"[,\s]+", raw.strip()) if k]


def _provider_keys(provider: str, ctrl: dict) -> list:
    """Combined ordered key list: .env keys first, then admin-added stored keys."""
    meta = PROVIDERS[provider]
    env_keys = _parse_keys(os.getenv(meta["env"], "") or "")
    stored = ctrl.get("keys", {}).get(provider, []) or []
    return env_keys + [k for k in stored if k]


def _active_model(provider: str, ctrl: dict) -> str:
    return (ctrl.get("models", {}).get(provider) or "").strip() or PROVIDERS[provider]["default_model"]


def _mask_key(key: str) -> str:
    if len(key) <= 8:
        return "***"
    return f"{key[:4]}...{key[-4:]}"


class _RateLimited(Exception):
    def __init__(self, wait: float):
        self.wait = wait


async def _groq_ask(key: str, messages: list, model: str) -> str:
    async with aiohttp.ClientSession() as s:
        async with s.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": model, "messages": messages, "max_tokens": 500, "temperature": 0.4},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as r:
            if r.status == 429:
                wait = _parse_retry(r)
                raise _RateLimited(wait)
            if r.status != 200:
                raise RuntimeError(f"groq {r.status}")
            data = await r.json(content_type=None)
            return data["choices"][0]["message"]["content"].strip()


async def _gemini_ask(key: str, messages: list, model: str) -> str:
    sys_txt = messages[0]["content"] if messages and messages[0]["role"] == "system" else SYSTEM_PROMPT
    hist = "\n".join(f"{m['role']}: {m['content']}" for m in messages[1:])
    body = {
        "systemInstruction": {"parts": [{"text": sys_txt}]},
        "contents": [{"role": "user", "parts": [{"text": hist or messages[-1]["content"]}]}],
        "generationConfig": {"maxOutputTokens": 500, "temperature": 0.4},
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    async with aiohttp.ClientSession() as s:
        async with s.post(url, json=body, timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status == 429:
                wait = _parse_retry(r)
                raise _RateLimited(wait)
            if r.status != 200:
                raise RuntimeError(f"gemini {r.status}")
            data = await r.json(content_type=None)
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()


async def _openrouter_ask(key: str, messages: list, model: str) -> str:
    async with aiohttp.ClientSession() as s:
        async with s.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json={"model": model, "messages": messages, "max_tokens": 500, "temperature": 0.4},
            timeout=aiohttp.ClientTimeout(total=30),
        ) as r:
            if r.status == 429:
                wait = _parse_retry(r)
                raise _RateLimited(wait)
            if r.status != 200:
                raise RuntimeError(f"openrouter {r.status}")
            data = await r.json(content_type=None)
            return data["choices"][0]["message"]["content"].strip()


def _parse_retry(resp) -> float:
    try:
        h = resp.headers.get("Retry-After")
        if h:
            return max(5.0, float(h))
    except Exception:
        pass
    return 60.0


_PROVIDER_FNS = {"groq": _groq_ask, "gemini": _gemini_ask, "openrouter": _openrouter_ask}


async def _notify_group(client: Client, text: str):
    try:
        gid = await db.get_system_stat("support_group_id")
        if gid:
            await client.send_message(int(gid), _md_bold(text), parse_mode=ParseMode.HTML)
    except Exception:
        pass


async def _notify_key_cooldown(client: Client, provider: str, idx: int, wait: float):
    label = PROVIDERS.get(provider, {}).get("label", provider)
    await _notify_group(
        client,
        f"⚠️ AI Kalit #{idx} ({label}) cheklovga tushdi! Muddat: {int(wait)} soniya.",
    )


async def _audit_admin(client: Client, uid: int, user, action: str, detail: str):
    try:
        gid = await db.get_system_stat("support_group_id")
        if not gid:
            return
        from datetime import timezone, timedelta
        ts = datetime.now(timezone(timedelta(hours=5))).strftime("%d.%m.%Y %H:%M")
        fname = getattr(user, "first_name", "") or "Admin"
        uname = getattr(user, "username", None)
        who = f"<a href=\"tg://user?id={uid}\">{html.escape(fname)}</a>" + (f" (@{html.escape(uname)})" if uname else "")
        await client.send_message(
            int(gid),
            _md_bold(
                f"🧠 **AI Boshqaruv audit**\n\n👤 {who}\n🆔 <code>{uid}</code>\n"
                f"⚙️ {html.escape(action)}\n📋 {html.escape(detail)}\n🕒 {ts} (Asia/Tashkent)"
            ),
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.debug(f"ai audit failed: {e}")


def _total_configured_keys(ctrl: dict) -> int:
    return sum(len(_provider_keys(p, ctrl)) for p in PROVIDER_ORDER)


def _all_keys_cooling(ctrl: dict) -> bool:
    total = _total_configured_keys(ctrl)
    if total == 0:
        return False
    now = time.time()
    for p in PROVIDER_ORDER:
        for idx, _ in enumerate(_provider_keys(p, ctrl)):
            if now >= _key_cooldowns.get(f"{p}:{idx}", 0):
                return False
    return True


async def _ai_ask(client: Client, messages: list) -> str | None:
    """Try providers/keys in order with per-key 429 cooldown failover."""
    ctrl = _load_control()
    for provider in PROVIDER_ORDER:
        meta = PROVIDERS[provider]
        model = _active_model(provider, ctrl)
        keys = _provider_keys(provider, ctrl)
        for idx, key in enumerate(keys):
            cid = f"{provider}:{idx}"
            if time.time() < _key_cooldowns.get(cid, 0):
                continue
            try:
                out = await _PROVIDER_FNS[provider](key, messages, model)
                if out:
                    return out
            except _RateLimited as rl:
                _key_cooldowns[cid] = time.time() + rl.wait
                await _notify_key_cooldown(client, provider, idx + 1, rl.wait)
                continue
            except Exception as e:
                logger.debug(f"ai provider {provider} key#{idx+1} failed: {e}")
                continue
    return None


def _faq_answer(text: str) -> str | None:
    t = text.lower()
    for kw, ans in FAQ:
        if kw in t:
            return ans
    return None


async def _notify_trust_drop(client: Client, uid: int, user, delta: int, reason: str, snippet: str):
    """Send HTML trust-drop alert to support group (safe no-op on failure)."""
    try:
        gid = await db.get_system_stat("support_group_id")
        if not gid:
            return
        new_score = await db.get_trust_score(uid)
        fcount = await db.get_feedback_count(uid)
        badge = db.get_user_trust_badge(new_score, fcount)
        username = getattr(user, "username", None)
        fname = getattr(user, "first_name", "") or "Foydalanuvchi"
        uname_txt = f"@{username}" if username else "—"
        text = (
            "📉 **Ishonch balli kamaydi**\n\n"
            f"👤 Foydalanuvchi: <a href=\"tg://user?id={uid}\">{html.escape(fname)}</a>\n"
            f"🔗 Username: {html.escape(uname_txt)}\n"
            f"🆔 ID: <code>{uid}</code>\n\n"
            f"➖ Ayirilgan: <b>-{delta}</b> ball\n"
            f"📌 Sabab: {html.escape(reason)}\n"
            f"🛡 Joriy ball: <b>{new_score}/100</b>\n"
            f"🏅 Status: {badge}\n\n"
            f"💬 Xabar: <i>{html.escape((snippet or '')[:300])}</i>"
        )
        await client.send_message(int(gid), _md_bold(text), parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.debug(f"trust-drop alert failed: {e}")


# -------------------- Typing indicator --------------------

async def _typing_loop(client: Client, chat_id: int, stop: asyncio.Event):
    try:
        while not stop.is_set():
            try:
                await client.send_chat_action(chat_id, ChatAction.TYPING)
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=4)
            except asyncio.TimeoutError:
                continue
    except asyncio.CancelledError:
        pass


# -------------------- Entry points --------------------

_SUPPORT_KB = InlineKeyboardMarkup([
    [InlineKeyboardButton("👨‍💻 Operatorga murojaat", callback_data="ai_support_operator")],
    [InlineKeyboardButton("🚪 Suhbatni yakunlash", callback_data="ai_support_exit")],
])


async def start_ai_support(client: Client, message: Message):
    uid = message.from_user.id
    user_states[uid] = "ai_support_chat"
    mem = _load_memory(uid)
    hist_len = len(mem.get("history", []))
    greet = (
        "🤖 **AI Yordamchi** ga xush kelibsiz!\n\n"
        "Vento botining barcha imkoniyatlari haqida savol bering — "
        "men sizga tezda yordam beraman.\n\n"
        f"🧠 Eslaydigan suhbatlar: {hist_len} ta\n\n"
        "Yoki operatorga murojaat qiling 👇"
    )
    await message.reply_text(greet, reply_markup=_SUPPORT_KB)


@Client.on_message(filters.command(["support", "ai", "help_ai"]) & filters.private, group=-6)
async def ai_support_cmd(client: Client, message: Message):
    await start_ai_support(client, message)


@Client.on_callback_query(filters.regex(r"^ai_support_exit$"))
async def ai_support_exit_cb(client: Client, cq: CallbackQuery):
    user_states.pop(cq.from_user.id, None)
    await cq.message.edit_text("🚪 **Suhbat yakunlandi.** Yana murojaat qilishingiz mumkin! /support")
    await cq.answer("Suhbat yakunlandi")


@Client.on_callback_query(filters.regex(r"^ai_support_operator$"))
async def ai_support_operator_cb(client: Client, cq: CallbackQuery):
    await cq.answer("👨‍💻 Operatorlar tez orada javob beradi!", show_alert=True)
    try:
        from utils.log_group import send_admin_log
        await send_admin_log(client, "system", f"🆘 User `{cq.from_user.id}` AI chatdan operatorga murojaat qildi.")
    except Exception:
        pass


@Client.on_message(filters.private & filters.text, group=-4)
async def ai_support_chat_handler(client: Client, message: Message):
    uid = message.from_user.id
    if user_states.get(uid) != "ai_support_chat":
        raise ContinuePropagation
    text = (message.text or "").strip()
    if text.startswith("/"):
        raise ContinuePropagation

    # ---------- 1. LLM tone moderation (context-aware, no false positives) ----------
    tone = await _classify_tone(client, text)
    if tone == "SEVERE_INSULT":
        await db.ai_usage_bump_profanity(uid)
        await db._bump_trust(uid, -15)
        try:
            from plugins.penalty import notify_admins_violation
            await notify_admins_violation(
                client, uid, message.from_user.first_name or "User",
                "AI Yordamchi chatida og'ir haqorat — Policy Violation (minimal jarima)",
            )
        except Exception as e:
            logger.warning(f"ai severe notify failed: {e}")
        await message.reply_text(SEVERE_MSG)
        return
    if tone == "MILD_RUDE":
        warnings = await db.ai_usage_bump_profanity(uid)
        penalty = -5 if warnings == 1 else -15
        await db._bump_trust(uid, penalty)
        await _notify_trust_drop(client, uid, message.from_user, abs(penalty),
                                 "Muloyim hurmatsizlik (AI chat)", text)
        if warnings >= 2:
            try:
                from plugins.penalty import notify_admins_violation
                await notify_admins_violation(
                    client, uid, message.from_user.first_name or "User",
                    "AI Yordamchi chatida takroriy hurmatsizlik — minimal jarima (2–3 ⭐)",
                )
            except Exception as e:
                logger.warning(f"ai rude notify failed: {e}")
            await message.reply_text(
                "⚠️ **Ogohlantirish (2)!** Takroriy noto'g'ri xulq-atvor — adminlar ogohlantirildi."
            )
        else:
            await message.reply_text(MILD_RUDE_MSG)
        return

    # ---------- 2. Greetings / small talk — warm reply, zero trust penalty ----------
    if _is_greeting(text):
        await message.reply_text(_greeting_reply(), reply_markup=_SUPPORT_KB)
        return

    # ---------- 3. Daily quota ----------
    limit = await _get_quota_limit(uid)
    if limit >= 0:
        count = await db.ai_usage_increment(uid)
        if count > limit:
            await message.reply_text(
                f"⚠️ **Kunlik limit tugadi!**\n\n"
                f"Bugun: **{count-1}/{limit}** ta AI xabar.\n"
                f"Tarifingizni oshiring yoki ertaga qayta urinib ko'ring. 💎"
            )
            return
    else:
        await db.ai_usage_increment(uid)

    # ---------- 3a. Bug report / constructive suggestion → +2 & record ----------
    fb_type = _detect_feedback(text)
    if fb_type and not _is_offtopic(text):
        await db.ai_usage_reset_offtopic(uid)
        await db._bump_trust(uid, 2)
        fcount = await _record_feedback(uid, getattr(message.from_user, "username", ""), fb_type, text)
        badge_note = ""
        if fcount >= 10:
            badge_note = "\n\n🦅 **Tabriklaymiz!** Siz 'Lochin ko'z' (feedback_count ≥ 10) nishoniga erundingiz!"
        kind = "🐛 xato/muammo" if fb_type == "bug" else "💡 taklif"
        await message.reply_text(
            f"✅ **Rahmat!** Sizning {kind} qayd etildi va jamoaga yetkaziladi."
            f"\n\n🛡 Ishonch +2 • 📋 Jami fikr-mulohazalar: **{fcount}**{badge_note}",
            reply_markup=_SUPPORT_KB,
        )
        return

    # ---------- 4. Typing indicator + AI call ----------
    stop = asyncio.Event()
    typer = asyncio.create_task(_typing_loop(client, message.chat.id, stop))
    reply_raw = None
    all_cooling = False
    try:
        mem = _load_memory(uid)
        history = mem.get("history", [])
        
        # Build RAG context and inject into system prompt
        rag_context = _build_rag_context(text, client)
        enhanced_system = SYSTEM_PROMPT
        if rag_context:
            enhanced_system += (
                "\n\nQATTIQ QOIDA: Quyidagi rasmiy Vento bilimlar bazasi bo'lichlaridan foydalanib, "
                "faqat shu ma'lumotlar asosida javob bering. Mavjud bo'lmagan xususiyatlarni o'ylab topmang.\n"
            )
            enhanced_system += rag_context
        
        messages = [{"role": "system", "content": enhanced_system}]
        for h in history[-6:]:
            messages.append({"role": h.get("role", "user"), "content": h.get("content", "")})
        messages.append({"role": "user", "content": text})

        ctrl = _load_control()
        if _all_keys_cooling(ctrl):
            all_cooling = True
            await _notify_group(
                client,
                "🚨 **BARCHA AI kalitlar limitga urildi!** Foydalanuvchilarga vaqtinchalik yuklama xabari yuborilmoqda.",
            )
        else:
            reply_raw = await _ai_ask(client, messages)
    finally:
        stop.set()
        typer.cancel()
        try:
            await typer
        except Exception:
            pass

    # ---------- 5. Classify reply via LLM intent tag ----------
    tag, body = _parse_ai_tag(reply_raw or "")

    if all_cooling:
        reply = "⏳ Hozir AI rejimida yuklama ko'p, iltimos birozdan so'ng qayta urinib ko'ring!"

    elif reply_raw and tag == "OFF_TOPIC":
        streak = await db.ai_usage_bump_offtopic(uid)
        await db._bump_trust(uid, -1)
        await _notify_trust_drop(client, uid, message.from_user, 1,
                                 "Mavzudan tashqari xabar (AI chat)", text)
        delay = min(20.0, streak * 2.5)
        await asyncio.sleep(delay)
        await message.reply_text(OFFTOPIC_REPLY)
        return

    elif reply_raw and tag in ("FEEDBACK_BUG", "FEEDBACK_IDEA"):
        await db.ai_usage_reset_offtopic(uid)
        await db._bump_trust(uid, 2)
        ftype = "bug" if tag == "FEEDBACK_BUG" else "suggestion"
        fcount = await _record_feedback(uid, getattr(message.from_user, "username", ""), ftype, text)
        badge_note = ""
        if fcount >= 10:
            badge_note = "\n\n🦅 **Tabriklaymiz!** Siz 'Lochin ko'z' (feedback_count ≥ 10) nishoniga erundingiz!"
        kind = "🐛 xato/muammo" if ftype == "bug" else "💡 taklif"
        await message.reply_text(
            f"✅ **Rahmat!** Sizning {kind} qayd etildi va jamoaga yetkaziladi."
            f"\n\n🛡 Ishonch +2 • 📋 Jami fikr-mulohazalar: **{fcount}**{badge_note}",
            reply_markup=_SUPPORT_KB,
        )
        return

    elif reply_raw:
        # VENTO_OK or untagged → useful Vento answer
        await db.ai_usage_reset_offtopic(uid)
        trust = await db._bump_trust(uid, 1)
        if trust < 35:
            await asyncio.sleep(3.0 + (35 - trust) / 35 * 3.0)
        reply = body or reply_raw

    else:
        # ---------- offline fallback: heuristic classify ----------
        if _is_offtopic(text):
            streak = await db.ai_usage_bump_offtopic(uid)
            await db._bump_trust(uid, -1)
            await _notify_trust_drop(client, uid, message.from_user, 1,
                                     "Mavzudan tashqari xabar (AI chat)", text)
            delay = min(20.0, streak * 2.5)
            await asyncio.sleep(delay)
            await message.reply_text(OFFTOPIC_REPLY)
            return
        await db.ai_usage_reset_offtopic(uid)
        trust = await db._bump_trust(uid, 1)
        if trust < 35:
            await asyncio.sleep(3.0 + (35 - trust) / 35 * 3.0)
        reply = _faq_answer(text) or (
            "Kechirasiz, hozir javob bera olmadim. Biroz keyinroq urinib ko'ring yoki "
            "'Operatorga murojaat' tugmasini bosing."
        )

    # ---------- 6. Save memory + reply ----------
    mem = _load_memory(uid)
    mem.setdefault("history", []).append({"role": "user", "content": text[:500]})
    mem["history"].append({"role": "assistant", "content": reply[:800]})
    mem.setdefault("feedback_suggestions", [])
    _save_memory(uid, mem)

    await message.reply_text(reply, reply_markup=_SUPPORT_KB)


# ===================== 🧠 AI Boshqaruvi (admin panel) =====================

_AI_ADMIN_KB = InlineKeyboardMarkup([
    [InlineKeyboardButton("➕ Kalit qo'shish", callback_data="ai_adm_add_key")],
    [InlineKeyboardButton("🗑 Kalitni o'chirish", callback_data="ai_adm_del_key")],
    [InlineKeyboardButton("🤖 Modelni o'zgartirish", callback_data="ai_adm_models")],
    [InlineKeyboardButton("� AI Bilimlar Bazasi (RAG)", callback_data="ai_adm_kb_rag")],
    [InlineKeyboardButton("� Holatni yangilash", callback_data="ai_admin_panel")],
    [InlineKeyboardButton("🔙 Admin panel", callback_data="menu_admin")],
])


def _key_status(provider: str, idx: int) -> str:
    cid = f"{provider}:{idx}"
    until = _key_cooldowns.get(cid, 0)
    if time.time() < until:
        return f"⏳ {int(until - time.time())}s cheklovda"
    return "✅ Faol"


async def _render_ai_panel(client: Client, uid: int):
    ctrl = _load_control()
    now = time.time()
    lines = ["🧠 **AI Boshqaruvi**\n"]
    for p in PROVIDER_ORDER:
        meta = PROVIDERS[p]
        model = _active_model(p, ctrl)
        env_n = len(_parse_keys(os.getenv(meta["env"], "") or ""))
        keys = _provider_keys(p, ctrl)
        lines.append(f"\n**{meta['label']}** — model: `{model}`")
        if not keys:
            lines.append("  _kalit yo'q_")
        for i, k in enumerate(keys):
            src = "env" if i < env_n else "db"
            lines.append(f"  #{i+1} `{_mask_key(k)}` [{src}] — {_key_status(p, i)}")
    lines.append(f"\n⏱ Cooldown: {sum(1 for v in _key_cooldowns.values() if v > now)} ta kalit blokda")
    return "\n".join(lines), _AI_ADMIN_KB


@Client.on_callback_query(filters.regex(r"^ai_admin_panel$"))
async def ai_admin_panel_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Sizda bu bo'lim uchun ruxsat yo'q!", show_alert=True)
        return
    text, kb = await _render_ai_panel(client, cq.from_user.id)
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()


# ---- add key flow ----

@Client.on_callback_query(filters.regex(r"^ai_adm_add_key$"))
async def ai_adm_add_key_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔵 Gemini", callback_data="ai_adm_addprov_gemini"),
         InlineKeyboardButton("🟣 Groq", callback_data="ai_adm_addprov_groq")],
        [InlineKeyboardButton("🟠 OpenRouter", callback_data="ai_adm_addprov_openrouter")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="ai_admin_panel")],
    ])
    await cq.message.edit_text("➕ **Kalit qo'shish**\n\nProvider tanlang:", reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ai_adm_addprov_(\w+)$"))
async def ai_adm_addprov_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    provider = cq.matches[0].group(1)
    if provider not in PROVIDERS:
        await cq.answer("Noma'lum provider", show_alert=True)
        return
    user_states[cq.from_user.id] = f"ai_adm_addkey_{provider}"
    await cq.message.edit_text(
        f"🔑 **{PROVIDERS[provider]['label']}** uchun API kalitni yuboring:\n\n"
        "Kalit faqat sizning bot bazangizda saqlanadi.",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="ai_admin_panel")]]),
    )
    await cq.answer()


# ---- delete key flow ----

@Client.on_callback_query(filters.regex(r"^ai_adm_del_key$"))
async def ai_adm_del_key_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    ctrl = _load_control()
    rows = []
    for p in PROVIDER_ORDER:
        meta = PROVIDERS[p]
        env_n = len(_parse_keys(os.getenv(meta["env"], "") or ""))
        keys = _provider_keys(p, ctrl)
        for i, k in enumerate(keys):
            if i < env_n:
                continue  # .env keys cannot be deleted from UI
            rows.append([InlineKeyboardButton(
                f"🗑 {meta['label']} #{i+1} {_mask_key(k)}",
                callback_data=f"ai_adm_del_{p}_{i}",
            )])
    if not rows:
        await cq.message.edit_text("🗑 O'chiriladigan saqlangan kalitlar yo'q (.env kalitlar bu yerda o'chirilmaydi).",
                                   reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 Orqaga", callback_data="ai_admin_panel")]]))
        await cq.answer()
        return
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="ai_admin_panel")])
    await cq.message.edit_text("🗑 **Kalitni o'chirish**\n\nO'chiriladigan kalitni tanlang:", reply_markup=InlineKeyboardMarkup(rows))
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ai_adm_del_(\w+)_(\d+)$"))
async def ai_adm_del_do_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    provider, idx = cq.matches[0].group(1), int(cq.matches[0].group(2))
    ctrl = _load_control()
    env_n = len(_parse_keys(os.getenv(PROVIDERS[provider]["env"], "") or ""))
    stored = ctrl.get("keys", {}).get(provider, []) or []
    si = idx - env_n
    if idx < env_n or si < 0 or si >= len(stored):
        await cq.answer("❌ Bu kalit o'chirib bo'lmaydi (.env kalit)!", show_alert=True)
        return
    removed = stored.pop(si)
    ctrl.setdefault("keys", {})[provider] = stored
    _save_control(ctrl)
    _key_cooldowns.pop(f"{provider}:{idx}", None)
    await _audit_admin(client, cq.from_user.id, cq.from_user,
                       f"AI kalit o'chirildi: {PROVIDERS[provider]['label']} #{idx+1}",
                       f"Kalit: {_mask_key(removed)}")
    await _notify_group(client, f"🗑 AI kalit o'chirildi: {PROVIDERS[provider]['label']} #{idx+1} ({_mask_key(removed)})")
    text, kb = await _render_ai_panel(client, cq.from_user.id)
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer("✅ Kalit o'chirildi")


# ---- model switch flow ----

@Client.on_callback_query(filters.regex(r"^ai_adm_models$"))
async def ai_adm_models_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔵 Gemini", callback_data="ai_adm_mod_gemini"),
         InlineKeyboardButton("🟣 Groq", callback_data="ai_adm_mod_groq")],
        [InlineKeyboardButton("🟠 OpenRouter", callback_data="ai_adm_mod_openrouter")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="ai_admin_panel")],
    ])
    await cq.message.edit_text("🤖 **Modelni o'zgartirish**\n\nProvider tanlang:", reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ai_adm_mod_(\w+)$"))
async def ai_adm_mod_provider_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    provider = cq.matches[0].group(1)
    if provider not in PROVIDERS:
        await cq.answer("Noma'lum provider", show_alert=True)
        return
    ctrl = _load_control()
    cur = _active_model(provider, ctrl)
    rows = []
    for m in PROVIDERS[provider]["presets"]:
        mark = " ✅" if m == cur else ""
        rows.append([InlineKeyboardButton(f"{m}{mark}", callback_data=f"ai_adm_setm_{provider}_{len(rows)}")])
    rows.append([InlineKeyboardButton("✏️ Boshqa (custom) model", callback_data=f"ai_adm_customm_{provider}")])
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="ai_adm_models")])
    # encode preset model names safely: store mapping in state instead
    user_states[cq.from_user.id] = f"ai_adm_modlist_{provider}"
    await cq.message.edit_text(
        f"🤖 **{PROVIDERS[provider]['label']}** — joriy: `{cur}`\n\nModel tanlang:",
        reply_markup=InlineKeyboardMarkup(rows),
    )
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ai_adm_setm_(\w+)_(\d+)$"))
async def ai_adm_setm_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    provider = cq.matches[0].group(1)
    preset_idx = int(cq.matches[0].group(2))
    presets = PROVIDERS.get(provider, {}).get("presets", [])
    if preset_idx >= len(presets):
        await cq.answer("Noto'g'ri model", show_alert=True)
        return
    model = presets[preset_idx]
    ctrl = _load_control()
    ctrl.setdefault("models", {})[provider] = model
    _save_control(ctrl)
    await _audit_admin(client, cq.from_user.id, cq.from_user,
                       f"AI model o'zgartirildi: {PROVIDERS[provider]['label']}",
                       f"Yangi model: {model}")
    await _notify_group(client, f"🤖 AI model o'zgartirildi: {PROVIDERS[provider]['label']} → `{model}`")
    text, kb = await _render_ai_panel(client, cq.from_user.id)
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer(f"✅ Model: {model}")


@Client.on_callback_query(filters.regex(r"^ai_adm_customm_(\w+)$"))
async def ai_adm_customm_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    provider = cq.matches[0].group(1)
    user_states[cq.from_user.id] = f"ai_adm_setmodel_{provider}"
    await cq.message.edit_text(
        f"✏️ **{PROVIDERS[provider]['label']}** uchun custom model nomini yuboring:",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor", callback_data="ai_admin_panel")]]),
    )
    await cq.answer()


# ---- text input handler (add key / custom model) ----

@Client.on_message(filters.private & filters.text, group=-4)
async def ai_admin_input_handler(client: Client, message: Message):
    uid = message.from_user.id
    state = user_states.get(uid, "")
    if not isinstance(state, str) or not state.startswith("ai_adm_"):
        raise ContinuePropagation
    if state == "ai_adm_chat" or state == "ai_support_chat":
        raise ContinuePropagation
    if not await can_manage_ai(uid):
        user_states.pop(uid, None)
        await message.reply_text("⛔ Sizda bu bo'lim uchun ruxsat yo'q!")
        return
    text = (message.text or "").strip()
    if text.startswith("/"):
        raise ContinuePropagation

    if state.startswith("ai_adm_addkey_"):
        provider = state.rsplit("_", 1)[-1]
        if provider not in PROVIDERS:
            user_states.pop(uid, None)
            return
        key = text.replace(" ", "")
        if len(key) < 10:
            await message.reply_text("❌ Kalit juda qisqa. To'liq API kalitni yuboring:")
            return
        warn = ""
        if provider == "gemini" and not key.startswith("AIza"):
            warn = "\n\n⚠️ **Diqqat:** Gemini kalitlari odatda `AIza` bilan boshlanadi — kalitni tekshirib oling!"
        ctrl = _load_control()
        ctrl.setdefault("keys", {}).setdefault(provider, []).append(key)
        _save_control(ctrl)
        user_states.pop(uid, None)
        await _audit_admin(client, uid, message.from_user,
                           f"AI kalit qo'shildi: {PROVIDERS[provider]['label']}",
                           f"Kalit: {_mask_key(key)}")
        await _notify_group(client, f"➕ AI kalit qo'shildi: {PROVIDERS[provider]['label']} {_mask_key(key)}")
        await message.reply_text(f"✅ **{PROVIDERS[provider]['label']}** kaliti saqlandi! 🧠{warn}", reply_markup=_AI_ADMIN_KB)
        return

    if state.startswith("ai_adm_setmodel_"):
        provider = state.rsplit("_", 1)[-1]
        if provider not in PROVIDERS:
            user_states.pop(uid, None)
            return
        model = text.strip()
        if not model or len(model) > 120 or " " in model:
            await message.reply_text("❌ Model nomi noto'g'ri. Masalan: `gemini-2.5-flash`")
            return
        ctrl = _load_control()
        ctrl.setdefault("models", {})[provider] = model
        _save_control(ctrl)
        user_states.pop(uid, None)
        await _audit_admin(client, uid, message.from_user,
                           f"AI model o'zgartirildi: {PROVIDERS[provider]['label']}",
                           f"Yangi model: {model}")
        await _notify_group(client, f"🤖 AI model o'zgartirildi: {PROVIDERS[provider]['label']} → `{model}`")
        await message.reply_text(f"✅ **{PROVIDERS[provider]['label']}** model: `{model}`", reply_markup=_AI_ADMIN_KB)
        return

    raise ContinuePropagation


# ===================== AI Bilimlar Bazasi (RAG) Management =====================

@Client.on_callback_query(filters.regex(r"^ai_adm_kb_rag$"))
async def ai_adm_kb_rag_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Sizda bu bo'lim uchun ruxsat yo'q!", show_alert=True)
        return
    
    stats = _get_kb_stats()
    text = (
        f"📚 **AI Bilimlar Bazasi (RAG)**\n\n"
        f"📄 Asosiy bazasi (vento_knowledge_base.md): **{stats['base_count']}** bo'lim ({stats['base_chars']} belgi)\n"
        f"📝 Qo'shimcha bazasi (ai_kb_custom.json): **{stats['custom_count']}** bo'lim ({stats['custom_chars']} belgi)\n"
        f"📊 Jami: **{stats['total_count']}** bo'lim ({stats['total_chars']} belgi)\n\n"
        f"Asosiy bazani o'zgartirish uchun faylni yuklab oling va qayta yuklang."
    )
    
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 Bazani yuklab olish (.md)", callback_data="ai_adm_kb_download_md")],
        [InlineKeyboardButton("📥 Bazani yuklab olish (.json)", callback_data="ai_adm_kb_download_json")],
        [InlineKeyboardButton("📤 Fayl yuklash (.txt/.md/.json)", callback_data="ai_adm_kb_upload_start")],
        [InlineKeyboardButton("🗑 Qo'shimcha bazani tozalash", callback_data="ai_adm_kb_clear_custom")],
        [InlineKeyboardButton("🔙 AI Boshqaruvi", callback_data="ai_admin_panel")],
    ])
    
    await cq.message.edit_text(text, reply_markup=kb)
    await cq.answer()


@Client.on_callback_query(filters.regex(r"^ai_adm_kb_download_md$"))
async def ai_adm_kb_download_md_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    
    stats = _get_kb_stats()
    base_sections = _load_kb_sections()
    custom_sections = _load_custom_kb()
    
    # Build merged markdown
    lines = ["# VENTO AI Bilimlar Bazasi (Merged)\n\n"]
    lines.append(f"--- Asosiy bazasi: {stats['base_count']} bo'lim ---\n\n")
    for sec in base_sections:
        lines.append(f"## {sec['title']}\n{sec['content']}\n\n")
    
    if custom_sections:
        lines.append(f"--- Qo'shimcha bazasi: {stats['custom_count']} bo'lim ---\n\n")
        for sec in custom_sections:
            lines.append(f"## {sec['title']}\n{sec['content']}\n\n")
    
    merged_md = "".join(lines)
    temp_path = os.path.join(BASE_DIR, "data", "temp_kb_merged.md")
    try:
        with open(temp_path, "w", encoding="utf-8") as f:
            f.write(merged_md)
        await cq.message.reply_document(
            temp_path,
            caption=f"📚 VENTO AI Bilimlar Bazasi (Merged) - {stats['total_count']} bo'lim",
            file_name="vento_ai_kb_merged.md"
        )
        await cq.answer("✅ .md fayl yuborildi")
    except Exception as e:
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass


@Client.on_callback_query(filters.regex(r"^ai_adm_kb_download_json$"))
async def ai_adm_kb_download_json_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    
    stats = _get_kb_stats()
    base_sections = _load_kb_sections()
    custom_sections = _load_custom_kb()
    
    merged_data = {
        "base_sections": base_sections,
        "custom_sections": custom_sections,
        "stats": stats
    }
    
    temp_path = os.path.join(BASE_DIR, "data", "temp_kb_merged.json")
    try:
        with open(temp_path, "w", encoding="utf-8") as f:
            json.dump(merged_data, f, ensure_ascii=False, indent=2)
        await cq.message.reply_document(
            temp_path,
            caption=f"📚 VENTO AI Bilimlar Bazasi (JSON) - {stats['total_count']} bo'lim",
            file_name="vento_ai_kb_merged.json"
        )
        await cq.answer("✅ .json fayl yuborildi")
    except Exception as e:
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)
    finally:
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass


@Client.on_callback_query(filters.regex(r"^ai_adm_kb_upload_start$"))
async def ai_adm_kb_upload_start_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    
    user_states[cq.from_user.id] = "ai_adm_kb_upload"
    await cq.message.edit_text(
        "📤 **Fayl yuklash (.txt/.md/.json)**\n\n"
        "Qo'shimcha bilimlar bazasi uchun faylni yuboring:\n"
        "• `.txt` / `.md` - ## Section bo'lichlari sifatida qo'shiladi\n"
        "• `.json` - list formatda `[{'title': '...', 'content': '...'}]` yoki dict formatda",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ Bekor qilish", callback_data="ai_adm_kb_rag")]])
    )
    await cq.answer()


@Client.on_message(filters.private & (filters.document | filters.text), group=-10)
async def ai_adm_kb_upload_handler(client: Client, message: Message):
    uid = message.from_user.id
    state = user_states.get(uid)
    if state != "ai_adm_kb_upload":
        raise StopPropagation
    
    if not await can_manage_ai(uid):
        user_states.pop(uid, None)
        await message.reply_text("⛔ Sizda bu bo'lim uchun ruxsat yo'q!")
        return
    
    user_states.pop(uid, None)
    new_entries = []
    
    try:
        if message.document:
            file_ext = message.document.file_name.split(".")[-1].lower() if message.document.file_name else ""
            if file_ext not in ("txt", "md", "json"):
                await message.reply_text("❌ Faqat .txt, .md yoki .json fayllar qabul qilinadi!")
                return
            
            temp_path = os.path.join(BASE_DIR, f"data/temp_upload_{uid}.{file_ext}")
            await message.download(temp_path)
            
            with open(temp_path, "r", encoding="utf-8") as f:
                content = f.read()
            
            os.remove(temp_path)
            
            if file_ext == "json":
                data = json.loads(content)
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and "title" in item and "content" in item:
                            new_entries.append(item)
                elif isinstance(data, dict):
                    for title, cont in data.items():
                        if isinstance(cont, str):
                            new_entries.append({"title": title, "content": cont})
            else:  # txt or md
                lines = content.splitlines()
                current_title = None
                current_content = []
                for line in lines:
                    if line.startswith("## "):
                        if current_title is not None:
                            full_text = "\n".join(current_content).strip()
                            if full_text:
                                new_entries.append({"title": current_title, "content": full_text})
                        current_title = line[3:].strip()
                        current_content = []
                    elif current_title is not None:
                        current_content.append(line)
                if current_title is not None:
                    full_text = "\n".join(current_content).strip()
                    if full_text:
                        new_entries.append({"title": current_title, "content": full_text})
        
        elif message.text:
            text = message.text.strip()
            lines = text.splitlines()
            current_title = None
            current_content = []
            for line in lines:
                if line.startswith("## "):
                    if current_title is not None:
                        full_text = "\n".join(current_content).strip()
                        if full_text:
                            new_entries.append({"title": current_title, "content": full_text})
                    current_title = line[3:].strip()
                    current_content = []
                elif current_title is not None:
                    current_content.append(line)
            if current_title is not None:
                full_text = "\n".join(current_content).strip()
                if full_text:
                    new_entries.append({"title": current_title, "content": full_text})
        
        if not new_entries:
            await message.reply_text("⚠️ Hech qanday bo'lim topilmadi. ## Section formatidan foydalaning.")
            return
        
        # Append to custom KB
        existing = _load_custom_kb()
        merged = existing + new_entries
        with open(KB_CUSTOM_PATH, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
        
        stats = _get_kb_stats()
        await message.reply_text(
            f"✅ **{len(new_entries)}** ta bo'lim qo'shildi!\n\n"
            f"📊 Yangi statistika:\n"
            f"• Qo'shimcha bazasi: {stats['custom_count']} bo'lim\n"
            f"• Jami: {stats['total_count']} bo'lim",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("📚 AI Bilimlar Bazasi", callback_data="ai_adm_kb_rag")]])
        )
        
    except json.JSONDecodeError:
        await message.reply_text("❌ JSON format noto'g'ri!")
    except Exception as e:
        logger.error(f"KB upload error: {e}")
        await message.reply_text(f"❌ Xatolik: {e}")


@Client.on_callback_query(filters.regex(r"^ai_adm_kb_clear_custom$"))
async def ai_adm_kb_clear_custom_cb(client: Client, cq: CallbackQuery):
    if not await can_manage_ai(cq.from_user.id):
        await cq.answer("⛔ Ruxsat yo'q!", show_alert=True)
        return
    
    try:
        if os.path.exists(KB_CUSTOM_PATH):
            os.remove(KB_CUSTOM_PATH)
        await cq.answer("✅ Qo'shimcha bazani tozalandi", show_alert=True)
    except Exception as e:
        await cq.answer(f"❌ Xatolik: {e}", show_alert=True)
    
    # Refresh KB RAG panel
    stats = _get_kb_stats()
    text = (
        f"📚 **AI Bilimlar Bazasi (RAG)**\n\n"
        f"📄 Asosiy bazasi (vento_knowledge_base.md): **{stats['base_count']}** bo'lim ({stats['base_chars']} belgi)\n"
        f"📝 Qo'shimcha bazasi (ai_kb_custom.json): **{stats['custom_count']}** bo'lim ({stats['custom_chars']} belgi)\n"
        f"📊 Jami: **{stats['total_count']}** bo'lim ({stats['total_chars']} belgi)\n\n"
        f"Asosiy bazani o'zgartirish uchun faylni yuklab oling va qayta yuklang."
    )
    
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 Bazani yuklab olish (.md)", callback_data="ai_adm_kb_download_md")],
        [InlineKeyboardButton("📥 Bazani yuklab olish (.json)", callback_data="ai_adm_kb_download_json")],
        [InlineKeyboardButton("📤 Fayl yuklash (.txt/.md/.json)", callback_data="ai_adm_kb_upload_start")],
        [InlineKeyboardButton("🗑 Qo'shimcha bazani tozalash", callback_data="ai_adm_kb_clear_custom")],
        [InlineKeyboardButton("🔙 AI Boshqaruvi", callback_data="ai_admin_panel")],
    ])
    
    await cq.message.edit_text(text, reply_markup=kb)


@Client.on_message(filters.private & filters.command(["bye"], prefixes=["/"]), group=-2)
async def ai_support_bye_cmd(client, message):
    uid = getattr(message.from_user, "id", None)
    if not uid or user_states.get(uid) != "ai_support_chat":
        return
    user_states.pop(uid, None)
    await message.reply_text("👋 Suhbat yakunlandi! Istalgan vaqt yana 🤖 AI Yordamchi orqali murojaat qilishingiz mumkin.")
    raise StopPropagation
