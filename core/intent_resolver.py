"""Friendly, typo-tolerant multilingual intent resolver for JARVIS.

Supports English, Roman Urdu, Urdu script, and Hindi script normalization,
instant interrupt/cancel detection, alias + difflib matching across apps,
Start Menu shortcuts, running windows, and user folders, plus concise
two-choice ambiguity prompts.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import difflib
import os
import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple


# Instant interrupt / cancel phrases prioritized ahead of normal tool queues.
INTERRUPT_PHRASES: Tuple[str, ...] = (
    "stop",
    "stop it",
    "stop that",
    "cancel",
    "cancel it",
    "cancel that",
    "never mind",
    "nevermind",
    "abort",
    "halt",
    "quiet",
    "shut up",
    "emergency stop",
    # Roman Urdu / Hindi
    "ruko",
    "rok do",
    "roko",
    "bas",
    "bas karo",
    "chhoro",
    "choro",
    "rehne do",
    "band karo",
    "mat karo",
    "khatam karo",
    # Urdu script
    "رکو",
    "روکو",
    "بس",
    "بس کرو",
    "چھوڑو",
    "رہنے دو",
    "بند کرو",
    "منسوخ",
    "منسوخ کرو",
    # Hindi script
    "रुको",
    "रोको",
    "बस",
    "बस करो",
    "छोड़ो",
    "रहने दो",
    "बंद करो",
    "रद्द करो",
)

UNDO_PHRASES: Tuple[str, ...] = (
    "undo",
    "undo that",
    "undo last",
    "undo last action",
    "rollback",
    "revert",
    "revert that",
    "pichla kaam wapas karo",
    "pichla wapas karo",
    "wapas karo",
    "wapas laao",
    "wapas lao",
    "pehle jaisa karo",
    "پچھلا کام واپس کرو",
    "واپس کرو",
    "पिछला काम वापस करो",
)

# Normalized phonetic / STT typo aliases -> canonical app or folder target.
APP_ALIASES: Dict[str, str] = {
    # VS Code
    "vs code": "vs code",
    "vscode": "vs code",
    "vis code": "vs code",
    "v s code": "vs code",
    "visual studio code": "vs code",
    "vs cde": "vs code",
    "code": "vs code",
    "we s code": "vs code",
    "وی ایس کوڈ": "vs code",
    "वीएस कोड": "vs code",
    # Chrome
    "chrome": "chrome",
    "krome": "chrome",
    "krom": "chrome",
    "chrom": "chrome",
    "crome": "chrome",
    "google chrome": "chrome",
    "browser": "chrome",
    "کروم": "chrome",
    "क्रोम": "chrome",
    # WhatsApp
    "whatsapp": "whatsapp",
    "watsap": "whatsapp",
    "whatsap": "whatsapp",
    "watsapp": "whatsapp",
    "whats app": "whatsapp",
    "watts app": "whatsapp",
    "واٹس ایپ": "whatsapp",
    "व्हाट्सएप": "whatsapp",
    # Edge / Firefox
    "edge": "edge",
    "ms edge": "edge",
    "microsoft edge": "edge",
    "firefox": "firefox",
    "fire fox": "firefox",
    # Notepad / Editors
    "notepad": "notepad",
    "note pad": "notepad",
    "notes": "notepad",
    "نوٹ پیڈ": "notepad",
    # Calculator
    "calculator": "calculator",
    "calc": "calculator",
    "kalkulator": "calculator",
    "calcu": "calculator",
    "کیلکولیٹر": "calculator",
    # Paint
    "paint": "paint",
    "ms paint": "paint",
    # Office
    "word": "word",
    "ms word": "word",
    "microsoft word": "word",
    "excel": "excel",
    "eksel": "excel",
    "ms excel": "excel",
    "powerpoint": "powerpoint",
    "power point": "powerpoint",
    "ppt": "powerpoint",
    # Spotify / Media
    "spotify": "spotify",
    "spotifi": "spotify",
    "spoty": "spotify",
    # YouTube / Gmail
    "youtube": "youtube",
    "you tube": "youtube",
    "u tube": "youtube",
    "youtub": "youtube",
    "یوٹیوب": "youtube",
    "gmail": "gmail",
    "g mail": "gmail",
    "email": "gmail",
    "mail": "gmail",
    "ای میل": "gmail",
    # System / Terminal / Explorer
    "explorer": "explorer",
    "file explorer": "explorer",
    "files": "explorer",
    "my files": "explorer",
    "terminal": "terminal",
    "cmd": "terminal",
    "command prompt": "terminal",
    "powershell": "terminal",
    "settings": "settings",
    "camera": "camera",
    "task manager": "task manager",
    "taskmgr": "task manager",
    # Folders
    "desktop": "desktop",
    "desk top": "desktop",
    "downloads": "downloads",
    "download": "downloads",
    "documents": "documents",
    "document": "documents",
    "docs": "documents",
    "pictures": "pictures",
    "pics": "pictures",
    "photos": "pictures",
    "music": "music",
    "videos": "videos",
}

# Verb patterns (English, Roman Urdu, Urdu script, Hindi script)
_OPEN_PREFIXES: Tuple[str, ...] = (
    "open ", "launch ", "start ", "run ", "show ", "bring up ", "switch to ",
    "kholo ", "khol do ", "kholdo ", "chala do ", "chalao ", "shuru karo ", "dikhao ",
    "کھولو ", "کھول دو ", "چلا دو ", "چلاؤ ", "دکھاؤ ",
    "खोलो ", "खोल दो ", "चला दो ", "चलाओ ", "दिखाओ ",
)
_OPEN_SUFFIXES: Tuple[str, ...] = (
    " khol do", " kholo", " kholdo", " chala do", " chalao", " open karo",
    " open kar do", " start karo", " start kar do", " dikhao", " chalu karo",
    " کھول دو", " کھولو", " چلا دو", " چلاؤ", " دکھاؤ",
    " खोल दो", " खोलो", " चला दो", " चलाओ", " दिखाओ",
)
_CLOSE_PREFIXES: Tuple[str, ...] = (
    "close ", "exit ", "quit ", "kill ", "shut ",
    "band karo ", "band kar do ", "bando karo ",
    "بند کرو ", "بند کر دو ",
    "बंद करो ", "बंद कर दो ",
)
_CLOSE_SUFFIXES: Tuple[str, ...] = (
    " band karo", " band kar do", " close karo", " close kar do",
    " بند کرو", " بند کر دو",
    " बंद करो", " बंद कर दो",
)
_BACK_PHRASES: Tuple[str, ...] = (
    "go back", "back", "previous page", "wapas jao", "piche jao", "peeche jao",
    "واپس جاؤ", "پیچھے جاؤ", "वापस जाओ", "पीछे जाओ",
)


def normalize_transcript(text: str) -> str:
    """Normalize multilingual STT text by stripping accents/punctuation and collapsing whitespace."""
    if not text:
        return ""
    s = unicodedata.normalize("NFKD", str(text))
    # Strip combining latin accents while preserving Urdu/Arabic/Devanagari characters
    cleaned_chars = []
    for ch in s:
        cat = unicodedata.category(ch)
        if cat == "Mn" and ord(ch) < 0x0500:
            continue
        cleaned_chars.append(ch)
    s = unicodedata.normalize("NFKC", "".join(cleaned_chars)).lower()
    # Replace punctuation with spaces while keeping word chars and Urdu/Hindi Unicode blocks
    s = re.sub(r"[^\w\s\u0600-\u06FF\u0900-\u097F]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def is_interrupt_command(text: str) -> bool:
    """Return True if text is an instant interrupt/cancel command (highest priority)."""
    norm = normalize_transcript(text)
    if not norm:
        return False
    # Exact match
    if norm in INTERRUPT_PHRASES:
        return True
    # Strip leading "jarvis" / "hey jarvis"
    stripped = re.sub(r"^(?:hey\s+)?jarvis\s+", "", norm).strip()
    if stripped in INTERRUPT_PHRASES:
        return True
    # Short prefix/suffix interrupt ("jarvis stop please", "bhai ruko"),
    # excluding "band karo" / "بند کرو" / "बंद करो" when preceded by an app target (e.g., "krome band karo").
    _STANDALONE_ONLY = {"band karo", "بند کرو", "बंद करो"}
    tokens = stripped.split()
    if len(tokens) <= 4:
        for phrase in INTERRUPT_PHRASES:
            if phrase in _STANDALONE_ONLY:
                continue
            if stripped == phrase or stripped.startswith(phrase + " ") or stripped.endswith(" " + phrase):
                return True
    return False


def is_undo_command(text: str) -> bool:
    """Return True if text asks to undo/rollback the last reversible JARVIS action."""
    norm = normalize_transcript(text)
    if not norm:
        return False
    stripped = re.sub(r"^(?:hey\s+)?jarvis\s+", "", norm).strip()
    return stripped in UNDO_PHRASES or any(p in stripped for p in ("pichla kaam wapas", "undo last", "undo that"))


@dataclass
class IntentMatch:
    """Structured result of resolving a spoken/typed transcript."""

    intent: str  # interrupt | undo | open | close | back | unknown
    target: str = ""
    raw_target: str = ""
    score: float = 0.0
    source: str = ""  # alias | exact | fuzzy | window | folder | start_menu | rule
    ambiguous: bool = False
    candidates: List[str] = field(default_factory=list)
    clarification: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent": self.intent,
            "target": self.target,
            "raw_target": self.raw_target,
            "score": round(self.score, 3),
            "source": self.source,
            "ambiguous": self.ambiguous,
            "candidates": list(self.candidates),
            "clarification": self.clarification,
        }


def resolve_alias(raw_target: str) -> Tuple[str, float]:
    """Resolve a raw app/folder token via exact alias dictionary or fuzzy match."""
    norm = normalize_transcript(raw_target)
    if not norm:
        return "", 0.0
    if norm in APP_ALIASES:
        return APP_ALIASES[norm], 1.0
    # Compact (no spaces) comparison catches "vs code" vs "vscode" / "what's app" vs "whatsapp"
    compact = norm.replace(" ", "")
    for alias, canon in APP_ALIASES.items():
        if alias.replace(" ", "") == compact:
            return canon, 0.98
    best_canon = ""
    best_score = 0.0
    for alias, canon in APP_ALIASES.items():
        if not alias.isascii() or not norm.isascii():
            continue
        score = max(
            difflib.SequenceMatcher(None, norm, alias).ratio(),
            difflib.SequenceMatcher(None, compact, alias.replace(" ", "")).ratio(),
        )
        if score > best_score:
            best_score = score
            best_canon = canon
    if best_score >= 0.78:
        return best_canon, best_score
    return norm, 0.0


def match_candidates(
    query: str,
    candidates: Sequence[str],
    min_score: float = 0.62,
    ambiguity_margin: float = 0.07,
) -> Dict[str, Any]:
    """Match query against dynamic candidates (apps, windows, shortcuts, folders).

    Returns {best, score, ambiguous, top_two}.
    """
    norm_q = normalize_transcript(query)
    if not norm_q or not candidates:
        return {"best": "", "score": 0.0, "ambiguous": False, "top_two": []}

    alias_q, alias_score = resolve_alias(norm_q)
    search_terms = [norm_q]
    if alias_q and alias_q != norm_q and alias_score >= 0.78:
        search_terms.insert(0, alias_q)

    scored: List[Tuple[float, str]] = []
    seen: set[str] = set()
    for raw_c in candidates:
        c = str(raw_c or "").strip()
        if not c or c.lower() in seen:
            continue
        seen.add(c.lower())
        norm_c = normalize_transcript(c)
        if not norm_c:
            continue
        best_c = 0.0
        for term in search_terms:
            compact_t = term.replace(" ", "")
            compact_c = norm_c.replace(" ", "")
            if term == norm_c or compact_t == compact_c:
                s = 1.0
            elif term in norm_c or norm_c in term:
                s = 0.88 + 0.1 * (min(len(term), len(norm_c)) / max(len(term), len(norm_c), 1))
            else:
                q_toks = set(term.split())
                c_toks = set(norm_c.split())
                tok_overlap = (len(q_toks & c_toks) / len(q_toks)) if q_toks else 0.0
                seq = max(
                    difflib.SequenceMatcher(None, term, norm_c).ratio(),
                    difflib.SequenceMatcher(None, compact_t, compact_c).ratio(),
                )
                s = max(seq, tok_overlap * 0.86)
            if s > best_c:
                best_c = s
        if best_c >= min_score:
            scored.append((best_c, c))

    scored.sort(key=lambda pair: (-pair[0], len(pair[1])))
    if not scored:
        return {"best": "", "score": 0.0, "ambiguous": False, "top_two": []}

    top_score, top_name = scored[0]
    ambiguous = False
    top_two = [top_name]
    if len(scored) >= 2:
        second_score, second_name = scored[1]
        if top_score < 0.96 and (top_score - second_score) <= ambiguity_margin:
            ambiguous = True
            top_two = [top_name, second_name]

    return {
        "best": top_name,
        "score": round(top_score, 3),
        "ambiguous": ambiguous,
        "top_two": top_two,
    }


def format_ambiguity_question(candidates: Sequence[str]) -> str:
    """Return a single short, friendly spoken question naming the top 2 choices."""
    clean = [str(c).strip() for c in candidates if str(c).strip()][:2]
    if len(clean) >= 2:
        return f"Did you mean {clean[0]} or {clean[1]}?"
    if len(clean) == 1:
        return f"Did you mean {clean[0]}?"
    return "Could you say that name again? I want to make sure I pick the right one."


def discover_start_menu_shortcuts(max_items: int = 200) -> Dict[str, str]:
    """Scan Windows Start Menu directories for .lnk shortcuts (name_lower -> full_path)."""
    out: Dict[str, str] = {}
    if os.name != "nt":
        return out
    roots = [
        os.path.join(os.environ.get("ProgramData", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
        os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs"),
    ]
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        for dirpath, _, filenames in os.walk(root):
            for fname in filenames:
                if not fname.lower().endswith(".lnk"):
                    continue
                stem = os.path.splitext(fname)[0].strip()
                if not stem or stem.lower().startswith("uninstall"):
                    continue
                key = normalize_transcript(stem)
                if key and key not in out:
                    out[key] = os.path.join(dirpath, fname)
                if len(out) >= max_items:
                    return out
    return out


def discover_user_folders() -> Dict[str, str]:
    """Return available common user folders (normalized_name -> absolute_path)."""
    home = os.path.expanduser("~")
    folders: Dict[str, str] = {}
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Music", "Videos", "OneDrive"):
        path = os.path.join(home, name)
        if os.path.isdir(path):
            folders[name.lower()] = path
    return folders


def resolve_intent(
    transcript: str,
    known_apps: Optional[Sequence[str]] = None,
    running_windows: Optional[Sequence[str]] = None,
    folders: Optional[Sequence[str]] = None,
) -> IntentMatch:
    """Resolve a noisy multilingual transcript into a normalized IntentMatch."""
    norm = normalize_transcript(transcript)
    if not norm:
        return IntentMatch(intent="unknown")

    # 1. Highest priority: instant interrupt / cancel
    if is_interrupt_command(norm):
        return IntentMatch(intent="interrupt", score=1.0, source="rule")

    # 2. Undo / rollback
    if is_undo_command(norm):
        return IntentMatch(intent="undo", score=1.0, source="rule")

    # 3. Back / navigate back
    if norm in _BACK_PHRASES:
        return IntentMatch(intent="back", score=1.0, source="rule")

    # 4. Open / launch / close extraction across English, Roman Urdu, Urdu, Hindi
    action = ""
    raw_target = ""

    for pfx in _CLOSE_PREFIXES:
        if norm.startswith(pfx):
            action = "close"
            raw_target = norm[len(pfx):].strip()
            break
    if not action:
        for sfx in _CLOSE_SUFFIXES:
            if norm.endswith(sfx):
                action = "close"
                raw_target = norm[:-len(sfx)].strip()
                break
    if not action:
        for pfx in _OPEN_PREFIXES:
            if norm.startswith(pfx):
                action = "open"
                raw_target = norm[len(pfx):].strip()
                break
    if not action:
        for sfx in _OPEN_SUFFIXES:
            if norm.endswith(sfx):
                action = "open"
                raw_target = norm[:-len(sfx)].strip()
                break

    if not action:
        return IntentMatch(intent="unknown", raw_target=norm)

    # Clean trailing filler words in English / Roman Urdu
    raw_target = re.sub(r"\b(please|plz|zara|mera|meri|my|the|app|window|folder|tab)\b", " ", raw_target).strip()
    raw_target = re.sub(r"\s+", " ", raw_target)
    if not raw_target:
        return IntentMatch(intent="unknown", raw_target=norm)

    # Dynamic candidate matching when lists are provided
    dynamic_pool: List[str] = []
    if known_apps:
        dynamic_pool.extend(known_apps)
    if folders:
        dynamic_pool.extend(folders)
    if running_windows and action == "close":
        dynamic_pool = list(running_windows) + dynamic_pool

    alias_target, alias_score = resolve_alias(raw_target)
    if alias_score >= 0.90:
        return IntentMatch(
            intent=action,
            target=alias_target,
            raw_target=raw_target,
            score=alias_score,
            source="alias",
        )

    if dynamic_pool:
        dyn = match_candidates(raw_target, dynamic_pool)
        if dyn["ambiguous"]:
            return IntentMatch(
                intent=action,
                target=dyn["best"],
                raw_target=raw_target,
                score=dyn["score"],
                source="fuzzy",
                ambiguous=True,
                candidates=dyn["top_two"],
                clarification=format_ambiguity_question(dyn["top_two"]),
            )
        if dyn["best"] and dyn["score"] >= 0.72:
            return IntentMatch(
                intent=action,
                target=dyn["best"],
                raw_target=raw_target,
                score=dyn["score"],
                source="fuzzy",
            )

    if alias_target and alias_score >= 0.78:
        return IntentMatch(
            intent=action,
            target=alias_target,
            raw_target=raw_target,
            score=alias_score,
            source="alias",
        )

    return IntentMatch(
        intent=action,
        target=raw_target,
        raw_target=raw_target,
        score=0.5,
        source="rule",
    )


_CODE_OR_SPEC_MARKER_RE = re.compile(
    r"(```|\b(html|css|javascript|python|code|script|game|strategy|canvas|react|flask|fastapi|sql|function|class|build me|create a|write a|implement|algorithm|architecture|prompt)\b)",
    re.IGNORECASE,
)

_ANCHORED_TIME_RE = re.compile(
    r"^(?:hey\s+jarvis\s+|jarvis\s+)?(?:"
    r"what(?:'s| is)?\s+(?:the\s+)?(?:current\s+)?time(?:\s+(?:is\s+it|now|please|in\s+\w+))?"
    r"|current\s+time(?:\s+please)?"
    r"|tell\s+me\s+(?:the\s+)?time"
    r"|time\s+(?:please|now|batao|bata\s+do|kya\s+hai|kya\s+hua)"
    r"|kitna\s+time\s+hua(?:\s+hai)?"
    r"|time"
    r")[\s\?!.]*$",
    re.IGNORECASE,
)


def is_short_direct_command(text: str, max_words: int = 12) -> bool:
    """Return True only for short, single-line direct commands (never long or code/spec prompts)."""
    raw = str(text or "").strip()
    if not raw or "\n" in raw or "\r" in raw:
        return False
    words = raw.split()
    if len(words) > max_words:
        return False
    if "```" in raw:
        return False
    return True


def is_time_query(text: str) -> bool:
    """Match anchored clock/time requests only (never substrings like 'real-time strategy')."""
    if not is_short_direct_command(text, max_words=10):
        return False
    return bool(_ANCHORED_TIME_RE.match(str(text or "").strip()))


def is_code_or_long_prompt(text: str, word_threshold: int = 25) -> bool:
    """Return True for multi-line prompts, >25 words, or code/HTML/game generation requests."""
    raw = str(text or "").strip()
    if not raw:
        return False
    if "\n" in raw or "\r" in raw:
        return True
    if len(raw.split()) > word_threshold:
        return True
    return bool(_CODE_OR_SPEC_MARKER_RE.search(raw))


def collapse_repeated_words(text: str) -> str:
    """Collapse consecutive duplicate STT filler words (e.g. 'about about about' -> 'about')."""
    raw = str(text or "").strip()
    if not raw:
        return ""
    tokens = raw.split()
    out: List[str] = []
    prev_low = ""
    for tok in tokens:
        low = re.sub(r"[^\w\u0600-\u06FF\u0900-\u097F]", "", tok).lower()
        if low and low == prev_low:
            continue
        out.append(tok)
        prev_low = low
    return " ".join(out)


_MEMORY_QUERY_RE = re.compile(
    r"\b(in memory|in my memory|from memory|from my memory|what do you remember|"
    r"do you remember|remember about|yaad hai|meri memory|mere baare mein|"
    r"what have you learned|what do you know about me)\b",
    re.IGNORECASE,
)


def is_memory_query(text: str) -> bool:
    """Return True when the user asks about stored local memory rather than Wikipedia/web."""
    raw = str(text or "").strip()
    if not raw:
        return False
    return bool(_MEMORY_QUERY_RE.search(raw))


_EXPLICIT_DICTATION_RE = re.compile(
    r"^(?:type\s+this|type\s+into|dictate|type\s+out|type\s+the\s+text)\b[:\s]*",
    re.IGNORECASE,
)


def is_explicit_dictation(text: str) -> bool:
    """Return True ONLY on explicit keyboard dictation phrases (never 'write code' or 'code likh ke do')."""
    raw = str(text or "").strip()
    if not raw or is_code_or_long_prompt(raw):
        return False
    return bool(_EXPLICIT_DICTATION_RE.match(raw))
