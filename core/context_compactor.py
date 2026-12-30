"""Roadmap Phase 3: Session context compaction and persistent owner profile loader."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence


_FILE_REF_RE = re.compile(
    r"(?:[A-Za-z0-9_.\-/\\]+?\.(?:py|md|json|yaml|yml|toml|txt|csv|env|bat|ps1|onnx|db))"
)
_DECISION_RE = re.compile(
    r"\b(decided|agreed|will use|switch(?:ed)? to|kept|preserved|fixed|enabled|disabled|configured)\b",
    re.IGNORECASE,
)


def estimate_tokens(text: str) -> int:
    """Fast heuristic token count (~4 chars/token) requiring no external tokenizer."""
    raw = str(text or "")
    if not raw:
        return 0
    return max(1, (len(raw) + 3) // 4)


def estimate_messages_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    total = 0
    for msg in messages:
        total += 4  # per-message framing overhead
        content = msg.get("content", "")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    total += estimate_tokens(str(part.get("text", "")))
                else:
                    total += estimate_tokens(str(part))
        else:
            total += estimate_tokens(str(content))
    return total


@dataclass
class SessionState:
    """Structured compacted representation of older conversation turns."""

    active_goals: List[str] = field(default_factory=list)
    decisions: List[str] = field(default_factory=list)
    file_refs: List[str] = field(default_factory=list)
    compacted_turns: int = 0
    summary_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "active_goals": list(self.active_goals),
            "decisions": list(self.decisions),
            "file_refs": list(self.file_refs),
            "compacted_turns": int(self.compacted_turns),
            "summary_text": self.summary_text,
        }

    def as_system_message(self) -> Dict[str, str]:
        lines = [f"[Compacted Session State — {self.compacted_turns} earlier messages]"]
        if self.active_goals:
            lines.append("Active goals: " + "; ".join(self.active_goals))
        if self.decisions:
            lines.append("Key decisions: " + "; ".join(self.decisions))
        if self.file_refs:
            lines.append("Referenced files: " + ", ".join(self.file_refs))
        if self.summary_text:
            lines.append("Summary: " + self.summary_text)
        return {"role": "system", "content": "\n".join(lines)}


def _dedupe_keep_order(items: Sequence[str], limit: int = 12) -> List[str]:
    seen: set[str] = set()
    out: List[str] = []
    for item in items:
        clean = item.strip()
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
        if len(out) >= limit:
            break
    return out


class SessionCompactor:
    """Compacts long chat histories while keeping the most recent turns verbatim."""

    def __init__(
        self,
        max_tokens: int = 100_000,
        keep_recent_turns: int = 6,
        summarizer: Optional[Callable[[Sequence[Mapping[str, Any]]], str]] = None,
    ) -> None:
        self.max_tokens = max(256, int(max_tokens))
        self.keep_recent_turns = max(1, int(keep_recent_turns))
        self._summarizer = summarizer

    def _extract_state(
        self,
        older: Sequence[Mapping[str, Any]],
        prior_state: Optional[SessionState] = None,
    ) -> SessionState:
        goals = list(prior_state.active_goals) if prior_state else []
        decisions = list(prior_state.decisions) if prior_state else []
        file_refs = list(prior_state.file_refs) if prior_state else []
        compacted_turns = (prior_state.compacted_turns if prior_state else 0) + len(older)

        for msg in older:
            role = str(msg.get("role", "")).lower()
            content = str(msg.get("content", "")).strip()
            if not content:
                continue
            for match in _FILE_REF_RE.findall(content):
                file_refs.append(match)
            first_line = content.splitlines()[0][:180]
            if role == "user":
                goals.append(first_line)
            elif _DECISION_RE.search(content):
                decisions.append(first_line)

        summary_text = ""
        if self._summarizer is not None:
            try:
                summary_text = str(self._summarizer(older) or "").strip()[:1500]
            except Exception:
                summary_text = ""
        elif prior_state and prior_state.summary_text:
            summary_text = prior_state.summary_text

        return SessionState(
            active_goals=_dedupe_keep_order(goals[-10:], limit=8),
            decisions=_dedupe_keep_order(decisions[-10:], limit=8),
            file_refs=_dedupe_keep_order(file_refs[-20:], limit=15),
            compacted_turns=compacted_turns,
            summary_text=summary_text,
        )

    def compact(
        self,
        messages: Sequence[Mapping[str, Any]],
        prior_state: Optional[SessionState] = None,
    ) -> tuple[List[Dict[str, Any]], Optional[SessionState], bool]:
        """Return (compacted_messages, new_state, was_compacted).

        If estimated token usage is <= max_tokens, returns messages unchanged.
        """
        msgs = [dict(m) for m in messages]
        if estimate_messages_tokens(msgs) <= self.max_tokens:
            return msgs, prior_state, False

        system_msgs = [m for m in msgs if m.get("role") == "system"]
        non_system = [m for m in msgs if m.get("role") != "system"]
        if len(non_system) <= self.keep_recent_turns:
            return msgs, prior_state, False

        split_idx = len(non_system) - self.keep_recent_turns
        older = non_system[:split_idx]
        recent = non_system[split_idx:]
        new_state = self._extract_state(older, prior_state=prior_state)

        compacted = list(system_msgs)
        compacted.append(new_state.as_system_message())
        compacted.extend(recent)
        return compacted, new_state, True


def load_owner_profile(base_dir: str = ".", rel_path: str = os.path.join("workspace", "PROFILE.md")) -> str:
    """Load persistent owner profile Markdown for system prompt injection; returns '' if absent."""
    path = rel_path if os.path.isabs(rel_path) else os.path.join(base_dir, rel_path)
    if not os.path.isfile(path):
        return ""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read().strip()[:4000]
    except OSError:
        return ""
