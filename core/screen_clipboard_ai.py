"""Screen Error Fixer & Smart Clipboard AI assistant."""
import re

from core.privacy import redact_secrets


_ERROR_RE = re.compile(
    r"(Traceback \(most recent call last\)|"
    r"\b(?:SyntaxError|TypeError|ValueError|NameError|AttributeError|KeyError|IndexError|"
    r"ImportError|ModuleNotFoundError|FileNotFoundError|PermissionError|RuntimeError|"
    r"OSError|ZeroDivisionError|ConnectionError|TimeoutError|AssertionError|"
    r"ReferenceError|RangeError|NullPointerException|Segmentation fault)\b|"
    r"\b(?:Error|Exception|FATAL|CRITICAL|npm ERR!|ENOENT|EACCES|ECONNREFUSED|"
    r"exit code [1-9]\d*|returned non-zero exit status|failed to compile|build failed)\b|"
    r"File \".+?\", line \d+)",
    re.IGNORECASE,
)

_CODE_RE = re.compile(
    r"(^\s*(?:def |class |import |from .+ import |function |const |let |var |async |SELECT |INSERT |UPDATE |CREATE TABLE )|=>|</[a-zA-Z]+>)",
    re.MULTILINE,
)

_URL_RE = re.compile(r"^https?://\S+$", re.IGNORECASE)

_MSG_RE = re.compile(
    r"(^\s*(?:hi|hello|hey|dear|salam|assalam|good morning|good afternoon)\b|"
    r"\b(?:regards|sincerely|best|thanks|thank you|please let me know|subject:|reply)\b)",
    re.IGNORECASE | re.MULTILINE,
)


def classify_clipboard(text):
    """Classify clipboard text as 'empty', 'url', 'error', 'code', 'message', or 'text'."""
    s = (text or "").strip()
    if not s:
        return "empty"
    if _URL_RE.match(s):
        return "url"
    if _ERROR_RE.search(s):
        return "error"
    if _CODE_RE.search(s):
        return "code"
    if _MSG_RE.search(s) or ("?" in s and len(s.splitlines()) <= 8 and len(s) < 900):
        return "message"
    return "text"


def suggested_action_for(kind):
    return {
        "error": "fix",
        "code": "explain",
        "message": "reply",
        "url": "summarize",
        "text": "summarize",
    }.get(kind, "summarize")


def build_clipboard_prompt(text, action="auto"):
    """Build a focused prompt for the selected clipboard action."""
    s = (text or "").strip()
    kind = classify_clipboard(s)
    chosen = suggested_action_for(kind) if action == "auto" else action
    clipped = s[:4500]

    if chosen == "fix":
        prompt = (
            "You are an expert debugging assistant. Inspect the following error/log/code snippet, "
            "state the root cause in 1-2 short sentences, and give the exact fix or command to run.\n\n"
            f"```\n{clipped}\n```"
        )
    elif chosen == "explain":
        prompt = (
            "Explain clearly what this code/snippet does, any potential bugs or edge cases, "
            "and how to improve it concisely.\n\n"
            f"```\n{clipped}\n```"
        )
    elif chosen == "reply":
        prompt = (
            "Draft a polite, natural, ready-to-send reply to the following message or email. "
            "Output the reply directly so it can be copied and sent.\n\n"
            f"{clipped}"
        )
    elif chosen == "translate":
        has_urdu = bool(re.search(r"[\u0600-\u06FF]", clipped))
        target = "natural clear English" if has_urdu else "natural Urdu (اردو script)"
        prompt = f"Translate the following text accurately into {target}:\n\n{clipped}"
    elif chosen == "grammar":
        prompt = (
            "Rewrite the following text with clean grammar, spelling, and professional clarity "
            "while keeping the original meaning:\n\n"
            f"{clipped}"
        )
    else:
        prompt = f"Summarize the key points of the following text in 2-4 crisp bullet points:\n\n{clipped}"

    return kind, chosen, prompt


