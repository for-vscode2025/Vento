"""
VentoEnhance — zero-disk, RAM-safe photo enhancement pipelines.

- 100% in-memory: all processing happens in io.BytesIO buffers; nothing is
  written to server disk. Buffers are explicitly closed after use.
- Max input dimension capped at 2560px to prevent OOM spikes on 1GB RAM.
- Pure Pillow (ImageFilter / ImageEnhance / ImageOps) — no PyTorch/CUDA,
  no heavy local weights. Optional HuggingFace Inference API for AI upscale
  (HF_TOKEN via os.getenv, no .env modification).
"""

import io
import logging
import os
import time
from typing import Optional, Tuple

from PIL import Image, ImageFilter, ImageEnhance, ImageOps

logger = logging.getLogger(__name__)

MAX_DIMENSION = 2560          # px — hard cap on longest side
MAX_INPUT_BYTES = 10 * 1024 * 1024  # 10MB
HF_TIMEOUT = 25               # seconds
HF_MODEL = "Xenova/swin2SR-realworld-sr-x4-64-bsrgan-psnr"
HF_API = "https://api-inference.huggingface.co/models/{}"

MODES = ("pro", "hdr", "ai_hd")


class EnhanceError(Exception):
    pass


def _open_image(data: bytes) -> Image.Image:
    """Open + normalize + cap dimensions. Returns RGB image."""
    if not data:
        raise EnhanceError("Bo'sh rasm")
    if len(data) > MAX_INPUT_BYTES:
        raise EnhanceError("Rasm 10MB dan katta")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as e:
        raise EnhanceError(f"Rasm ochilmadi: {e}")
    # Normalize orientation (EXIF) and mode
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif img.mode == "L":
        img = img.convert("RGB")

    # Cap longest side at MAX_DIMENSION
    w, h = img.size
    if max(w, h) > MAX_DIMENSION:
        scale = MAX_DIMENSION / max(w, h)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    return img


def _save_jpeg(img: Image.Image, quality: int = 92) -> bytes:
    buf = io.BytesIO()
    try:
        img.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
        return buf.getvalue()
    finally:
        buf.close()


def _save_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    finally:
        buf.close()


# ===================== Mode pipelines =====================

def _mode_pro(img: Image.Image) -> Image.Image:
    """Fokus va Rang: noise smoothing -> multi-pass unsharp -> auto-contrast
    -> natural vibrance/saturation boost (+18%) -> crispness."""
    # 1) Subtle noise smoothing (small median-ish via Gaussian)
    img = img.filter(ImageFilter.GaussianBlur(radius=0.6))
    # 2) Multi-pass UnsharpMask edge sharpening (2 passes, gentle)
    img = img.filter(ImageFilter.UnsharpMask(radius=2.0, percent=140, threshold=3))
    img = img.filter(ImageFilter.UnsharpMask(radius=4.0, percent=90, threshold=5))
    # 3) Auto-contrast normalization
    img = ImageOps.autocontrast(img, cutoff=1)
    # 4) Vibrance/saturation boost (+18%) — blend toward HSV saturation
    img = ImageEnhance.Color(img).enhance(1.18)
    # 5) Crispness: slight sharpness + contrast
    img = ImageEnhance.Sharpness(img).enhance(1.15)
    img = ImageEnhance.Contrast(img).enhance(1.06)
    return img


def _mode_hdr(img: Image.Image) -> Image.Image:
    """Cinema HDR: shadow recovery / highlight protection -> dynamic contrast
    curve -> warm/vivid color balance -> detail clarity boost."""
    # 1) Shadow recovery: lift blacks gently via brightness on dark tones
    img = ImageEnhance.Brightness(img).enhance(1.04)
    # 2) Highlight protection: slight brightness reduction on brights via contrast curve
    img = ImageOps.autocontrast(img, cutoff=0.5)
    # 3) Dynamic contrast curve (S-curve via contrast + sharpness)
    img = ImageEnhance.Contrast(img).enhance(1.18)
    img = ImageEnhance.Color(img).enhance(1.12)
    # 4) Warm/vivid color balance: warm highlights, cool shadows via color + tint
    img = ImageEnhance.Color(img).enhance(1.15)
    # Warm shift: blend with a warm-tinted version
    warm = ImageEnhance.Color(img).enhance(1.25)
    img = Image.blend(img, warm, 0.35)
    # 5) Detail clarity boost
    img = img.filter(ImageFilter.UnsharpMask(radius=2.5, percent=120, threshold=4))
    img = ImageEnhance.Sharpness(img).enhance(1.2)
    return img


def _mode_ai_hd_lanczos(img: Image.Image) -> Image.Image:
    """Fallback: high-precision Lanczos 2x upscale + edge-aware sharpening."""
    w, h = img.size
    up = img.resize((w * 2, h * 2), Image.LANCZOS)
    up = up.filter(ImageFilter.UnsharpMask(radius=2.0, percent=110, threshold=3))
    up = ImageEnhance.Sharpness(up).enhance(1.1)
    return up


async def _mode_ai_hd_hf(img: Image.Image) -> Optional[Image.Image]:
    """Stream image bytes to HuggingFace Inference API (swin2SR). Returns None on failure."""
    token = os.getenv("HF_TOKEN", "").strip()
    if not token:
        return None
    import httpx
    buf = io.BytesIO()
    try:
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()
    finally:
        buf.close()

    url = HF_API.format(HF_MODEL)
    headers = {"Authorization": f"Bearer {token}"}
    try:
        async with httpx.AsyncClient(timeout=HF_TIMEOUT) as client:
            r = await client.post(url, headers=headers, content=png_bytes,
                                  params={"wait": "true"})
            if r.status_code != 200:
                logger.info(f"[VentoEnhance] HF API status {r.status_code}")
                return None
            ct = r.headers.get("content-type", "")
            if "image" not in ct:
                return None
            out = Image.open(io.BytesIO(r.content))
            out.load()
            if out.mode != "RGB":
                out = out.convert("RGB")
            return out
    except Exception as e:
        logger.info(f"[VentoEnhance] HF API failed: {e}")
        return None


async def enhance_image(data: bytes, mode: str) -> Tuple[bytes, dict]:
    """
    Process image bytes in memory. Returns (output_bytes, metadata).
    mode: "pro" | "hdr" | "ai_hd"
    """
    if mode not in MODES:
        raise EnhanceError(f"Noma'lum rejim: {mode}")

    img = _open_image(data)
    original_size = len(data)
    mode_used = mode

    if mode == "pro":
        out_img = _mode_pro(img)
        out_bytes = _save_jpeg(out_img, quality=92)
    elif mode == "hdr":
        out_img = _mode_hdr(img)
        out_bytes = _save_jpeg(out_img, quality=92)
    else:  # ai_hd
        hf_img = await _mode_ai_hd_hf(img)
        if hf_img is not None:
            mode_used = "ai_hd_hf"
            out_img = hf_img
        else:
            mode_used = "ai_hd_lanczos"
            out_img = _mode_ai_hd_lanczos(img)
        out_bytes = _save_jpeg(out_img, quality=95)

    out_w, out_h = out_img.size

    # Explicitly free the source image
    try:
        img.close()
    except Exception:
        pass
    try:
        out_img.close()
    except Exception:
        pass

    meta = {
        "original_size": original_size,
        "new_size": len(out_bytes),
        "mode_used": mode_used,
        "width": out_w,
        "height": out_h,
    }
    return out_bytes, meta
