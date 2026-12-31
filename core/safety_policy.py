"""Roadmap Phase 1-2 & 4: SafetyTier classifier and bounded ReAct loop circuit breaker."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Dict, Mapping, Optional, Tuple


class SafetyTier(str, Enum):
    """Canonical safety tier for every built-in and MCP tool call."""

    READ_ONLY = "READ_ONLY"
    WORKSPACE_WRITE = "WORKSPACE_WRITE"
    EXTERNAL_OR_DESTRUCTIVE = "EXTERNAL_OR_DESTRUCTIVE"


_MCP_WRITE_RE = re.compile(
    r"(write|create|update|edit|delete|remove|drop|truncate|send|post|put|patch|"
    r"push|merge|commit|deploy|exec|run|shell|bash|powershell|cmd|install|upload|share)",
    re.IGNORECASE,
)

_DESTRUCTIVE_ACTIONS = frozenset({
    "delete", "remove", "wipe", "clear", "clear_all", "push", "force_push",
    "send", "send_email", "send_whatsapp", "install", "uninstall", "shutdown",
    "restart", "sleep", "lock", "overwrite", "format", "kill", "terminate",
})

_READ_ONLY_ACTIONS = frozenset({
    "read", "get", "list", "search", "find", "inspect", "status", "health",
    "time", "weather", "fetch", "summary", "summarize", "diff", "log", "check",
})

_READ_ONLY_TOOLS = frozenset({
    "search_files", "read_file", "find_on_laptop", "memory_search",
    "recall_memory", "rag_search", "get_time", "get_weather", "web_search",
    "inspect_screen", "list_tasks", "list_reminders", "list_routines",
    "youtube_analytics", "youtube_read_comments", "youtube_generate_seo",
})

_WORKSPACE_WRITE_TOOLS = frozenset({
    "write_file", "create_file", "create_folder", "edit_file", "remember_fact",
    "add_task", "add_reminder", "save_project_note", "organize_folder",
})

_EXTERNAL_OR_DESTRUCTIVE_TOOLS = frozenset({
    "send_email", "send_whatsapp", "send_message", "install_package",
    "install_app", "run_command", "git_push", "delete_file", "system_power",
    "schedule_message", "undo_last_action",
    "youtube_upload_video", "youtube_post_reply",
})

_COMPLEX_THINK_RE = re.compile(
    r"\b(debug|refactor|architecture|design|plan|multi[- ]step|traceback|exception|"
    r"root\s+cause|optimize|security|audit|test\s+suite|migrate)\b",
    re.IGNORECASE,
)
_TOOL_THINK_RE = re.compile(
    r"\b(file|folder|email|calendar|git|search|remind|task|schedule|mcp|run|check|status)\b",
    re.IGNORECASE,
)


def route_thinking_level(prompt: str, has_tools: bool = False, requested: str = "auto") -> str:
    """Select dynamic thinking_level ('low', 'medium', 'high') for cost/latency control."""
    req = (requested or "auto").strip().lower()
    if req in ("low", "medium", "high"):
        return req
    text = (prompt or "").strip()
    if not text:
        return "low"
    if _COMPLEX_THINK_RE.search(text) or len(text) > 500:
        return "high"
    if has_tools or _TOOL_THINK_RE.search(text):
        return "medium"
    return "low"


@dataclass(frozen=True)
class SafetyDecision:
    tool_name: str
    tier: SafetyTier
    requires_approval: bool
    reason: str


class SafetyPolicy:
    """Classifies built-in and external MCP tool calls into strict safety tiers."""

    def __init__(self, extra_overrides: Optional[Mapping[str, SafetyTier]] = None) -> None:
        self._overrides: Dict[str, SafetyTier] = dict(extra_overrides or {})

    def classify(
        self,
        tool_name: str,
        args: Optional[Mapping[str, Any]] = None,
        is_mcp: bool = False,
    ) -> SafetyDecision:
        name = (tool_name or "").strip()
        low_name = name.lower()
        act = str((args or {}).get("action") or "").strip().lower()

        if name in self._overrides:
            tier = self._overrides[name]
            return SafetyDecision(
                tool_name=name,
                tier=tier,
                requires_approval=(tier == SafetyTier.EXTERNAL_OR_DESTRUCTIVE),
                reason=f"override:{tier.value}",
            )

        # Any explicit destructive action overrides tool-level defaults
        if act in _DESTRUCTIVE_ACTIONS:
            return SafetyDecision(
                tool_name=name,
                tier=SafetyTier.EXTERNAL_OR_DESTRUCTIVE,
                requires_approval=True,
                reason=f"destructive_action:{act}",
            )

        # MCP external tools: auto-tag any write/mutate/exec operation as EXTERNAL_OR_DESTRUCTIVE
        if is_mcp or low_name.startswith("mcp_") or low_name.startswith("mcp:"):
            if _MCP_WRITE_RE.search(low_name) or (act and act not in _READ_ONLY_ACTIONS):
                return SafetyDecision(
                    tool_name=name,
                    tier=SafetyTier.EXTERNAL_OR_DESTRUCTIVE,
                    requires_approval=True,
                    reason="mcp_write_operation",
                )
            return SafetyDecision(
                tool_name=name,
                tier=SafetyTier.READ_ONLY,
                requires_approval=False,
                reason="mcp_read_only",
            )

        if low_name in _EXTERNAL_OR_DESTRUCTIVE_TOOLS:
            return SafetyDecision(
                tool_name=name,
                tier=SafetyTier.EXTERNAL_OR_DESTRUCTIVE,
                requires_approval=True,
                reason="external_or_destructive_tool",
            )

        if low_name == "system_control":
            if act in _READ_ONLY_ACTIONS:
                return SafetyDecision(name, SafetyTier.READ_ONLY, False, f"read_only_action:{act}")
            return SafetyDecision(
                name, SafetyTier.EXTERNAL_OR_DESTRUCTIVE, True, f"system_control:{act or 'unknown'}"
            )

        if low_name == "screen_computer_use":
            if act == "inspect":
                return SafetyDecision(name, SafetyTier.READ_ONLY, False, "screen_inspect")
            return SafetyDecision(
                name, SafetyTier.EXTERNAL_OR_DESTRUCTIVE, True, f"screen_control:{act or 'unknown'}"
            )

        if low_name in _WORKSPACE_WRITE_TOOLS:
            return SafetyDecision(name, SafetyTier.WORKSPACE_WRITE, False, "workspace_write_tool")

        if low_name in _READ_ONLY_TOOLS:
            return SafetyDecision(name, SafetyTier.READ_ONLY, False, "read_only_tool")

        if act in _READ_ONLY_ACTIONS:
            return SafetyDecision(name, SafetyTier.READ_ONLY, False, f"read_only_action:{act}")

        # Fail closed: unknown tools require explicit approval
        return SafetyDecision(
            tool_name=name,
            tier=SafetyTier.EXTERNAL_OR_DESTRUCTIVE,
            requires_approval=True,
            reason="unknown_tool_fail_closed",
        )


@dataclass
class BoundedLoopGuard:
    """Circuit breaker enforcing max ReAct iterations plus token/cost accounting."""

    max_iterations: int = 12
    max_tokens: int = 200_000
    input_cost_per_1k: float = 0.0
    output_cost_per_1k: float = 0.0
    iterations: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    tool_calls: int = 0
    stopped_reason: str = ""
    _history: list[Tuple[int, int]] = field(default_factory=list, repr=False)

    def can_continue(self) -> bool:
        if self.iterations >= max(1, int(self.max_iterations)):
            self.stopped_reason = f"max_iterations_reached ({self.max_iterations})"
            return False
        if self.total_tokens >= max(1, int(self.max_tokens)):
            self.stopped_reason = f"max_tokens_reached ({self.max_tokens})"
            return False
        return True

    def record_step(
        self,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        tool_call_count: int = 0,
    ) -> None:
        self.iterations += 1
        pt = max(0, int(prompt_tokens))
        ct = max(0, int(completion_tokens))
        self.prompt_tokens += pt
        self.completion_tokens += ct
        self.tool_calls += max(0, int(tool_call_count))
        self._history.append((pt, ct))

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def estimated_cost_usd(self) -> float:
        return round(
            (self.prompt_tokens / 1000.0) * self.input_cost_per_1k
            + (self.completion_tokens / 1000.0) * self.output_cost_per_1k,
            6,
        )

    def summary(self) -> Dict[str, Any]:
        return {
            "iterations": self.iterations,
            "max_iterations": self.max_iterations,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "tool_calls": self.tool_calls,
            "estimated_cost_usd": self.estimated_cost_usd,
            "stopped_reason": self.stopped_reason,
        }
