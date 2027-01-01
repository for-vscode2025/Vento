"""
Calculator Plugin - Interactive keypad, AST math evaluator, currency converter, and Vision API client.
"""

import ast
import operator
import re
import base64
import logging
import time
from typing import Optional, Dict, Any
import aiohttp
import asyncio
import io

from pyrogram import Client, filters, ContinuePropagation
from pyrogram.enums import ParseMode
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from pyrogram.errors import FloodWait, MessageNotModified
from config import user_states, is_admin
from database import get_calc_enabled, get_calc_api_base_url, get_calc_api_model, get_calc_api_key

logger = logging.getLogger(__name__)

# Safe AST operators mapping
SAFE_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}

SAFE_FUNCTIONS = {
    'abs': abs,
    'round': round,
    'min': min,
    'max': max,
    'sum': sum,
    'pow': pow,
}


def safe_eval(expr: str) -> tuple[bool, str]:
    """
    Safely evaluate a mathematical expression using AST.
    Returns (success, result_or_error).
    """
    try:
        # Remove whitespace
        expr = expr.strip()
        if not expr:
            return False, "Bo'sh ifoda"
        
        # Parse the expression
        node = ast.parse(expr, mode='eval')
        
        # Check for unsafe nodes
        for child in ast.walk(node):
            if isinstance(child, (ast.Import, ast.ImportFrom, ast.Call)):
                # Allow only safe function calls
                if isinstance(child, ast.Call):
                    if isinstance(child.func, ast.Name):
                        if child.func.id not in SAFE_FUNCTIONS:
                            return False, f"Ruxsat berilmagan funksiya: {child.func.id}"
                else:
                    return False, "Xavfli amal topildi"
            elif isinstance(child, (ast.Attribute, ast.Subscript)):
                return False, "Xavfli amal topildi"
        
        # Evaluate safely
        def _eval(node):
            if isinstance(node, ast.Num):
                return node.n
            elif isinstance(node, ast.Constant):
                return node.value
            elif isinstance(node, ast.BinOp):
                left = _eval(node.left)
                right = _eval(node.right)
                op_type = type(node.op)
                if op_type in SAFE_OPERATORS:
                    return SAFE_OPERATORS[op_type](left, right)
                else:
                    raise ValueError(f"Ruxsat berilmagan operator: {op_type}")
            elif isinstance(node, ast.UnaryOp):
                operand = _eval(node.operand)
                op_type = type(node.op)
                if op_type in SAFE_OPERATORS:
                    return SAFE_OPERATORS[op_type](operand)
                else:
                    raise ValueError(f"Ruxsat berilmagan unary operator: {op_type}")
            elif isinstance(node, ast.Name):
                if node.id in SAFE_FUNCTIONS:
                    return SAFE_FUNCTIONS[node.id]
                else:
                    raise ValueError(f"Ruxsat berilmagan o'zgaruvchi: {node.id}")
            elif isinstance(node, ast.Expression):
                return _eval(node.body)
            elif isinstance(node, ast.Call):
                func = _eval(node.func)
                args = [_eval(arg) for arg in node.args]
                return func(*args)
            else:
                raise TypeError(f"Qo'llab-quvvatlanmaydigan node: {type(node)}")
        
        result = _eval(node)
        
        # Format result
        if isinstance(result, float):
            if result.is_integer():
                return True, str(int(result))
            return True, f"{result:.10g}".rstrip('0').rstrip('.') if '.' in f"{result:.10g}" else f"{result:.10g}"
        return True, str(result)
        
    except ZeroDivisionError:
        return False, "Nolga bo'lish mumkin emas"
    except ValueError as e:
        return False, str(e)
    except Exception as e:
        logger.error(f"Calculator eval error: {e}")
        return False, "Xatolik yuz berdi"


# Currency converter using CBU.uz
CBU_API_URL = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/"

_CURRENCY_CACHE = {}
_CURRENCY_CACHE_TIME = 0
_CACHE_TTL = 3600  # 1 hour


