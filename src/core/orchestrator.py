"""Roadmap Phase 5: Isolated sub-agent delegation (Researcher, Coder, Reviewer)."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import time
from typing import Any, Callable, Dict, List, Optional

from core.safety_policy import SafetyTier


@dataclass(frozen=True)
class SubAgentRoleSpec:
    name: str
    allowed_tier: SafetyTier
    system_instruction: str
    default_thinking_level: str = "medium"


ROLE_SPECS: Dict[str, SubAgentRoleSpec] = {
    "researcher": SubAgentRoleSpec(
        name="Researcher",
        allowed_tier=SafetyTier.READ_ONLY,
        system_instruction="Gather concise, cited facts using read-only lookup tools only.",
        default_thinking_level="low",
    ),
    "coder": SubAgentRoleSpec(
        name="Coder",
        allowed_tier=SafetyTier.WORKSPACE_WRITE,
        system_instruction="Implement minimal, tested edits strictly inside the active workspace.",
        default_thinking_level="medium",
    ),
    "reviewer": SubAgentRoleSpec(
        name="Reviewer",
        allowed_tier=SafetyTier.READ_ONLY,
        system_instruction="Audit code for bugs, security risks, and regressions in read-only mode.",
        default_thinking_level="high",
    ),
}


@dataclass(frozen=True)
class SubAgentReport:
    role: str
    task: str
    ok: bool
    summary: str
    allowed_tier: SafetyTier
    thinking_level: str
    elapsed_ms: float
    artifacts: List[str] = field(default_factory=list)
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "role": self.role,
            "task": self.task,
            "ok": self.ok,
            "summary": self.summary,
            "allowed_tier": self.allowed_tier.value,
            "thinking_level": self.thinking_level,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "artifacts": list(self.artifacts),
            "error": self.error,
        }


class SubAgentOrchestrator:
    """Dispatches bounded, isolated sub-agent tasks with strict safety-tier boundaries."""

    def __init__(
        self,
        runner_fn: Optional[Callable[[SubAgentRoleSpec, str, Dict[str, Any]], str]] = None,
    ) -> None:
        self._runner_fn = runner_fn
        self._history: List[SubAgentReport] = []

    def delegate(
        self,
        role: str,
        task: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> SubAgentReport:
        t0 = time.monotonic()
        role_key = (role or "").strip().lower()
        clean_task = (task or "").strip()
        if role_key not in ROLE_SPECS:
            report = SubAgentReport(
                role=role or "unknown",
                task=clean_task,
                ok=False,
                summary="",
                allowed_tier=SafetyTier.READ_ONLY,
                thinking_level="low",
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
                error=f"Unknown sub-agent role '{role}'. Expected one of: {', '.join(sorted(ROLE_SPECS))}.",
            )
            self._history.append(report)
            return report

        spec = ROLE_SPECS[role_key]
        if not clean_task:
            report = SubAgentReport(
                role=spec.name,
                task="",
                ok=False,
                summary="",
                allowed_tier=spec.allowed_tier,
                thinking_level=spec.default_thinking_level,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
                error="Task description must be non-empty.",
            )
            self._history.append(report)
            return report

        if self._runner_fn is None:
            report = SubAgentReport(
                role=spec.name,
                task=clean_task,
                ok=False,
                summary="",
                allowed_tier=spec.allowed_tier,
                thinking_level=spec.default_thinking_level,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
                error="No sub-agent runner configured.",
            )
            self._history.append(report)
            return report

        try:
            ctx = dict(context or {})
            ctx["allowed_tier"] = spec.allowed_tier.value
            ctx["thinking_level"] = spec.default_thinking_level
            output = str(self._runner_fn(spec, clean_task, ctx) or "").strip()
            report = SubAgentReport(
                role=spec.name,
                task=clean_task,
                ok=True,
                summary=output[:2000],
                allowed_tier=spec.allowed_tier,
                thinking_level=spec.default_thinking_level,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
            )
        except Exception as exc:
            report = SubAgentReport(
                role=spec.name,
                task=clean_task,
                ok=False,
                summary="",
                allowed_tier=spec.allowed_tier,
                thinking_level=spec.default_thinking_level,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
                error=str(exc)[:300],
            )
        self._history.append(report)
        return report

    def history(self, limit: int = 20) -> List[Dict[str, Any]]:
        return [r.to_dict() for r in self._history[-max(1, int(limit)) :]]


def load_cron_yaml(path: str) -> List[Dict[str, Any]]:
    """Lightweight stdlib-only parser for workspace/CRON.yaml routine entries."""
    if not path or not os.path.isfile(path):
        return []
    routines: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw_lines = f.readlines()
    except OSError:
        return []

    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped == "routines:":
            continue
        if stripped.startswith("- "):
            if current:
                routines.append(current)
            current = {}
            rest = stripped[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                current[k.strip()] = _parse_yaml_scalar(v.strip())
        elif current is not None and ":" in stripped:
            k, v = stripped.split(":", 1)
            current[k.strip()] = _parse_yaml_scalar(v.strip())
    if current:
        routines.append(current)
    return routines


def _parse_yaml_scalar(raw: str) -> Any:
    val = raw.strip().strip('"').strip("'")
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return val
