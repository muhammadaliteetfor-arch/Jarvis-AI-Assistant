"""Natural batch spoken permission coordinator & voice turn cancel controller.

Strictly wraps the existing, unmodified ApprovalGate and SafetyPolicy:
- Never allows model output to self-approve any gated action.
- Fail-closed on locked biometric session, failed voice auth, silence, unclear reply, or timeout.
- Logs every verdict ('approved_by_voice', 'denied_by_voice', 'expired', etc.) to audit.jsonl.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.intent_resolver import is_interrupt_command, normalize_transcript
from core.privacy import redact_secrets


# Deterministic multilingual affirmative / negative rules (fail-closed on anything else).
AFFIRMATIVE_PHRASES = frozenset({
    "confirm", "confirmed", "approved", "approve", "yes", "yes please",
    "yes confirm", "go ahead", "do it", "proceed", "okay do it", "ok do it",
    "sure", "yeah", "yep",
    # Roman Urdu / Hindi
    "haan", "han", "haan kar do", "han kar do", "haan kardo", "han kardo",
    "ji", "ji haan", "ji kar do", "ji kardo", "theek hai", "theek hai kar do",
    "thik hai kar do", "kar do", "kardo", "bilkul", "bilkul kar do",
    # Urdu script
    "ہاں", "ہاں کر دو", "جی", "جی ہاں", "جی کر دو", "ٹھیک ہے", "ٹھیک ہے کر دو", "کر دو",
    # Hindi script
    "हाँ", "हाँ कर दो", "जी", "जी हाँ", "जी कर दो", "ठीक है कर दो", "कर दो",
})

NEGATIVE_PHRASES = frozenset({
    "cancel", "cancel it", "no", "nope", "no thanks", "stop", "stop it",
    "abort", "deny", "denied", "decline", "never mind", "nevermind", "dont", "don't",
    # Roman Urdu / Hindi
    "nahi", "nahin", "na", "mat karo", "nahi mat karo", "rehne do", "ruko",
    "chhoro", "choro", "band karo", "nahi chahiye", "mansookh",
    # Urdu script
    "نہیں", "مت کرو", "رہنے دو", "رکو", "چھوڑو", "بند کرو", "منسوخ",
    # Hindi script
    "नहीं", "मत करो", "रहने दो", "रुको", "छोड़ो", "बंद करो", "रद्द",
})


def parse_approval_verdict(transcript: str) -> str:
    """Deterministically parse a human spoken reply into 'APPROVE' or 'DENY' (fail-closed)."""
    norm = normalize_transcript(transcript)
    if not norm:
        return "DENY"
    # Strip optional wake word prefix
    stripped = norm
    for pfx in ("hey jarvis ", "jarvis "):
        if stripped.startswith(pfx):
            stripped = stripped[len(pfx):].strip()
    if not stripped:
        return "DENY"
    # Explicit negative ALWAYS wins over affirmative if both appear
    if stripped in NEGATIVE_PHRASES or any(p in stripped.split() for p in ("no", "cancel", "stop", "nahi", "nahin", "نہیں", "नहीं")):
        return "DENY"
    if stripped in AFFIRMATIVE_PHRASES:
        return "APPROVE"
    # Anything ambiguous or unrecognized fails closed
    return "DENY"


def summarize_batch_actions(action_labels: Sequence[str], owner_name: str = "Ali", lang: str = "English") -> str:
    """Build one crisp, friendly spoken summary sentence for a batch of gated actions."""
    clean_labels: List[str] = []
    for lbl in action_labels:
        safe, _ = redact_secrets(str(lbl or "").strip())
        if safe:
            clean_labels.append(safe)
    if not clean_labels:
        clean_labels = ["run the requested action"]

    if len(clean_labels) == 1:
        joined = clean_labels[0]
    elif len(clean_labels) == 2:
        joined = f"{clean_labels[0]} and {clean_labels[1]}"
    else:
        joined = ", ".join(clean_labels[:-1]) + f", and {clean_labels[-1]}"

    low_lang = (lang or "").lower()
    if "urdu" in low_lang and "roman" not in low_lang:
        return f"{owner_name}، میں یہ کرنے لگا ہوں: {joined} — کنفرم کریں یا کینسل؟"
    if "roman" in low_lang:
        return f"{owner_name}, main {joined} kar doon — confirm ya cancel?"
    return f"{owner_name}, I'm about to {joined} — confirm or cancel?"


class VoiceTurnController:
    """Manages an atomic cancel event and generation ID shared across turns, speech, and automation."""

    def __init__(self, on_cancel_callback: Optional[Callable[[], None]] = None) -> None:
        self.cancel_event = threading.Event()
        self._on_cancel_callback = on_cancel_callback
        self._lock = threading.Lock()
        self._turn_id = 0

    def begin_turn(self) -> int:
        """Advance generation ID so any older in-flight turn becomes stale, and clear cancel_event."""
        with self._lock:
            self._turn_id += 1
            self.cancel_event.clear()
            return self._turn_id

    def current_turn_id(self) -> int:
        with self._lock:
            return self._turn_id

    def is_stale(self, turn_id: int) -> bool:
        with self._lock:
            return int(turn_id) != self._turn_id or self.cancel_event.is_set()

    def reset(self) -> None:
        self.cancel_event.clear()

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def cancel(self, reason: str = "user_interrupt") -> None:
        with self._lock:
            self._turn_id += 1
            self.cancel_event.set()
        if callable(self._on_cancel_callback):
            try:
                self._on_cancel_callback()
            except Exception as exc:
                print(f"VoiceTurnController cancel callback error: {exc}")

    def intercept_transcript(self, transcript: str) -> bool:
        """Check transcript for instant interrupt ahead of normal tool queues.

        Returns True if the turn was interrupted and should not be queued.
        """
        if is_interrupt_command(transcript):
            self.cancel(reason="voice_interrupt")
            return True
        return False


class VoiceApprovalCoordinator:
    """Batch spoken confirmation layer sitting cleanly on top of ApprovalGate (unmodified)."""

    def __init__(
        self,
        approval_gate: Any,
        audit_logger: Any = None,
        session_manager: Any = None,
        get_session_token: Optional[Callable[[], Optional[str]]] = None,
        voice_auth: Any = None,
        owner_name: str = "Ali",
        default_timeout_s: float = 15.0,
    ) -> None:
        self.approval_gate = approval_gate
        self.audit_logger = audit_logger
        self.session_manager = session_manager
        self.get_session_token = get_session_token
        self.voice_auth = voice_auth
        self.owner_name = owner_name
        self.default_timeout_s = float(default_timeout_s)

    def _audit_verdict(self, event_type: str, labels: Sequence[str], verdict: str, details: Optional[Dict[str, Any]] = None) -> None:
        if self.audit_logger is None:
            return
        safe_labels = [redact_secrets(str(l))[0] for l in labels]
        payload = {"actions": safe_labels, "verdict": verdict}
        if details:
            payload.update(details)
        try:
            self.audit_logger.log_event(event_type, details=payload, route="voice_approval")
        except Exception as exc:
            print(f"audit verdict log error: {exc}")

    def request_batch_approval(
        self,
        action_labels: Sequence[str],
        speak_fn: Callable[[str], Any],
        listen_verdict_fn: Callable[[float], Any],
        category: str = "outbound_send",
        timeout_s: Optional[float] = None,
        require_voice_auth: bool = False,
        lang: str = "English",
        cancel_event: Optional[threading.Event] = None,
        self_approved: Any = None,  # Explicitly ignored: model output may NEVER self-approve.
    ) -> Dict[str, Any]:
        """Prompt once for a batch of sensitive actions with a 15s fail-closed listen window.

        listen_verdict_fn(timeout_s) may return either:
        - a transcript string
        - a tuple (transcript_str, audio_samples) for optional VoiceAuthenticator verification.
        """
        _ = self_approved  # Hard block against model-supplied self-approval.
        labels = [str(l).strip() for l in action_labels if str(l).strip()]
        if not labels:
            return {"status": "denied", "verdict": "empty_batch", "approved": False, "request_id": ""}

        # 1. Fail-closed biometric session check when session_manager is configured
        if self.session_manager is not None:
            tok = self.get_session_token() if callable(self.get_session_token) else None
            if not self.session_manager.authorize(tok, action="voice_approval", touch=True):
                msg = "I can't run that while JARVIS is locked. Please unlock first."
                if speak_fn:
                    speak_fn(msg)
                self._audit_verdict("blocked_locked", labels, "denied", {"reason": "biometric_session_locked"})
                return {"status": "denied", "verdict": "blocked_locked", "approved": False, "request_id": ""}

        window_s = max(1.0, float(self.default_timeout_s if timeout_s is None else timeout_s))
        summary = summarize_batch_actions(labels, owner_name=self.owner_name, lang=lang)

        # 2. Register request inside the unmodified ApprovalGate FIFO queue
        gate_res = self.approval_gate.enqueue(
            label="; ".join(labels),
            action=None,
            category=category,
            speak_fn=None,
            timeout_s=window_s,
            wait=False,
        )
        req_id = gate_res.get("request_id", "")

        # 3. Speak the single crisp batch summary prompt
        if speak_fn:
            speak_fn(summary)

        # 4. Wait for post-prompt spoken reply (capped at timeout_s)
        if cancel_event is not None and cancel_event.is_set():
            self.approval_gate.resolve(False, request_id=req_id)
            self._audit_verdict("denied_by_voice", labels, "DENY", {"reason": "cancelled_before_listen", "request_id": req_id})
            if speak_fn:
                speak_fn("Cancelled. Nothing risky was run.")
            return {"status": "denied", "verdict": "denied_by_voice", "approved": False, "request_id": req_id}

        t0 = time.monotonic()
        raw_reply = listen_verdict_fn(window_s)
        elapsed = time.monotonic() - t0

        if cancel_event is not None and cancel_event.is_set():
            self.approval_gate.resolve(False, request_id=req_id)
            self._audit_verdict("denied_by_voice", labels, "DENY", {"reason": "cancelled_during_listen", "request_id": req_id})
            if speak_fn:
                speak_fn("Cancelled. Nothing risky was run.")
            return {"status": "denied", "verdict": "denied_by_voice", "approved": False, "request_id": req_id}

        transcript = ""
        audio_samples = None
        if isinstance(raw_reply, tuple) and len(raw_reply) >= 1:
            transcript = str(raw_reply[0] or "")
            audio_samples = raw_reply[1] if len(raw_reply) >= 2 else None
        else:
            transcript = str(raw_reply or "")

        if not transcript.strip() or elapsed > (window_s + 1.5):
            self.approval_gate.resolve(False, request_id=req_id)
            self._audit_verdict("expired", labels, "DENY", {"reason": "timeout_or_silence", "elapsed_s": round(elapsed, 2), "request_id": req_id})
            if speak_fn:
                speak_fn("No confirmation heard, so I cancelled it and nothing risky was run.")
            return {"status": "expired", "verdict": "expired", "approved": False, "request_id": req_id}

        verdict = parse_approval_verdict(transcript)
        if verdict != "APPROVE":
            self.approval_gate.resolve(False, request_id=req_id)
            self._audit_verdict("denied_by_voice", labels, "DENY", {"transcript": redact_secrets(transcript)[0], "request_id": req_id})
            if speak_fn:
                speak_fn("Okay, cancelled. Nothing risky was run.")
            return {"status": "denied", "verdict": "denied_by_voice", "approved": False, "request_id": req_id}

        # 5. Optional voiceprint verification for sensitive actions
        if require_voice_auth and self.voice_auth is not None and getattr(self.voice_auth, "has_profile", lambda: False)():
            if audio_samples is None:
                self.approval_gate.resolve(False, request_id=req_id)
                self._audit_verdict("denied_by_voice", labels, "DENY", {"reason": "missing_audio_for_voice_auth", "request_id": req_id})
                if speak_fn:
                    speak_fn("I couldn't verify your voice, so I cancelled that action.")
                return {"status": "denied", "verdict": "blocked_voice_auth", "approved": False, "request_id": req_id}
            v_res = self.voice_auth.verify(audio_samples, sample_rate=16000)
            if not v_res.get("ok"):
                self.approval_gate.resolve(False, request_id=req_id)
                self._audit_verdict("denied_by_voice", labels, "DENY", {"reason": "voice_auth_failed", "score": v_res.get("score"), "request_id": req_id})
                if speak_fn:
                    speak_fn("Voice not recognized, so I didn't run that.")
                return {"status": "denied", "verdict": "blocked_voice_auth", "approved": False, "request_id": req_id}

        resolved = self.approval_gate.resolve(True, request_id=req_id)
        if not resolved:
            self._audit_verdict("expired", labels, "DENY", {"reason": "gate_expired_before_resolve", "request_id": req_id})
            if speak_fn:
                speak_fn("That confirmation expired, so nothing risky was run.")
            return {"status": "expired", "verdict": "expired", "approved": False, "request_id": req_id}

        self._audit_verdict("approved_by_voice", labels, "APPROVE", {"transcript": redact_secrets(transcript)[0], "request_id": req_id})
        return {"status": "approved", "verdict": "approved_by_voice", "approved": True, "request_id": req_id}
