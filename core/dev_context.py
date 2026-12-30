"""Deep developer context builder: workspace Git metadata, editor focus, project notes, and hybrid RAG."""
import os
import re
import subprocess

from core.laptop_ops import resolve_target_dir
from core.privacy import is_sensitive_path, redact_secrets
from core.win_uia import get_focused_editor_context


_CODING_QUERY_RE = re.compile(
    r"\b(code|bug|error|traceback|exception|file|files|function|class|module|script|project|"
    r"repo|git|branch|commit|diff|test|tests|build|note|notes|doc|docs|pdf|how\s+does|where\s+is|refactor|fix)\b",
    re.IGNORECASE,
)


def _run_git(args, cwd, timeout=2.0):
    try:
        res = subprocess.run(
            ["git"] + list(args),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            return (res.stdout or "").strip()
    except Exception:
        pass
    return ""


def get_git_context(workspace_dir):
    """Return compact branch, status, and diff stat dict for workspace_dir (empty if not a git repo)."""
    if not workspace_dir or not os.path.isdir(workspace_dir):
        return {}
    branch = _run_git(["rev-parse", "--abbrev-ref", "HEAD"], workspace_dir) or _run_git(
        ["symbolic-ref", "--short", "HEAD"], workspace_dir
    )
    if not branch:
        return {}
    status = _run_git(["status", "--short"], workspace_dir)
    diff_stat = _run_git(["diff", "--stat"], workspace_dir)
    status_lines = [ln for ln in status.splitlines() if ln.strip()][:12]
    return {
        "branch": branch,
        "status_short": "\n".join(status_lines),
        "diff_stat": "\n".join(diff_stat.splitlines()[-6:]) if diff_stat else "",
    }


def extract_editor_file(active_title, workspace_dir):
    """Best-effort resolution of the currently open file from editor window title."""
    title = (active_title or "").strip()
    if not title or not workspace_dir or not os.path.isdir(workspace_dir):
        return ""
    # Typical VS Code title: "offline_ai.py - Project.python - Copy - Visual Studio Code"
    parts = [p.strip() for p in title.split(" - ") if p.strip()]
    if not parts:
        return ""
    cand = parts[0].lstrip("●•* ").strip()
    if "." not in cand or len(cand) > 100:
        return ""
    direct = os.path.join(workspace_dir, cand)
    if os.path.isfile(direct) and not is_sensitive_path(direct):
        return direct
    for dirpath, dirnames, filenames in os.walk(workspace_dir):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("__pycache__", "node_modules", "venv", ".venv")]
        if cand in filenames:
            full = os.path.join(dirpath, cand)
            if not is_sensitive_path(full):
                return full
    return ""


def should_pre_retrieve(question):
    return bool(_CODING_QUERY_RE.search(question or ""))


def gather_dev_context(
    question,
    active_title="",
    project_dir=".",
    rag=None,
    project_notes=None,
    include_uia=True,
    rag_k=3,
):
    """Collect workspace git info, active editor file/selection, project notes, and hybrid RAG snippets."""
    ws_dir = resolve_target_dir("", active_title, project_dir)
    if not os.path.isdir(ws_dir):
        ws_dir = os.path.abspath(project_dir)

    git_info = get_git_context(ws_dir)
    editor_file = extract_editor_file(active_title, ws_dir)
    uia_ctx = get_focused_editor_context(max_chars=600) if include_uia else {}

    proj_name = os.path.basename(os.path.abspath(ws_dir))
    notes_txt = project_notes.summary_for_prompt(proj_name, max_chars=700) if project_notes else ""

    rag_hits = []
    if rag and should_pre_retrieve(question):
        try:
            search_fn = getattr(rag, "hybrid_search", None) or rag.search
            rag_hits = search_fn(question, k=rag_k)
        except Exception:
            rag_hits = []

    sections = []
    if git_info:
        g_line = f"Git branch: {git_info['branch']}"
        if git_info.get("status_short"):
            g_line += f"\nGit status:\n{git_info['status_short']}"
        if git_info.get("diff_stat"):
            g_line += f"\nGit diff stat:\n{git_info['diff_stat']}"
        sections.append(g_line)

    if editor_file:
        sections.append(f"Active editor file: {os.path.relpath(editor_file, ws_dir) if ws_dir in editor_file else editor_file}")

    if uia_ctx.get("selection"):
        sections.append(f"Editor selection:\n{uia_ctx['selection'][:500]}")

    if notes_txt:
        sections.append(f"Project notes ({proj_name}):\n{notes_txt}")

    if rag_hits:
        snippets = "\n".join(f"- [{h['name']}] {redact_secrets(h['snippet'])[0][:280]}" for h in rag_hits)
        sections.append(f"Relevant indexed project snippets:\n{snippets}")

    return {
        "workspace_dir": ws_dir,
        "git": git_info,
        "editor_file": editor_file,
        "uia": uia_ctx,
        "rag_hits": rag_hits,
        "prompt_block": "\n\n".join(sections),
    }
