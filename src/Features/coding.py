"""Coding buddy: debug screen errors, review clipboard code, and generate starter scripts."""
import os
import re

NAME = "coding"
PRIORITY = 1
HELP = [
    "explain the error on my screen",
    "review copied code",
    "create a python script for binary search",
    "write a c++ program for linked list",
]

_EXTS = {
    "python": ".py",
    "py": ".py",
    "c++": ".cpp",
    "cpp": ".cpp",
    "c plus plus": ".cpp",
    "javascript": ".js",
    "js": ".js",
    "html": ".html",
    "java": ".java",
    "c": ".c",
}


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:36] or "script"


def _strip_fences(code):
    m = re.search(r"```(?:\w+)?\n(.*?)```", code or "", flags=re.DOTALL)
    return (m.group(1) if m else (code or "")).strip()


def handle(command, speak, api):
    c = command.strip().lower()

    if re.search(r"\b(fix|explain|debug|read|check|what is)\b.*\b(error|bug|traceback|exception)\b.*\b(screen|code|terminal)\b|"
                 r"\b(debug|fix) (?:my )?screen\b", c):
        api.activate("Research Agent", 10)
        ans = api.describe_screen(
            "Look closely at any code, terminal, or error message on the screen. "
            "Explain the cause and exact fix in 2 to 3 short spoken sentences."
        )
        speak(ans or "I couldn't clearly see an error on the screen.")
        return True

    if re.search(r"\b(review|explain|fix|check|debug)\b.*\b(copied code|clipboard code|my copied code|what i copied)\b|"
                 r"\b(review|explain|debug)\s+(?:my\s+)?code\b", c):
        try:
            import pyperclip
            clip = (pyperclip.paste() or "").strip()
        except Exception:
            clip = ""
        if not clip:
            speak("Your clipboard is empty. Copy some code first, then ask me again.")
            return True
        api.activate("Research Agent", 10)
        out = api.chat(
            "Review this code briefly. Point out any bug, edge case, or improvement in 2 to 3 short spoken sentences, "
            "plus a short corrected snippet only if needed.\n\n" + clip[:4000]
        )
        if not out:
            speak("Sorry, I couldn't review that code right now.")
            return True
        api.log("Code Review:\n" + out)
        speak(out)
        return True

    m = re.match(
        r"^(?:create|write|make|generate)\s+(?:a\s+|an\s+)?(python|py|c\+\+|cpp|c plus plus|javascript|js|html|java|c)\s+"
        r"(?:script|program|file|code)\s+(?:for|to|about|on)\s+(.+)$",
        c,
    )
    if m:
        lang, topic = m.group(1), m.group(2).strip()
        ext = _EXTS.get(lang, ".txt")
        api.activate("Research Agent", 12)
        raw = api.chat(
            f"Write clean, runnable {lang} code for: {topic}. Output ONLY the code (no explanation).",
        )
        code = _strip_fences(raw)
        if not code:
            speak("Sorry, I couldn't generate that code.")
            return True
        os.makedirs(api.docs_dir, exist_ok=True)
        path = os.path.join(api.docs_dir, _slug(topic) + ext)
        with open(path, "w", encoding="utf-8") as f:
            f.write(code + "\n")
        try:
            os.startfile(path)
        except Exception:
            pass
        speak(f"I created {os.path.basename(path)} in your Jarvis Documents folder and opened it.")
        return True

    return False