class ScreenClipboardAI:
    """Coordinates screen error diagnosis and smart clipboard AI actions."""

    def __init__(self, ask_text_fn, ask_vision_fn, get_clipboard_fn, set_clipboard_fn=None, privacy_ctrl=None):
        self.ask_text_fn = ask_text_fn
        self.ask_vision_fn = ask_vision_fn
        self.get_clipboard_fn = get_clipboard_fn
        self.set_clipboard_fn = set_clipboard_fn
        self.privacy_ctrl = privacy_ctrl
        self.last_result = None

    def fix_screen_error(self, hint=""):
        """Capture the screen and diagnose visible errors, tracebacks, or dialogs."""
        clean_hint, _ = redact_secrets(hint) if hint else ("", 0)
        prompt = (
            "Look carefully at the screen for any error dialog, terminal traceback, IDE squiggle, "
            "compiler/runtime error, or failed command. "
            "1) Name the exact error you see. "
            "2) Explain the root cause in 1-2 sentences. "
            "3) Provide the exact fix or terminal command to solve it."
        )
        if clean_hint:
            prompt += f" User context: {clean_hint}"
        ans = self.ask_vision_fn(prompt)
        res = {
            "ok": bool(ans),
            "kind": "screen_error",
            "action": "fix_screen",
            "result": (ans or "Could not inspect the screen right now.").strip(),
        }
        self.last_result = res
        return res

    def analyze_clipboard(self, action="auto", text=None, copy_result=False):
        """Analyze provided or current clipboard text with the requested AI action."""
        raw = (text if text is not None else (self.get_clipboard_fn() or "")).strip()
        if not raw:
            return {
                "ok": False,
                "kind": "empty",
                "action": action,
                "input_preview": "",
                "result": "Clipboard is empty. Copy an error, paragraph, or email first.",
            }
        scrubbed, redactions = redact_secrets(raw)
        kind, chosen, prompt = build_clipboard_prompt(scrubbed, action=action)
        ans = (self.ask_text_fn(prompt) or "").strip()
        if not ans:
            return {
                "ok": False,
                "kind": kind,
                "action": chosen,
                "input_preview": scrubbed[:140],
                "redactions": redactions,
                "result": "Could not get an AI response right now.",
            }
        if copy_result and self.set_clipboard_fn:
            try:
                self.set_clipboard_fn(ans)
            except Exception as exc:
                if self.privacy_ctrl:
                    self.privacy_ctrl.record_egress("clipboard", "local", f"copy_error:{exc}", 0, 0, False)
        res = {
            "ok": True,
            "kind": kind,
            "action": chosen,
            "input_preview": scrubbed[:140],
            "redactions": redactions,
            "result": ans,
        }
        self.last_result = res
        return res


def perform_ui_action(
    target,
    uia_finder,
    click_xy_fn,
    vision_locator_fn=None,
    get_state_fn=None,
    cancel_event=None,
):
    """Execute a UI click using UIA first, then vision-guided fallback, with cancel check and verification."""
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "cancelled": True, "method": "none", "message": "Cancelled before UI action."}

    before_state = get_state_fn() if callable(get_state_fn) else None

    # 1. Try deterministic Windows UI Automation first
    try:
        el = uia_finder(target) if callable(uia_finder) else None
    except Exception as exc:
        el = None
        print(f"UIA finder fallback warning: {exc}")

    if el and el.get("center"):
        cx, cy = el["center"][:2]
        if cancel_event is not None and cancel_event.is_set():
            return {"ok": False, "cancelled": True, "method": "uia", "message": "Cancelled before UIA click."}
        click_xy_fn(int(cx), int(cy))
        after_state = get_state_fn() if callable(get_state_fn) else None
        changed = (before_state != after_state) if (before_state is not None and after_state is not None) else True
        return {
            "ok": True,
            "cancelled": False,
            "method": "uia",
            "coords": [int(cx), int(cy)],
            "verified_change": changed,
            "message": f"Clicked {el.get('name') or target} via UIA at ({int(cx)}, {int(cy)}).",
        }

    # 2. Vision-guided fallback (e.g. Electron / custom canvas UI)
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "cancelled": True, "method": "vision", "message": "Cancelled before vision fallback."}
    if not callable(vision_locator_fn):
        return {"ok": False, "cancelled": False, "method": "none", "message": f"Could not locate '{target}' via UIA."}

    coords = vision_locator_fn(target)
    if not coords or len(coords) < 2:
        return {"ok": False, "cancelled": False, "method": "vision", "message": f"Could not see '{target}' on screen."}
    px, py = int(coords[0]), int(coords[1])
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "cancelled": True, "method": "vision", "message": "Cancelled before vision click."}
    click_xy_fn(px, py)
    after_state = get_state_fn() if callable(get_state_fn) else None
    changed = (before_state != after_state) if (before_state is not None and after_state is not None) else True
    return {
        "ok": True,
        "cancelled": False,
        "method": "vision_fallback",
        "coords": [px, py],
        "verified_change": changed,
        "message": f"Clicked '{target}' via vision fallback at ({px}, {py}).",
    }
