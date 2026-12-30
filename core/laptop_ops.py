"""Laptop intelligence: active window context, scoped folder/file creation, fast file finder, and safe installer."""
import difflib
import os
import re
import subprocess
import sys

from core.privacy import is_sensitive_path

_SKIP_DIRS = {
    "windows", "program files", "program files (x86)", "programdata", "appdata",
    "$recycle.bin", "system volume information", "node_modules", ".git", "__pycache__",
    ".venv", "venv", "site-packages", "temp", "tmp", "project_vault", ".jarvis_undo", ".jarvis_logs",
}


def get_active_window_title():
    try:
        import pygetwindow as gw
        win = gw.getActiveWindow()
        return (win.title or "").strip() if win else ""
    except Exception:
        return ""


def _guess_vscode_dir(title, project_dir):
    """Best-effort match of the folder currently open in VS Code from its window title."""
    # VS Code title format: "<file> - <folder> - Visual Studio Code" or "<folder> - Visual Studio Code"
    parts = [p.strip() for p in (title or "").split(" - ") if p.strip()]
    folder_hint = ""
    for p in reversed(parts):
        if "visual studio code" in p.lower():
            continue
        folder_hint = p
        break
    if folder_hint:
        if os.path.basename(project_dir).lower() == folder_hint.lower():
            return project_dir
        home = os.path.expanduser("~")
        for base in (os.path.join(home, "Desktop"), os.path.join(home, "Documents"),
                     os.path.join(home, "Downloads"), os.path.dirname(project_dir)):
            cand = os.path.join(base, folder_hint)
            if os.path.isdir(cand):
                return cand
    return project_dir


def resolve_target_dir(location_hint, active_title, project_dir):
    """Choose the smartest directory from explicit hint or active window context (VS Code / Desktop / Explorer)."""
    hint = (location_hint or "").strip().lower()
    home = os.path.expanduser("~")
    known = {
        "desktop": os.path.join(home, "Desktop"),
        "documents": os.path.join(home, "Documents"),
        "downloads": os.path.join(home, "Downloads"),
        "pictures": os.path.join(home, "Pictures"),
        "music": os.path.join(home, "Music"),
        "videos": os.path.join(home, "Videos"),
        "project": project_dir,
        "workspace": project_dir,
        "jarvis": project_dir,
        "vs code": _guess_vscode_dir(active_title, project_dir),
        "vscode": _guess_vscode_dir(active_title, project_dir),
    }
    for k, path in known.items():
        if k in hint and os.path.isdir(path):
            return path
    if hint and os.path.isdir(location_hint.strip()):
        return location_hint.strip()

    low_title = (active_title or "").lower()
    if "visual studio code" in low_title or "code" in low_title:
        return _guess_vscode_dir(active_title, project_dir)
    if "desktop" in low_title:
        return known["desktop"]
    if "downloads" in low_title:
        return known["downloads"]
    if "documents" in low_title:
        return known["documents"]
    return known["desktop"] if os.path.isdir(known["desktop"]) else project_dir


def _check_biometric_session(session_manager, session_token, action: str):
    if session_manager is None:
        return None
    if not session_manager.authorize(session_token, action=action, touch=True):
        return (
            f"Action '{action}' blocked: biometric session locked or expired. "
            "Unlock JARVIS via biometric verification first."
        )
    return None


