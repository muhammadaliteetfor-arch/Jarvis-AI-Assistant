"""Privacy hardening: sensitive-file exclusions, pre-egress secret scrubbing, Local-Only mode & egress log."""
from collections import deque
import math
import os
import re
import threading
import time


SENSITIVE_FILENAMES = frozenset({
    "settings.json",
    "contacts.json",
    "memory.json",
    "scheduled_messages.json",
    "protected_projects.json",
    "watchers.json",
    "habits.json",
    "expenses.json",
    "reminders.json",
    "tasks.json",
    "routines.json",
    "focus_stats.json",
    "schedule.json",
    "rag_folders.json",
    "my_calendar.json",
    "mcp_servers.json",
    "face_embeddings.npy",
    "face_model.yml",
    "owner_biometrics.enc",
    "lockout_state.json",
    "biometric_audit.jsonl",
    "voice_embeddings.npy",
    "rag_index.db",
    "credentials.json",
    "client_secret.json",
    "client_secrets.json",
    "token.json",
})

SENSITIVE_DIR_NAMES = frozenset({
    ".git",
    ".venv",
    "venv",
    ".jarvis_undo",
    ".jarvis_logs",
    "project_vault",
    "security",
    "security_alerts",
})

SENSITIVE_EXTS = frozenset({".env", ".key", ".pem", ".p12", ".pfx", ".dpapi", ".bin", ".jvault", ".crt", ".der", ".enc"})

_SECRET_PATTERNS = (
    # PEM private keys
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.MULTILINE),
    # Well-known cloud / AI / VCS / bot API tokens
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gsk_[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{28,}|"
               r"ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
               r"AKIA[0-9A-Z]{16}|ASIA[0-9A-Z]{16}|xox[baprs]-[0-9A-Za-z-]{12,})\b"),
    # Telegram bot token format: 8-10 digits : 35 url-safe chars
    re.compile(r"\b\d{7,12}:[A-Za-z0-9_-]{30,}\b"),
    # JWTs
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    # Bearer / Authorization header values
    re.compile(r"(authorization\s*[:=]\s*bearer\s+)([^\s\"']+)|\b(bearer\s+)([A-Za-z0-9._~+/=-]{16,})", re.IGNORECASE),
    # Explicit KEY=VALUE / "password": "..." style secrets
    re.compile(
        r"\b([A-Z0-9_]*(?:API_KEY|APP_PASSWORD|PASSWORD|PASSWD|SECRET|TOKEN|PRIVATE_KEY|ACCESS_KEY|AUTH_KEY)[A-Z0-9_]*)"
        r"(\s*[:=]\s*)([\"']?)([^\s\"'\r\n,;]{6,})\3",
        re.IGNORECASE | re.MULTILINE,
    ),
)

_HIGH_ENTROPY_TOKEN_RE = re.compile(r"(?<![/\\])(?:\b|(?<=[=:\"']))([A-Za-z0-9+/_=-]{22,})(?:\b|(?=[,\"'\s]))")
_SENSITIVE_SCREEN_RE = re.compile(
    r"(\.env\b|settings\.json|1password|bitwarden|keepass|lastpass|private\s+key|"
    r"app\s+password|secret\s+key|api\s+key|token\s*[:=])",
    re.IGNORECASE,
)


def is_sensitive_path(path):
    """Return True if path is a credential, token, runtime config, or vault file that must not be indexed."""
    raw = str(path or "").strip()
    if not raw:
        return False
    norm = os.path.normcase(os.path.abspath(raw))
    parts = [p.lower() for p in norm.replace("/", os.sep).split(os.sep) if p]
    if any(p in SENSITIVE_DIR_NAMES for p in parts):
        return True
    name = os.path.basename(norm).lower()
    if name in SENSITIVE_FILENAMES:
        return True
    if name.startswith(".env"):
        return True
    ext = os.path.splitext(name)[1].lower()
    if ext in SENSITIVE_EXTS:
        return True
    if any(k in name for k in ("secret", "credential", "id_rsa", "id_ed25519", "app_password", "api_key", "bot_token")):
        return True
    return False


def shannon_entropy(text):
    if not text:
        return 0.0
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    n = float(len(text))
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _looks_like_high_entropy_secret(tok):
    if len(tok) < 22 or tok.isdigit() or tok.isalpha():
        return False
    if tok.startswith(("http", "www", "data:", "C:", "D:", "E:")):
        return False
    # Require character diversity (digits + letters, or mixed case + digits/symbols)
    has_digit = any(c.isdigit() for c in tok)
    has_upper = any(c.isupper() for c in tok)
    has_lower = any(c.islower() for c in tok)
    classes = int(has_digit) + int(has_upper) + int(has_lower) + int(any(c in "+/_=-" for c in tok))
    if classes < 3:
        return False
    # Skip camelCase/PascalCase identifiers without digits
    if not has_digit and "_" not in tok and "+" not in tok and "/" not in tok:
        return False
    return shannon_entropy(tok) >= 3.7


