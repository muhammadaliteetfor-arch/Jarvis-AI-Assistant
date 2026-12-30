"""Thread-safe FIFO approval queue with per-request Event blocking and scoped auto-approve."""
from collections import deque
import re
import threading
import time
import uuid


CRITICAL_CATEGORIES = frozenset({
    "irreversible_wipe",
    "credential_vault",
    "outbound_send",
    "code_push",
    "system_power",
    "file_overwrite",
})

LOW_RISK_CATEGORIES = frozenset({
    "app_control",
    "non_destructive",
})

_CRITICAL_TEXT_RE = re.compile(
    r"\b(forget|wipe|clear\s+(?:all\s+)?tasks|clear\s+(?:all\s+)?(?:alarms|reminders)|"
    r"delete\s+routine|overwrite|git\s+push|push\s+code|force\s+push|"
    r"shut\s*down|restart|sign\s+out|log\s+off|sleep|hibernate|"
    r"vault|encrypt|unlock|face|voiceprint|password|credential|token|"
    r"send\s+(?:whatsapp|email|sms|message)|schedule\s+(?:whatsapp|email)|call\s+)\b",
    re.IGNORECASE,
)


class ApprovalRequest:
    """Single queued approval request backed by its own threading.Event."""

    def __init__(self, label, category="general", action=None, wait_for_caller=False, timeout_s=45.0):
        self.request_id = uuid.uuid4().hex[:10]
        self.label = str(label or "perform action")
        self.category = str(category or "general")
        self.action = action
        self.wait_for_caller = bool(wait_for_caller)
        self.timeout_s = float(timeout_s)
        self.created_at = time.time()
        self.event = threading.Event()
        self.status = "pending"  # pending | approved | denied | timed_out
        self.result = None
        self.error = ""

    def to_dict(self):
        return {
            "request_id": self.request_id,
            "label": self.label,
            "category": self.category,
            "created_at": self.created_at,
            "status": self.status,
            "critical": self.category in CRITICAL_CATEGORIES or bool(_CRITICAL_TEXT_RE.search(self.label)),
        }


