"""Adaptive tiered model router (Fast, Reasoning/Tool, Vision) with telemetry & HUD override."""
import os
import re
import threading

from core.safety_policy import route_thinking_level


TIER_MODES = ("auto", "fast", "reasoning", "local")

DEFAULT_FAST_MODEL = os.getenv("JARVIS_FAST_MODEL", "openai/gpt-oss-20b")
DEFAULT_REASONING_MODEL = os.getenv("JARVIS_REASONING_MODEL", "openai/gpt-oss-120b")
DEFAULT_VISION_MODEL = os.getenv("JARVIS_VISION_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct")


def get_tier_budget(tier: str) -> dict:
    """Return strict per-tier (timeout_s, max_retries, max_tool_steps) budget."""
    t = str(tier or "reasoning").strip().lower()
    if t == "fast":
        return {"timeout_s": 12.0, "max_retries": 1, "max_tool_steps": 2}
    if t == "vision":
        return {"timeout_s": 22.0, "max_retries": 1, "max_tool_steps": 2}
    if t == "local":
        return {"timeout_s": 20.0, "max_retries": 0, "max_tool_steps": 2}
    return {"timeout_s": 25.0, "max_retries": 1, "max_tool_steps": 3}

_COMPLEX_RE = re.compile(
    r"\b(code|python|c\+\+|javascript|sql|debug|refactor|error|traceback|stack\s*trace|exception|"
    r"plan|steps|workflow|compare|analyze|architecture|design|write\s+a\s+script|explain\s+in\s+detail|"
    r"file|folder|install|search\s+my|email|calendar|schedule|mcp|git|terminal|test)\b",
    re.IGNORECASE,
)


