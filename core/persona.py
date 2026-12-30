"""Warm, concise conversational persona & script-aware voice polish for JARVIS."""
from __future__ import annotations

import re
from typing import Tuple


DEFAULT_TIMEZONE = "Asia/Karachi"

VOICE_CANDIDATES_EN: Tuple[str, ...] = ("en-GB-RyanNeural", "en-US-AndrewNeural")
VOICE_CANDIDATES_UR: Tuple[str, ...] = ("ur-PK-AsadNeural", "ur-IN-SalmanNeural", "ur-PK-UzmaNeural")
VOICE_CANDIDATES_HI: Tuple[str, ...] = ("hi-IN-MadhurNeural", "hi-IN-SwaraNeural")


def select_edge_voices(text: str, preferred_en: str = "en-GB-RyanNeural") -> Tuple[str, ...]:
    """Select script-aware Edge-TTS voice candidates for English, Urdu, or Hindi."""
    s = text or ""
    if re.search(r"[\u0900-\u097F]", s):
        return VOICE_CANDIDATES_HI
    if re.search(r"[\u0600-\u06FF]", s):
        return VOICE_CANDIDATES_UR
    if preferred_en and preferred_en not in VOICE_CANDIDATES_EN:
        return (preferred_en,) + VOICE_CANDIDATES_EN
    return (preferred_en or "en-GB-RyanNeural", "en-US-AndrewNeural")


def detect_reply_script(text: str) -> str:
    """Match the user's actual input script so Latin input never receives garbled Urdu script."""
    s = str(text or "").strip()
    if re.search(r"[\u0900-\u097F]", s):
        return "Hindi"
    if re.search(r"[\u0600-\u06FF]", s):
        return "Urdu in natural Urdu script (اردو)"
    return "English"


def build_voice_persona_prompt(owner_name: str = "Ali", lang_reply: str = "English", timezone: str = DEFAULT_TIMEZONE) -> str:
    """Return a concise system prompt guiding warm, natural, spoken-friendly replies."""
    return (
        f"You are JARVIS, {owner_name}'s warm, relaxed, and sharp personal assistant (timezone: {timezone}). "
        "Speak naturally in 1 to 2 short sentences — zero markdown, no bullet lists, no emojis, and no robotic disclaimers. "
        "Switch seamlessly between English, Roman Urdu, Urdu script, and Hindi script to match the user. "
        f"Reply in {lang_reply}."
    )


def polish_for_speech(text: str, max_chars: int = 380) -> str:
    """Strip markdown, URLs, code blocks, lists, and emojis so replies sound crisp when spoken."""
    if not text:
        return ""
    t = str(text)
    t = re.sub(r"```.*?```", " The code is shown on the screen. ", t, flags=re.DOTALL)
    t = re.sub(r"`([^`\n]{1,80})`", r"\1", t)
    t = re.sub(r"\|.*\|", " ", t)
    t = re.sub(r"https?://\S+", " the link is on the screen ", t)
    t = re.sub(r"^\s*[-*\u2022]\s+", "", t, flags=re.MULTILINE)
    t = re.sub(r"^\s*\d+[.)]\s+", "", t, flags=re.MULTILINE)
    t = re.sub(r"[*_`#>~]", "", t)
    t = re.sub(r"[\U00010000-\U0010ffff\u2600-\u27BF]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    if len(t) > max_chars:
        cut = t[:max_chars]
        end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), cut.rfind("\u0964"), cut.rfind("۔"))
        t = (cut[:end + 1] if end > 90 else cut.rstrip() + "...")
    return t
