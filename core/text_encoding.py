"""UTF-8 integrity and mojibake repair utilities for JARVIS.

Repairs Latin-1 / cp1252-decoded UTF-8 strings (e.g. 'Ø', 'Ù', 'Û', 'Ã' artifacts)
while leaving valid English, Roman Urdu, Urdu script, and Devanagari text untouched.
"""
from __future__ import annotations

import os
import re
from typing import Any


_MOJIBAKE_HINT_RE = re.compile(r"[ÃÂØÙÚÛÐÑÒÓÔÕÖàáâãäåçèéêëìíîïðñòóôõö]|â€|ï»¿")


def ensure_utf8_env() -> None:
    """Force UTF-8 defaults for Python and child subprocesses."""
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")


def _script_score(text: str) -> int:
    """Score valid Unicode script characters (higher = cleaner real text)."""
    urdu_hi = len(re.findall(r"[\u0600-\u06FF\u0900-\u097F]", text))
    mojibake = len(_MOJIBAKE_HINT_RE.findall(text))
    repl = text.count("\ufffd")
    return urdu_hi * 3 - mojibake * 2 - repl * 5


def fix_mojibake(text: Any) -> str:
    """Repair cp1252/latin-1 mojibake in Urdu, Hindi, and UTF-8 strings safely."""
    if text is None:
        return ""
    s = str(text)
    if not s or not _MOJIBAKE_HINT_RE.search(s):
        return s

    base_score = _script_score(s)
    best = s
    best_score = base_score

    for enc in ("latin-1", "cp1252"):
        try:
            candidate = s.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        score = _script_score(candidate)
        if score > best_score and "\ufffd" not in candidate:
            best = candidate
            best_score = score
    return best


def decode_http_utf8(resp: Any) -> str:
    """Decode an HTTP response body explicitly as UTF-8 and repair mojibake if present."""
    if resp is None:
        return ""
    raw = getattr(resp, "content", None)
    if isinstance(raw, (bytes, bytearray)):
        text = bytes(raw).decode("utf-8", errors="replace")
    else:
        text = str(getattr(resp, "text", "") or "")
    return fix_mojibake(text)
