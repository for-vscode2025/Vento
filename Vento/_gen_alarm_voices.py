"""Pre-generate trilingual alarm voice greetings -> data/alarm_voices/*.ogg (opus).
Run once: python _gen_alarm_voices.py  (requires edge-tts + ffmpeg)
"""
import asyncio
import os
import subprocess
import tempfile

import edge_tts

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "alarm_voices")

PERIODS = {
    "morning": [
        ("uz-UZ-SardorNeural", "Assalomu alaykum! Xayrli tong! Bugungi kuningiz unumli va barakali o'tsin!"),
        ("ru-RU-DmitryNeural", "Доброе утро! Пора просыпаться, желаем вам продуктивного и удачного дня!"),
        ("en-US-AndrewNeural", "Good morning! Time to wake up, we wish you a productive and wonderful day!"),
    ],
    "afternoon": [
        ("uz-UZ-SardorNeural", "Assalomu alaykum! Xayrli kun! Ishlaringizga omad tilaymiz!"),
        ("ru-RU-DmitryNeural", "Добрый день! Время будильника, желаем вам успехов в делах!"),
        ("en-US-AndrewNeural", "Good afternoon! It is your alarm time, wishing you great success today!"),
    ],
    "evening": [
        ("uz-UZ-SardorNeural", "Assalomu alaykum! Xayrli kech! Kechki rejalaringiz muvaffaqiyatli o'tsin!"),
        ("ru-RU-DmitryNeural", "Добрый вечер! Сработал ваш будильник, желаем отличного вечера!"),
        ("en-US-AndrewNeural", "Good evening! Your alarm is ringing, have a wonderful evening!"),
    ],
    "night": [
        ("uz-UZ-SardorNeural", "Assalomu alaykum! Xayrli tun! Belgilangan vaqt bo'ldi, uyg'onishingiz kerak!"),
        ("ru-RU-DmitryNeural", "Доброй ночи! Наступило назначенное время, пора просыпаться!"),
        ("en-US-AndrewNeural", "Good night! It is the scheduled time, you need to wake up now!"),
    ],
}


async def synth(text: str, voice: str, out: str):
    await edge_tts.Communicate(text, voice).save(out)


async def main():
    os.makedirs(BASE, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="alarm_voices_")
    # 0.7s silence mp3
    sil = os.path.join(tmp, "sil.mp3")
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
                    "-t", "0.7", "-q:a", "9", sil], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for name, segs in PERIODS.items():
        parts = []
        for i, (voice, text) in enumerate(segs):
            mp3 = os.path.join(tmp, f"{name}_{i}.mp3")
            await synth(text, voice, mp3)
            parts.append(mp3)
            if i < len(segs) - 1:
                parts.append(sil)
        lst = os.path.join(tmp, f"{name}.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for p in parts:
                f.write(f"file '{p.replace(os.sep, '/')}'\n")
        joined = os.path.join(tmp, f"{name}_joined.mp3")
        subprocess.run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
                        "-c", "copy", joined], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        out = os.path.join(BASE, f"{name}.ogg")
        subprocess.run(["ffmpeg", "-y", "-i", joined, "-c:a", "libopus",
                        "-b:a", "32k", out], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("generated", out, os.path.getsize(out), "bytes")


if __name__ == "__main__":
    asyncio.run(main())