async def fetch_cbu_rates() -> Dict[str, float]:
    """Fetch currency rates from CBU.uz API."""
    global _CURRENCY_CACHE, _CURRENCY_CACHE_TIME
    now = asyncio.get_event_loop().time()
    
    if _CURRENCY_CACHE and (now - _CURRENCY_CACHE_TIME) < _CACHE_TTL:
        return _CURRENCY_CACHE
    
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(CBU_API_URL, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    rates = {}
                    for item in data:
                        code = item.get('Ccy')
                        rate = item.get('Rate')
                        if code and rate:
                            try:
                                rates[code] = float(rate)
                            except ValueError:
                                continue
                    _CURRENCY_CACHE = rates
                    _CURRENCY_CACHE_TIME = now
                    return rates
    except Exception as e:
        logger.error(f"CBU API error: {e}")
    
    return _CURRENCY_CACHE if _CURRENCY_CACHE else {}


async def convert_currency(amount: float, from_curr: str, to_curr: str) -> tuple[bool, str]:
    """
    Convert currency using CBU.uz rates.
    Supports: USD, EUR, RUB ⇄ UZS
    """
    rates = await fetch_cbu_rates()
    
    # Normalize currency codes
    from_curr = from_curr.upper().strip()
    to_curr = to_curr.upper().strip()
    
    if from_curr == to_curr:
        return True, f"{amount:.2f} {from_curr}"
    
    # Get rates
    usd_rate = rates.get('USD', 0)
    eur_rate = rates.get('EUR', 0)
    rub_rate = rates.get('RUB', 0)
    
    if not usd_rate:
        return False, "Valyuta kurslari olinmadi"
    
    # Convert to UZS first
    if from_curr == 'USD':
        uzs_amount = amount * usd_rate
    elif from_curr == 'EUR':
        uzs_amount = amount * eur_rate
    elif from_curr == 'RUB':
        uzs_amount = amount * rub_rate
    elif from_curr == 'UZS':
        uzs_amount = amount
    else:
        return False, f"Qo'llab-quvvatlanmaydigan valyuta: {from_curr}"
    
    # Convert from UZS to target
    if to_curr == 'UZS':
        result = uzs_amount
    elif to_curr == 'USD':
        result = uzs_amount / usd_rate
    elif to_curr == 'EUR':
        result = uzs_amount / eur_rate
    elif to_curr == 'RUB':
        result = uzs_amount / rub_rate
    else:
        return False, f"Qo'llab-quvvatlanmaydigan valyuta: {to_curr}"
    
    return True, f"{result:.2f} {to_curr}"


# Vision API client with mode support
async def solve_from_image(image_data: bytes, mode: str = "short") -> tuple[bool, str, Optional[bytes]]:
    """
    Solve math problem from image using Vision API or pytesseract fallback.
    mode: "short" for answer only, "detailed" for step-by-step explanation
    Returns (success, text_response, image_bytes_or_None)
    """
    base_url = await get_calc_api_base_url()
    api_key = await get_calc_api_key()
    model = await get_calc_api_model()
    
    # Build prompt based on mode
    if mode == "short":
        prompt = (
            "Return ONLY the final numeric or symbolic answer. "
            "Do NOT include steps, explanations, words, or restatements — "
            "output ONLY the final answer itself."
        )
        max_tokens = 100
    else:  # detailed
        prompt = (
            "Explain the solution step-by-step in Uzbek language. "
            "Use clean Unicode math symbols: √, ², ³, ÷, ×, π, ≈, ≤, ≥, ∫, ∑ "
            "instead of raw LaTeX tags like $...$. "
            "For complex fractions, roots, integrals, or equations, describe them clearly "
            "using Unicode symbols so they are readable in plain text."
        )
        max_tokens = 2000
    
    # Try Vision API first
    if base_url and api_key and model:
        try:
            base64_image = base64.b64encode(image_data).decode('utf-8')
            endpoint = f"{base_url.rstrip('/')}/chat/completions"
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json"
            }
            payload = {
                "model": model,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}
                            }
                        ]
                    }
                ],
                "max_tokens": max_tokens
            }
            
            async with aiohttp.ClientSession() as session:
                async with session.post(endpoint, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        content = data.get('choices', [{}])[0].get('message', {}).get('content', '').strip()
                        if content:
                            # For detailed mode, try to render formula image if LaTeX detected
                            if mode == "detailed" and "$" in content:
                                image_bytes = render_formula_image(content)
                                return True, content, image_bytes
                            return True, content, None
                    else:
                        logger.error(f"Vision API error: {resp.status}")
        except Exception as e:
            logger.error(f"Vision API error: {e}")
    
    # Fallback to pytesseract
    try:
        import pytesseract
        from PIL import Image
        
        image = Image.open(io.BytesIO(image_data))
        text = pytesseract.image_to_string(image)
        text = text.strip()
        text = re.sub(r'[^\d+\-*/().%\s]', '', text)
        
        if text:
            success, result = safe_eval(text)
            if success:
                return True, f"OCR natija: {result}", None
            return False, f"OCR natija: {text}", None
        
        return False, "Rasmdan matn o'qib bo'lmadi", None
        
    except ImportError:
        return False, "pytesseract o'rnatilmagan", None
    except Exception as e:
        logger.error(f"pytesseract error: {e}")
        return False, "Xatolik yuz berdi", None


def render_formula_image(latex_text: str) -> Optional[bytes]:
    """Render LaTeX formula to high-DPI PNG using matplotlib mathtext."""
    try:
        import matplotlib.pyplot as plt
        import matplotlib
        matplotlib.use('Agg')
        
        # Extract LaTeX content between $...$
        matches = re.findall(r'\$(.+?)\$', latex_text)
        if not matches:
            return None
        
        # Create figure with high DPI
        fig, ax = plt.subplots(figsize=(10, 2), dpi=150)
        ax.axis('off')
        
        # Render each formula
        y_pos = 0.8
        for formula in matches[:3]:  # Max 3 formulas
            ax.text(0.1, y_pos, f"${formula}$", fontsize=16, usetex=True)
            y_pos -= 0.3
        
        plt.tight_layout()
        buf = io.BytesIO()
        plt.savefig(buf, format='png', bbox_inches='tight', dpi=150)
        plt.close(fig)
        buf.seek(0)
        return buf.getvalue()
        
    except Exception as e:
        logger.error(f"Formula render error: {e}")
        return None


# Calculator keypad layout
CALC_KEYPAD = [
    ["C", "⌫", "%", "÷"],
    ["7", "8", "9", "×"],
    ["4", "5", "6", "-"],
    ["1", "2", "3", "+"],
    ["00", "0", ".", "="],
]


def build_calc_keyboard(expression: str = "") -> InlineKeyboardMarkup:
    """Build the calculator inline keypad."""
    rows = []
    
    for row in CALC_KEYPAD:
        buttons = []
        for btn in row:
            callback_data = f"calc_btn_{btn}"
            buttons.append(InlineKeyboardButton(btn, callback_data=callback_data))
        rows.append(buttons)
    
    # Add currency converter and vision buttons
    rows.append([InlineKeyboardButton("💱 Valyuta kursi (UZS)", callback_data="calc_currency")])
    rows.append([InlineKeyboardButton("📷 Rasmdan yechish (AI)", callback_data="calc_vision")])
    rows.append([InlineKeyboardButton("🔙 Orqaga", callback_data="calc_clear")])
    
    return InlineKeyboardMarkup(rows)


def build_currency_keyboard() -> InlineKeyboardMarkup:
    """Build currency converter keyboard."""
    rows = [
        [InlineKeyboardButton("USD → UZS", callback_data="curr_usd_uzs")],
        [InlineKeyboardButton("EUR → UZS", callback_data="curr_eur_uzs")],
        [InlineKeyboardButton("RUB → UZS", callback_data="curr_rub_uzs")],
        [InlineKeyboardButton("UZS → USD", callback_data="curr_uzs_usd")],
        [InlineKeyboardButton("UZS → EUR", callback_data="curr_uzs_eur")],
        [InlineKeyboardButton("UZS → RUB", callback_data="curr_uzs_rub")],
        [InlineKeyboardButton("🔙 Orqaga", callback_data="calc_main")],
    ]
    return InlineKeyboardMarkup(rows)


# User calculator state
_calc_states = {}  # user_id -> {"expression": str, "mode": "main"|"currency"|"vision"|"vision_mode", "calc_msg_id": int, "history": list, "vision_last_request": float}

_VISION_COOLDOWN = 15  # seconds


def get_calc_state(uid: int) -> dict:
    if uid not in _calc_states:
        _calc_states[uid] = {"expression": "", "mode": "main", "calc_msg_id": None, "history": [], "vision_last_request": 0}
    return _calc_states[uid]


def clear_calc_state(uid: int):
    _calc_states.pop(uid, None)


def add_to_history(uid: int, expr: str, result: str):
    """Add calculation to history (max 5 entries)."""
    state = get_calc_state(uid)
    state["history"].append({"expr": expr, "result": result})
    if len(state["history"]) > 5:
        state["history"].pop(0)


def format_history(uid: int) -> str:
    """Format history block."""
    state = get_calc_state(uid)
    if not state["history"]:
        return ""
    lines = ["\n📜 Tarix:"]
    for h in state["history"]:
        lines.append(f"  {h['expr']} = {h['result']}")
    return "\n".join(lines)


# Command handlers
@Client.on_message(filters.command("calc") & filters.private)
async def calc_command(client: Client, message: Message):
    """Handle /calc command."""
    if not await get_calc_enabled():
        await message.reply_text("⛔ Kalkulyator o'chirilgan.")
        return
    
    expr = message.text.split(None, 1)[1] if len(message.text.split()) > 1 else ""
    
    if expr:
        success, result = safe_eval(expr)
        if success:
            await message.reply_text(f"🧮 **{expr} = {result}**")
        else:
            await message.reply_text(f"❌ {result}")
    else:
        # Show calculator keypad
        uid = message.from_user.id
        state = get_calc_state(uid)
        state["expression"] = ""
        state["mode"] = "main"
        state["history"] = []
        
        text = "🧮 **Kalkulyator**\n\n`0`"
        msg = await message.reply_text(text, reply_markup=build_calc_keyboard(), parse_mode=ParseMode.MARKDOWN)
        state["calc_msg_id"] = msg.id


@Client.on_message(filters.text & filters.private & filters.regex(r"^\.calc\s+.+"))
async def dot_calc_command(client: Client, message: Message):
    """Handle .calc <expr> command."""
    if not await get_calc_enabled():
        return
    
    expr = message.text[6:].strip()
    success, result = safe_eval(expr)
    
    if success:
        await message.reply_text(f"🧮 {result}")
    else:
        await message.reply_text(f"❌ {result}")


# Text input handler for calculator mode (self-editing window)
@Client.on_message(filters.private & filters.text, group=-10)
async def calc_text_input_handler(client: Client, message: Message):
    """Handle text input while in calculator mode."""
    uid = message.from_user.id

    # Never hijack input while another wizard/flow owns user_states
    # (hol_bday_wiz, adm_*, paybot_*, sec_waiting_msg, etc.)
    other_state = user_states.get(uid)
    if other_state:
        raise ContinuePropagation

    # Only consume text when the calculator window is actually open
    # (calc_msg_id is set by show_calculator / keypad usage). Do NOT
    # auto-create state for arbitrary users.
    if uid not in _calc_states:
        raise ContinuePropagation
    state = _calc_states[uid]
    if state.get("mode") != "main" or not state.get("calc_msg_id"):
        raise ContinuePropagation

    if not await get_calc_enabled():
        raise ContinuePropagation

    # Date-like strings (DD.MM.YYYY / DD.MM) are never math — let other
    # flows (birthday wizard, drop codes, PINs) handle them.
    text = message.text.strip()
    if re.fullmatch(r"\d{1,2}\.\d{1,2}(?:\.\d{2,4})?", text):
        raise ContinuePropagation

    # Check if message looks like a math expression
    if not re.match(r'^[\d\s\+\-\*/().%\^]+$', text):
        raise ContinuePropagation
    
    # Evaluate expression
    success, result = safe_eval(text)
    
    if success:
        # Add to history
        add_to_history(uid, text, result)
        
        # Update the single calculator message
        calc_msg_id = state.get("calc_msg_id")
        if calc_msg_id:
            try:
                display = result if result else "0"
                history_block = format_history(uid)
                text = f"🧮 **Kalkulyator**\n\n`{display}`{history_block}"
                await client.edit_message_text(
                    message.chat.id,
                    calc_msg_id,
                    text,
                    reply_markup=build_calc_keyboard(),
                    parse_mode=ParseMode.MARKDOWN
                )
                state["expression"] = result
            except Exception as e:
                logger.error(f"Edit calc message error: {e}")
        else:
            # Fallback: send new message
            display = result if result else "0"
            history_block = format_history(uid)
            text = f"🧮 **Kalkulyator**\n\n`{display}`{history_block}"
            msg = await message.reply_text(text, reply_markup=build_calc_keyboard(), parse_mode=ParseMode.MARKDOWN)
            state["calc_msg_id"] = msg.id
            state["expression"] = result
    else:
        # Show error in alert
        try:
            await message.reply_text(f"❌ {result}")
        except:
            pass
    
    # Delete user's message to avoid clutter
    try:
        await message.delete()
    except:
        pass


# Callback handlers
@Client.on_callback_query(filters.regex(r"^calc_btn_"))
async def calc_button_handler(client: Client, cq: CallbackQuery):
    """Handle calculator keypad button presses."""
    if not await get_calc_enabled():
        await cq.answer("⛔ Kalkulyator o'chirilgan.", show_alert=True)
        return
    
    uid = cq.from_user.id
    state = get_calc_state(uid)
    btn = cq.data.split("_", 2)[2]
    
    expr = state["expression"]
    
    if btn == "C":
        expr = ""
        state["history"] = []
    elif btn == "⌫":
        expr = expr[:-1]
    elif btn == "=":
        if expr:
            success, result = safe_eval(expr)
            if success:
                add_to_history(uid, expr, result)
                expr = result
            else:
                await cq.answer(f"❌ {result}", show_alert=True)
                return
    elif btn == "%":
        if expr:
            try:
                val = float(expr)
                expr = str(val / 100)
            except ValueError:
                pass
    elif btn in {"÷", "×", "-", "+", "."}:
        expr += btn
    else:  # Numbers
        expr += btn
    
    state["expression"] = expr
    
    display = expr if expr else "0"
    history_block = format_history(uid)
    text = f"🧮 **Kalkulyator**\n\n`{display}`{history_block}"
    await cq.message.edit_text(text, reply_markup=build_calc_keyboard(), parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_currency"))
async def calc_currency_handler(client: Client, cq: CallbackQuery):
    """Handle currency converter button."""
    uid = cq.from_user.id
    state = get_calc_state(uid)
    state["mode"] = "currency"
    
    text = "💱 **Valyuta kursi (UZS)**\n\nKonvertatsiya uchun valyutani tanlang:"
    await cq.message.edit_text(text, reply_markup=build_currency_keyboard(), parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^curr_"))
async def currency_convert_handler(client: Client, cq: CallbackQuery):
    """Handle currency conversion."""
    parts = cq.data.split("_")
    from_curr = parts[1].upper()
    to_curr = parts[2].upper()
    
    # Default amount (1 for foreign to UZS, 10000 for UZS to foreign)
    if to_curr == "UZS":
        amount = 1.0
    else:
        amount = 10000.0
    
    success, result = await convert_currency(amount, from_curr, to_curr)
    
    if success:
        text = f"💱 **Valyuta kursi**\n\n{amount} {from_curr} = {result}"
    else:
        text = f"💱 **Valyuta kursi**\n\n❌ {result}"
    
    await cq.message.edit_text(text, reply_markup=build_currency_keyboard(), parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_vision"))
async def calc_vision_handler(client: Client, cq: CallbackQuery):
    """Handle vision calculator button - show warning and mode selection."""
    uid = cq.from_user.id
    state = get_calc_state(uid)
    state["mode"] = "vision"
    state["awaiting_mode"] = True
    state["vision_mode"] = None  # Clear previous mode
    
    text = (
        "⚠️ Diqqat: Rasmdan misol yechish Sun'iy Intellekt (AI) yordamida ishlaydi "
        "va ba'zan xato qilishi mumkin. Iltimos, tez-tez ketma-ket so'rov yubormang — "
        "faqat muhim va murakkab misollarni yuboring!"
    )
    
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("📝 Yechilishi bilan (To'liq)", callback_data="calc_vision_detailed")],
        [InlineKeyboardButton("⚡ Faqat javob (Qisqa)", callback_data="calc_vision_short")],
        [InlineKeyboardButton("⬅️ Orqaga", callback_data="calc_main")]
    ])
    
    try:
        await cq.message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    except MessageNotModified:
        pass
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_vision_(detailed|short)"))
async def calc_vision_mode_handler(client: Client, cq: CallbackQuery):
    """Handle vision mode selection."""
    uid = cq.from_user.id
    state = get_calc_state(uid)
    mode = cq.data.split("_")[-1]
    state["vision_mode"] = mode
    state["awaiting_mode"] = False
    
    if mode == "detailed":
        text = "✅ Rejim tanlandi: 📝 Yechilishi bilan (To'liq)\n\nEndi misol yoki masalaning rasmini yuboring — to'liq bosqichma-bosqich yechimi bilan ko'rsatiladi."
    else:  # short
        text = "✅ Rejim tanlandi: ⚡ Faqat javob (Qisqa)\n\nEndi misolning rasmini yuboring — faqat yakuniy javobning o'zi chiqariladi."
    
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ Orqaga", callback_data="calc_vision")]
    ])
    
    try:
        await cq.message.edit_text(text, reply_markup=keyboard, parse_mode=ParseMode.MARKDOWN)
    except MessageNotModified:
        pass
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_main"))
async def calc_main_handler(client: Client, cq: CallbackQuery):
    """Return to main calculator."""
    uid = cq.from_user.id
    state = get_calc_state(uid)
    state["mode"] = "main"
    state["expression"] = ""
    
    display = "0"
    history_block = format_history(uid)
    text = f"🧮 **Kalkulyator**\n\n`{display}`{history_block}"
    await cq.message.edit_text(text, reply_markup=build_calc_keyboard(), parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


@Client.on_callback_query(filters.regex("^calc_clear"))
async def calc_clear_handler(client: Client, cq: CallbackQuery):
    """Clear calculator and return to main."""
    uid = cq.from_user.id
    clear_calc_state(uid)
    user_states.pop(uid, None)
    
    text = "🧮 **Kalkulyator**\n\n`0`"
    await cq.message.edit_text(text, reply_markup=build_calc_keyboard(), parse_mode=ParseMode.MARKDOWN)
    await cq.answer()


# Photo handler for vision calculator
@Client.on_message(filters.private & filters.photo, group=-8)
async def calc_photo_handler(client: Client, message: Message):
    """Handle photo for vision calculator."""
    uid = message.from_user.id
    calc_state = get_calc_state(uid)
    
    # Check if user is in vision mode
    if calc_state.get("mode") != "vision":
        return
    
    # Check if mode is selected
    vision_mode = calc_state.get("vision_mode")
    if vision_mode is None or calc_state.get("awaiting_mode", False):
        await message.reply_text("⚠️ Avval yuqoridagi tugmalardan javob formatini (`📝 Yechilishi bilan` yoki `⚡ Faqat javob`) tanlang!")
        await message.stop_propagation()
        return
    
    # Update cooldown
    calc_state["vision_last_request"] = time.time()
    
    # Download photo
    try:
        async with client:
            file = await client.download_media(message.photo.file_id, in_memory=True)
        
        if file:
            success, result, image_bytes = await solve_from_image(file.getvalue(), vision_mode)
            
            if success:
                if image_bytes:
                    # Send text + formula image
                    await message.reply_photo(
                        photo=image_bytes,
                        caption=f"📷 **Rasmdan yechish**\n\n{result}",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("🧮 Kalkulyatorga qaytish", callback_data="calc_main")]
                        ]),
                        parse_mode=ParseMode.MARKDOWN
                    )
                else:
                    await message.reply_text(
                        f"📷 **Rasmdan yechish**\n\n✅ Javob: **{result}**",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("🧮 Kalkulyatorga qaytish", callback_data="calc_main")]
                        ]),
                        parse_mode=ParseMode.MARKDOWN
                    )
            else:
                await message.reply_text(
                    f"📷 **Rasmdan yechish**\n\n❌ {result}",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("🧮 Kalkulyatorga qaytish", callback_data="calc_main")]
                    ]),
                    parse_mode=ParseMode.MARKDOWN
                )
        else:
            await message.reply_text("❌ Rasmni yuklab bo'lmadi")
            
    except Exception as e:
        logger.error(f"Calculator photo error: {e}")
        await message.reply_text("❌ Xatolik yuz berdi")
    
    await message.stop_propagation()


# Export function for menu integration
async def show_calculator(client: Client, message: Message):
    """Show calculator keypad (called from menu)."""
    if not await get_calc_enabled():
        await message.reply_text("⛔ Kalkulyator o'chirilgan.")
        return
    
    uid = message.from_user.id
    state = get_calc_state(uid)
    state["expression"] = ""
    state["mode"] = "main"
    state["history"] = []
    
    text = "🧮 **Kalkulyator**\n\n`0`"
    msg = await message.reply_text(text, reply_markup=build_calc_keyboard())
    state["calc_msg_id"] = msg.id


@Client.on_message(filters.private & filters.text & filters.regex("^🧮 Kalkulyator$"), group=-5)
async def calculator_menu_handler(client: Client, message: Message):
    """Handle calculator menu button."""
    await show_calculator(client, message)
    await message.stop_propagation()