def redact_secrets(text):
    """Scrub API keys, tokens, passwords, private keys, and high-entropy secrets.

    Returns (redacted_text, replacement_count).
    """
    if not text:
        return "", 0
    out = str(text)
    count = 0

    for idx, pat in enumerate(_SECRET_PATTERNS):
        if idx == 4:  # Bearer
            def _repl_bearer(m):
                nonlocal count
                count += 1
                if m.group(1):
                    return m.group(1) + "[REDACTED_TOKEN]"
                return (m.group(3) or "Bearer ") + "[REDACTED_TOKEN]"
            out = pat.sub(_repl_bearer, out)
        elif idx == 5:  # KEY=VALUE
            def _repl_kv(m):
                nonlocal count
                val = m.group(4)
                if val.startswith("[REDACTED"):
                    return m.group(0)
                count += 1
                q = m.group(3) or ""
                return f"{m.group(1)}{m.group(2)}{q}[REDACTED_SECRET]{q}"
            out = pat.sub(_repl_kv, out)
        else:
            def _repl_simple(m):
                nonlocal count
                count += 1
                return "[REDACTED_SECRET]"
            out = pat.sub(_repl_simple, out)

    def _repl_entropy(m):
        nonlocal count
        tok = m.group(1)
        if tok.startswith("REDACTED"):
            return m.group(0)
        if _looks_like_high_entropy_secret(tok):
            count += 1
            return "[REDACTED_SECRET]"
        return m.group(0)

    out = _HIGH_ENTROPY_TOKEN_RE.sub(_repl_entropy, out)
    return out, count


def scrub_text(text):
    """Convenience wrapper returning only the scrubbed text."""
    clean, _ = redact_secrets(text)
    return clean


def redact_messages(messages):
    """Deep-copy and redact secrets across OpenAI-style chat messages."""
    total = 0
    cleaned = []
    for msg in (messages or []):
        if not isinstance(msg, dict):
            cleaned.append(msg)
            continue
        copy_msg = dict(msg)
        content = copy_msg.get("content")
        if isinstance(content, str):
            c_clean, cnt = redact_secrets(content)
            copy_msg["content"] = c_clean
            total += cnt
        elif isinstance(content, list):
            new_parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                    p_clean, cnt = redact_secrets(part["text"])
                    new_part = dict(part)
                    new_part["text"] = p_clean
                    new_parts.append(new_part)
                    total += cnt
                else:
                    new_parts.append(part)
            copy_msg["content"] = new_parts
        cleaned.append(copy_msg)
    return cleaned, total


class PrivacyController:
    """Tracks Local-Only mode, live routing status (Local vs. Cloud), and egress history."""

    def __init__(self, get_settings_fn=None, save_settings_fn=None, audit_fn=None, max_events=100):
        self.get_settings_fn = get_settings_fn or (lambda: {})
        self.save_settings_fn = save_settings_fn
        self.audit_fn = audit_fn
        self._lock = threading.Lock()
        self._events = deque(maxlen=max(20, int(max_events)))
        self.last_route = "local" if self.is_local_only() else "standby"
        self.last_provider = "Local" if self.is_local_only() else "Ready"

    def is_local_only(self):
        return bool((self.get_settings_fn() or {}).get("local_only", False))

    def set_local_only(self, enabled):
        val = bool(enabled)
        if self.save_settings_fn:
            st = dict(self.get_settings_fn() or {})
            st["local_only"] = val
            self.save_settings_fn(st)
        with self._lock:
            self.last_route = "local" if val else "standby"
            self.last_provider = "Ollama Local" if val else "Auto"
        self._record("privacy_mode", "local", "settings", f"local_only={val}", 0, 0, False)
        return val

    def can_use_cloud(self, purpose="llm"):
        if self.is_local_only():
            self._record("privacy_blocked", "local", purpose, "Blocked cloud call (Local-Only Mode)", 0, 0, True)
            return False
        return True

    @staticmethod
    def is_sensitive_screen(active_title="", uia_text=""):
        combined = f"{active_title or ''}\n{uia_text or ''}"
        return bool(_SENSITIVE_SCREEN_RE.search(combined))

    def _record(self, event_type, route, provider, purpose, bytes_sent, redactions, blocked):
        item = {
            "ts": time.time(),
            "time": time.strftime("%H:%M:%S"),
            "event": event_type,
            "route": route,
            "provider": provider,
            "purpose": purpose,
            "bytes": int(bytes_sent),
            "redactions": int(redactions),
            "blocked": bool(blocked),
        }
        with self._lock:
            self._events.append(item)
            if not blocked:
                self.last_route = route
                self.last_provider = provider
        if self.audit_fn:
            try:
                self.audit_fn(event_type, item)
            except Exception:
                pass
        return item

    def record_egress(self, provider, route, purpose, bytes_sent=0, redactions=0, blocked=False):
        return self._record("egress", route, provider, purpose, bytes_sent, redactions, blocked)

    def recent_events(self, limit=30):
        with self._lock:
            return list(reversed(list(self._events)[-max(1, int(limit)):]))

    def status_summary(self):
        with self._lock:
            local_only = self.is_local_only()
            return {
                "local_only": local_only,
                "last_route": "local" if local_only else self.last_route,
                "last_provider": self.last_provider,
                "cloud_calls": sum(1 for e in self._events if e["route"] == "cloud" and not e["blocked"]),
                "local_calls": sum(1 for e in self._events if e["route"] == "local" and not e["blocked"]),
                "redactions": sum(int(e["redactions"]) for e in self._events),
                "blocked": sum(1 for e in self._events if e["blocked"]),
            }