class ModelRouter:
    """Routes requests across Fast, Reasoning, and Vision tiers with Local-Only / Ollama awareness."""

    def __init__(
        self,
        get_settings_fn=None,
        save_settings_fn=None,
        privacy_ctrl=None,
        offline_llm=None,
        audit_logger=None,
    ):
        self.get_settings_fn = get_settings_fn or (lambda: {})
        self.save_settings_fn = save_settings_fn
        self.privacy_ctrl = privacy_ctrl
        self.offline_llm = offline_llm
        self.audit_logger = audit_logger
        self._lock = threading.Lock()
        self.stats = {
            "fast": {"calls": 0, "total_ms": 0.0, "tokens": 0, "last_model": ""},
            "reasoning": {"calls": 0, "total_ms": 0.0, "tokens": 0, "last_model": ""},
            "vision": {"calls": 0, "total_ms": 0.0, "tokens": 0, "last_model": ""},
            "local": {"calls": 0, "total_ms": 0.0, "tokens": 0, "last_model": ""},
        }
        self.last_decision = {"tier": "reasoning", "route": "cloud", "model": DEFAULT_REASONING_MODEL, "reason": "init"}

    def mode(self):
        m = str((self.get_settings_fn() or {}).get("model_tier_mode", "auto")).strip().lower()
        return m if m in TIER_MODES else "auto"

    def set_mode(self, new_mode):
        m = str(new_mode or "").strip().lower()
        if m not in TIER_MODES:
            return False
        if self.save_settings_fn:
            st = dict(self.get_settings_fn() or {})
            st["model_tier_mode"] = m
            self.save_settings_fn(st)
        return True

    def model_for_tier(self, tier):
        st = self.get_settings_fn() or {}
        if tier == "fast":
            return str(st.get("fast_model") or DEFAULT_FAST_MODEL).strip()
        if tier == "vision":
            return str(st.get("vision_model") or DEFAULT_VISION_MODEL).strip()
        return str(st.get("reasoning_model") or DEFAULT_REASONING_MODEL).strip()

    def _local_model_for(self, tier):
        if not self.offline_llm:
            return None
        if tier == "vision" and hasattr(self.offline_llm, "available_vision_model"):
            return self.offline_llm.available_vision_model()
        return self.offline_llm.available_model()

    def select_route(self, task_kind="chat", text="", has_tools=False, has_image=False, has_api_key=None):
        """Return routing decision: {tier, route, model, local_model, reason}."""
        local_only = bool(self.privacy_ctrl and self.privacy_ctrl.is_local_only())
        override = self.mode()
        tk = str(task_kind or "chat").lower()
        body = (text or "").strip()

        has_urdu_script = bool(re.search(r"[\u0600-\u06FF]", body))
        is_multiline_or_long = ("\n" in body) or (len(body.split()) > 25)
        if has_image or tk == "vision":
            tier = "vision"
            reason = "image_or_vision_task"
        elif override == "fast" and not has_tools and not has_urdu_script:
            tier = "fast"
            reason = "manual_fast_override"
        elif override == "reasoning":
            tier = "reasoning"
            reason = "manual_reasoning_override"
        elif override == "local":
            tier = "local"
            reason = "manual_local_override"
        elif has_urdu_script:
            tier = "reasoning"
            reason = "urdu_script_requires_reasoning_model"
        elif is_multiline_or_long:
            tier = "reasoning"
            reason = "long_or_multiline_prompt"
        elif tk in ("translate", "to_english", "self_learn", "summary_short"):
            tier = "fast"
            reason = f"lightweight_task:{tk}"
        elif has_tools or tk in ("tool_agent", "code", "planning"):
            tier = "reasoning"
            reason = f"complex_or_tools:{tk}"
        elif len(body) <= 95 and not _COMPLEX_RE.search(body):
            tier = "fast"
            reason = "short_simple_query"
        else:
            tier = "reasoning"
            reason = "reasoning_default"

        cloud_model = self.model_for_tier("vision" if tier == "vision" else ("fast" if tier == "fast" else "reasoning"))
        has_key = bool(os.getenv("GROQ_API_KEY")) if has_api_key is None else bool(has_api_key)

        if local_only or override == "local" or not has_key:
            local_model = self._local_model_for("vision" if tier == "vision" else tier)
            route = "local"
            chosen_model = local_model or ("ollama-unavailable" if local_only or override == "local" else cloud_model)
            eff_tier = "local" if tier != "vision" else "vision"
        else:
            local_model = None
            route = "cloud"
            chosen_model = cloud_model
            eff_tier = tier

        decision = {
            "tier": eff_tier,
            "requested_tier": tier,
            "route": route,
            "model": chosen_model,
            "cloud_model": cloud_model,
            "local_model": local_model,
            "thinking_level": route_thinking_level(body, has_tools=has_tools),
            "reason": reason,
        }
        with self._lock:
            self.last_decision = decision
        return decision

    def record_call(self, tier, route, model, latency_ms, usage=None, purpose="llm", error=""):
        key = tier if tier in self.stats else ("local" if route == "local" else "reasoning")
        tok_total = 0
        if isinstance(usage, dict):
            tok_total = int(usage.get("total_tokens") or (int(usage.get("prompt_tokens", 0)) + int(usage.get("completion_tokens", 0))))
        with self._lock:
            bucket = self.stats[key]
            bucket["calls"] += 1
            bucket["total_ms"] += float(latency_ms or 0.0)
            bucket["tokens"] += tok_total
            bucket["last_model"] = str(model or "")
        if self.audit_logger:
            self.audit_logger.log_event(
                "llm_call",
                details={"purpose": purpose},
                route=route,
                tier=key,
                model=model,
                latency_ms=latency_ms,
                tokens=usage if isinstance(usage, dict) else None,
                error=error,
            )

    def summary(self):
        with self._lock:
            out = {}
            for k, v in self.stats.items():
                calls = v["calls"]
                out[k] = {
                    "calls": calls,
                    "avg_ms": round(v["total_ms"] / calls, 1) if calls else 0.0,
                    "tokens": v["tokens"],
                    "last_model": v["last_model"],
                }
            return {
                "mode": self.mode(),
                "last": dict(self.last_decision),
                "tiers": out,
            }