class ApprovalGate:
    """FIFO confirmation queue supporting both async UI/voice callbacks and sync tool blocking."""

    def __init__(self, is_auto_approve_fn=None, on_change=None, audit_fn=None):
        self._lock = threading.Lock()
        self._queue = deque()
        self._by_id = {}
        self._session_scopes = {}  # scope -> expiry_ts
        self.is_auto_approve_fn = is_auto_approve_fn or (lambda: False)
        self.on_change = on_change
        self.audit_fn = audit_fn

    @staticmethod
    def is_critical(category, label=""):
        if category in CRITICAL_CATEGORIES:
            return True
        return bool(_CRITICAL_TEXT_RE.search(label or ""))

    def authorize_session_scope(self, scope, ttl_seconds=900):
        """Grant explicit scoped session authorization (never used for irreversible_wipe or code_push)."""
        sc = str(scope or "").strip().lower()
        if not sc or sc in ("irreversible_wipe", "code_push"):
            return False
        with self._lock:
            self._session_scopes[sc] = time.time() + max(30.0, float(ttl_seconds))
        self._audit("approval_scope_granted", {"scope": sc, "ttl_seconds": ttl_seconds})
        return True

    def revoke_session_scopes(self):
        with self._lock:
            self._session_scopes.clear()
        self._audit("approval_scopes_revoked", {})

    def active_session_scopes(self):
        now = time.time()
        with self._lock:
            self._session_scopes = {k: v for k, v in self._session_scopes.items() if v > now}
            return dict(self._session_scopes)

    def can_auto_approve(self, category, label=""):
        cat = str(category or "general")
        if cat in ("irreversible_wipe", "code_push"):
            return False
        now = time.time()
        with self._lock:
            self._session_scopes = {k: v for k, v in self._session_scopes.items() if v > now}
            if cat in self._session_scopes:
                return True
        if self.is_critical(cat, label):
            return False
        if cat in LOW_RISK_CATEGORIES and bool(self.is_auto_approve_fn()):
            return True
        return False

    def _audit(self, event_type, details):
        if self.audit_fn:
            try:
                self.audit_fn(event_type, details)
            except Exception:
                pass

    def _notify_change(self):
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def _prune_expired_async(self):
        """Drop stale non-waiting voice confirmations older than their timeout."""
        now = time.time()
        pruned = []
        with self._lock:
            kept = deque()
            for req in self._queue:
                if not req.wait_for_caller and (now - req.created_at) >= req.timeout_s:
                    req.status = "timed_out"
                    req.event.set()
                    self._by_id.pop(req.request_id, None)
                    pruned.append(req)
                else:
                    kept.append(req)
            self._queue = kept
        for req in pruned:
            self._audit("approval_timed_out", req.to_dict())
        if pruned:
            self._notify_change()

    def pending_count(self):
        self._prune_expired_async()
        with self._lock:
            return len(self._queue)

    def peek(self):
        self._prune_expired_async()
        with self._lock:
            return self._queue[0].to_dict() if self._queue else None

    def list_pending(self):
        self._prune_expired_async()
        with self._lock:
            return [r.to_dict() for r in self._queue]

    def enqueue(self, label, action=None, category="general", speak_fn=None, timeout_s=45.0, wait=False):
        """Queue an approval request. If wait=True, blocks until approved, denied, or timed_out."""
        if self.can_auto_approve(category, label):
            self._audit("approval_auto_approved", {"label": label, "category": category})
            res = None
            err = ""
            if callable(action):
                if wait:
                    try:
                        res = action()
                    except Exception as e:
                        err = str(e)
                else:
                    threading.Thread(target=self._run_async_action, args=(action, label), daemon=True).start()
            return {"status": "approved", "auto": True, "request_id": "", "result": res, "error": err}

        req = ApprovalRequest(label=label, category=category, action=action, wait_for_caller=wait, timeout_s=timeout_s)
        with self._lock:
            self._queue.append(req)
            self._by_id[req.request_id] = req

        self._audit("approval_requested", req.to_dict())
        self._notify_change()

        if speak_fn:
            try:
                speak_fn(f"Are you sure you want to {label}? Say Jarvis yes to confirm, or Jarvis no to cancel.")
            except Exception:
                pass

        if not wait:
            return {"status": "pending", "auto": False, "request_id": req.request_id, "result": None, "error": ""}

        signaled = req.event.wait(timeout=max(1.0, float(timeout_s)))
        if not signaled:
            with self._lock:
                if req.status == "pending":
                    req.status = "timed_out"
                    try:
                        self._queue.remove(req)
                    except ValueError:
                        pass
                    self._by_id.pop(req.request_id, None)
                    req.event.set()
            self._audit("approval_timed_out", req.to_dict())
            self._notify_change()
            return {"status": "timed_out", "auto": False, "request_id": req.request_id, "result": None, "error": ""}

        if req.status == "approved" and callable(req.action):
            try:
                req.result = req.action()
            except Exception as e:
                req.error = str(e)
        return {
            "status": req.status,
            "auto": False,
            "request_id": req.request_id,
            "result": req.result,
            "error": req.error,
        }

    def _run_async_action(self, action, label):
        try:
            action()
        except Exception as e:
            self._audit("approval_action_error", {"label": label, "error": str(e)})

    def resolve(self, approved, request_id=None):
        """Resolve the specified request ID or the FIFO head request."""
        self._prune_expired_async()
        with self._lock:
            if not self._queue:
                return None
            if request_id:
                req = self._by_id.get(request_id)
                if req is None:
                    return None
                try:
                    self._queue.remove(req)
                except ValueError:
                    pass
                self._by_id.pop(request_id, None)
            else:
                req = self._queue.popleft()
                self._by_id.pop(req.request_id, None)

            req.status = "approved" if approved else "denied"
            req.event.set()

        self._audit("approval_" + req.status, req.to_dict())
        self._notify_change()

        if approved and not req.wait_for_caller and callable(req.action):
            threading.Thread(target=self._run_async_action, args=(req.action, req.label), daemon=True).start()
        return req.to_dict()

    def clear_all(self, status="denied"):
        with self._lock:
            items = list(self._queue)
            self._queue.clear()
            self._by_id.clear()
            for req in items:
                req.status = status
                req.event.set()
        if items:
            self._notify_change()
        return len(items)