def create_folder_smart(
    name,
    location_hint="",
    active_title="",
    project_dir=".",
    permission_policy=None,
    confirm_fn=None,
    session_manager=None,
    session_token=None,
):
    sess_err = _check_biometric_session(session_manager, session_token, "file_write:create_folder")
    if sess_err:
        return False, sess_err
    clean = re.sub(r'[<>:"/\\|?*]', "", (name or "").strip()).strip(". ")
    if not clean:
        return False, "Please tell me what to name the folder."
    parent = resolve_target_dir(location_hint, active_title, project_dir)
    target = os.path.join(parent, clean)
    if permission_policy:
        chk = permission_policy.check_path(target, access="write")
        if not chk["allowed"]:
            return False, chk["reason"]
        target = chk["resolved"]
        parent = os.path.dirname(target)
        if chk["requires_confirm"]:
            if not confirm_fn:
                return False, f"Write outside active workspace requires explicit confirmation: {target}"
            gate_res = confirm_fn(f"create folder {clean} at {parent}", "workspace_write")
            if gate_res.get("status") != "approved":
                return False, f"Folder creation {gate_res.get('status', 'denied')}: {target}"
    os.makedirs(target, exist_ok=True)
    low_title = (active_title or "").lower()
    if "visual studio code" in low_title:
        try:
            subprocess.Popen(f'code "{target}"', shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    else:
        try:
            os.startfile(parent)
        except OSError:
            pass
    return True, target


def create_file_smart(
    name,
    content="",
    location_hint="",
    active_title="",
    project_dir=".",
    permission_policy=None,
    undo_mgr=None,
    confirm_fn=None,
    session_manager=None,
    session_token=None,
):
    sess_err = _check_biometric_session(session_manager, session_token, "file_write:create_file")
    if sess_err:
        return False, sess_err
    clean = re.sub(r'[<>:"/\\|?*]', "", (name or "").strip()).strip(". ")
    if not clean:
        return False, "Please tell me what to name the file."
    parent = resolve_target_dir(location_hint, active_title, project_dir)
    target = os.path.join(parent, clean)
    if permission_policy:
        chk = permission_policy.check_path(target, access="write")
        if not chk["allowed"]:
            return False, chk["reason"]
        target = chk["resolved"]
        parent = os.path.dirname(target)
        if chk["requires_confirm"]:
            if not confirm_fn:
                return False, f"Write outside active workspace requires explicit confirmation: {target}"
            gate_res = confirm_fn(f"create file {clean} at {parent}", "workspace_write")
            if gate_res.get("status") != "approved":
                return False, f"File creation {gate_res.get('status', 'denied')}: {target}"

    if os.path.exists(target):
        if not confirm_fn:
            return False, f"Refusing to overwrite existing file without confirmation: {target}"
        gate_res = confirm_fn(f"overwrite existing file {clean} at {parent}", "file_overwrite")
        if gate_res.get("status") != "approved":
            return False, f"File overwrite {gate_res.get('status', 'denied')}: {target}"

    os.makedirs(parent, exist_ok=True)
    if undo_mgr is not None:
        undo_mgr.record_file_write(target, label=f"{'Overwrite' if os.path.isfile(target) else 'Create'} {clean}")

    with open(target, "w", encoding="utf-8") as f:
        f.write(content or "")
    try:
        if "visual studio code" in (active_title or "").lower():
            subprocess.Popen(f'code "{target}"', shell=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            if hasattr(os, "startfile"):
                os.startfile(target)
    except OSError:
        pass
    return True, target


def find_on_laptop(query, project_dir=".", max_results=6, exclude_fn=None, permission_policy=None):
    """Search scoped allowlist roots (or default user folders) for files/folders, excluding sensitive files."""
    q = (query or "").strip().lower()
    if not q:
        return []
    q_tokens = [t for t in re.findall(r"[a-z0-9]+", q) if len(t) > 1]
    roots = []
    if permission_policy:
        for r in permission_policy.read_roots():
            rs = str(r)
            if os.path.isdir(rs):
                roots.append((rs, 4))
    else:
        home = os.path.expanduser("~")
        for sub in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive"):
            p = os.path.join(home, sub)
            if os.path.isdir(p):
                roots.append((p, 4))
        if project_dir and os.path.isdir(project_dir):
            roots.append((project_dir, 3))
        try:
            from core.device_control import get_mounted_drives
            mounted = get_mounted_drives()
        except Exception:
            mounted = [d for d in ("C:\\", "D:\\", "E:\\") if os.path.isdir(d)]
        for drv in mounted:
            if os.path.isdir(drv):
                roots.append((drv, 2))

    seen = set()
    hits = []
    visited = 0
    for root_dir, max_depth in roots:
        base_depth = root_dir.rstrip("\\/").count(os.sep)
        for dirpath, dirnames, filenames in os.walk(root_dir):
            visited += 1
            if visited > 6500:
                break
            depth = dirpath.rstrip("\\/").count(os.sep) - base_depth
            dirnames[:] = [
                d for d in dirnames
                if d.lower() not in _SKIP_DIRS
                and not d.startswith(".")
                and depth < max_depth
                and not is_sensitive_path(os.path.join(dirpath, d))
                and not (exclude_fn and exclude_fn(os.path.join(dirpath, d)))
            ]
            for name in list(dirnames) + list(filenames):
                full = os.path.abspath(os.path.join(dirpath, name))
                if full in seen or is_sensitive_path(full) or (exclude_fn and exclude_fn(full)):
                    continue
                if permission_policy:
                    chk = permission_policy.check_path(full, access="read")
                    if not chk["allowed"]:
                        continue
                seen.add(full)
                low = name.lower()
                stem = os.path.splitext(low)[0]
                score = 0.0
                if q == low or q == stem:
                    score = 10.0
                elif q in low:
                    score = 6.0 + len(q) / max(len(low), 1)
                elif q_tokens and all(t in low for t in q_tokens):
                    score = 4.5
                else:
                    ratio = difflib.SequenceMatcher(None, q, stem).ratio()
                    if ratio >= 0.72:
                        score = ratio * 4.0
                if score > 0:
                    try:
                        mtime = os.path.getmtime(full)
                    except OSError:
                        mtime = 0.0
                    hits.append((score, mtime, full, os.path.isdir(full)))
    hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [{"path": p, "name": os.path.basename(p), "is_dir": d, "score": s} for s, _, p, d in hits[:max_results]]


def install_python_package(package_name, session_manager=None, session_token=None):
    sess_err = _check_biometric_session(session_manager, session_token, "install:python_package")
    if sess_err:
        return False, sess_err
    pkg = re.sub(r"[^a-zA-Z0-9_.\-\[\]=<>!]", "", (package_name or "").strip())
    if not pkg:
        return False, "Invalid package name."
    try:
        res = subprocess.run(
            [sys.executable, "-m", "pip", "install", pkg],
            capture_output=True, text=True, timeout=120,
        )
        if res.returncode == 0:
            return True, f"Installed Python package {pkg}."
        err = (res.stderr or res.stdout or "").strip().splitlines()[-1:] or ["install failed"]
        return False, f"Could not install {pkg}: {err[0]}"
    except Exception as e:
        return False, f"Install error for {pkg}: {e}"


def install_windows_app(app_name, session_manager=None, session_token=None):
    sess_err = _check_biometric_session(session_manager, session_token, "install:windows_app")
    if sess_err:
        return False, sess_err
    app = re.sub(r'[;&|`$<>"]', "", (app_name or "").strip())
    if not app:
        return False, "Invalid app name."
    try:
        res = subprocess.run(
            ["winget", "install", "--name", app, "--accept-package-agreements", "--accept-source-agreements", "--silent"],
            capture_output=True, text=True, timeout=180,
        )
        if res.returncode == 0:
            return True, f"Installed {app}."
        tail = (res.stdout or res.stderr or "").strip().splitlines()[-2:]
        return False, f"Winget could not install {app}: " + (" ".join(tail) or "not found")
    except FileNotFoundError:
        return False, "Windows winget installer is not available on this PC."
    except Exception as e:
        return False, f"App install error for {app}: {e}"


def run_automation_steps(steps, step_fn, cancel_event=None, verify_fn=None):
    """Execute a multi-step PC automation sequence checking cancel_event between every step.

    Returns dict: {ok, cancelled, completed_steps, total_steps, results, stopped_reason}.
    """
    seq = list(steps or [])
    results = []
    for idx, step in enumerate(seq):
        if cancel_event is not None and cancel_event.is_set():
            return {
                "ok": False,
                "cancelled": True,
                "completed_steps": idx,
                "total_steps": len(seq),
                "results": results,
                "stopped_reason": "cancelled_by_user",
            }
        before = verify_fn() if callable(verify_fn) else None
        try:
            res = step_fn(step)
            after = verify_fn() if callable(verify_fn) else None
            changed = (before != after) if (before is not None and after is not None) else True
            results.append({"step": step, "ok": True, "result": res, "verified_change": changed})
        except Exception as exc:
            results.append({"step": step, "ok": False, "error": str(exc)})
            return {
                "ok": False,
                "cancelled": False,
                "completed_steps": idx,
                "total_steps": len(seq),
                "results": results,
                "stopped_reason": f"step_error:{exc}",
            }
    return {
        "ok": True,
        "cancelled": False,
        "completed_steps": len(seq),
        "total_steps": len(seq),
        "results": results,
        "stopped_reason": "",
    }
