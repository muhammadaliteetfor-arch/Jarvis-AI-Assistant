"""Windows UI Automation (UIA) inspector for foreground window text, editor context, and exact bounds."""
import ctypes
import threading
import warnings

from core.privacy import redact_secrets


_UIA_LOCK = threading.Lock()
_UIA_MOD = None


def _get_uia():
    global _UIA_MOD
    with _UIA_LOCK:
        import comtypes
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
        if _UIA_MOD is None:
            import comtypes.client
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                _UIA_MOD = comtypes.client.GetModule("UIAutomationCore.dll")
        client = comtypes.CoCreateInstance(
            _UIA_MOD.CUIAutomation._reg_clsid_,
            interface=_UIA_MOD.IUIAutomation,
            clsctx=comtypes.CLSCTX_INPROC_SERVER,
        )
        return _UIA_MOD, client


def get_foreground_hwnd():
    try:
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def get_window_title(hwnd=None):
    try:
        h = int(hwnd or get_foreground_hwnd())
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        ctypes.windll.user32.GetWindowTextW(h, buf, 512)
        return (buf.value or "").strip()
    except Exception:
        return ""


def get_focused_editor_context(max_chars=1200):
    """Inspect the currently focused control via Windows UIA for selection or editor text.

    Returns dict: {window_title, control_name, control_type, selection, value_snippet} (redacted).
    """
    hwnd = get_foreground_hwnd()
    title = get_window_title(hwnd)
    out = {
        "hwnd": hwnd,
        "window_title": title,
        "control_name": "",
        "control_type": "",
        "selection": "",
        "value_snippet": "",
    }
    try:
        mod, uia = _get_uia()
        el = uia.GetFocusedElement()
        if not el:
            return out
        out["control_name"] = redact_secrets(str(el.CurrentName or ""))[0][:140]
        try:
            out["control_type"] = str(el.CurrentLocalizedControlType or "")
        except Exception:
            pass

        # TextPattern selection
        try:
            tp_ptr = el.GetCurrentPattern(mod.UIA_TextPatternId)
            if tp_ptr:
                tp = tp_ptr.QueryInterface(mod.IUIAutomationTextPattern)
                sel = tp.GetSelection()
                if sel and sel.Length > 0:
                    txt = sel.GetElement(0).GetText(max_chars)
                    if txt:
                        out["selection"] = redact_secrets(str(txt).strip())[0][:max_chars]
                if not out["selection"]:
                    doc = tp.DocumentRange
                    if doc:
                        dtxt = doc.GetText(max_chars)
                        if dtxt:
                            out["value_snippet"] = redact_secrets(str(dtxt).strip())[0][:max_chars]
        except Exception:
            pass

        # ValuePattern fallback (single-line inputs, address bars, editors)
        if not out["value_snippet"]:
            try:
                vp_ptr = el.GetCurrentPattern(mod.UIA_ValuePatternId)
                if vp_ptr:
                    vp = vp_ptr.QueryInterface(mod.IUIAutomationValuePattern)
                    val = vp.CurrentValue
                    if val:
                        out["value_snippet"] = redact_secrets(str(val).strip())[0][:max_chars]
            except Exception:
                pass
    except Exception:
        pass
    return out


def extract_uia_tree(hwnd=None, max_elements=55, max_depth=4):
    """Walk visible UI controls of a window and return redacted names, types, and bounding boxes."""
    target_hwnd = int(hwnd or get_foreground_hwnd())
    if not target_hwnd:
        return []
    items = []
    try:
        mod, uia = _get_uia()
        root_el = uia.ElementFromHandle(target_hwnd)
        if not root_el:
            return []
        walker = uia.ControlViewWalker

        def _walk(el, depth):
            if len(items) >= max_elements or depth > max_depth or el is None:
                return
            try:
                name = str(el.CurrentName or "").strip()
                aid = str(el.CurrentAutomationId or "").strip()
                ctype = str(el.CurrentLocalizedControlType or "").strip()
                offscreen = bool(el.CurrentIsOffscreen)
                rect = el.CurrentBoundingRectangle
                w = int(rect.right - rect.left)
                h = int(rect.bottom - rect.top)
                if not offscreen and w > 4 and h > 4 and (name or aid):
                    clean_name = redact_secrets(name)[0][:90]
                    items.append({
                        "name": clean_name,
                        "automation_id": aid[:60],
                        "type": ctype[:40],
                        "bounds": [int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)],
                        "center": [int((rect.left + rect.right) / 2), int((rect.top + rect.bottom) / 2)],
                    })
            except Exception:
                pass

            try:
                child = walker.GetFirstChildElement(el)
                siblings = 0
                while child is not None and len(items) < max_elements and siblings < 30:
                    _walk(child, depth + 1)
                    child = walker.GetNextSiblingElement(child)
                    siblings += 1
            except Exception:
                pass

        _walk(root_el, 0)
    except Exception:
        return items
    return items


def get_window_rect(hwnd):
    """Return physical (left, top, right, bottom) screen coordinates for hwnd, or None."""
    h = int(hwnd or 0)
    if not h:
        return None
    try:
        rect = ctypes.wintypes.RECT() if hasattr(ctypes, "wintypes") else _RECT()
    except Exception:
        rect = _RECT()
    try:
        if ctypes.windll.user32.GetWindowRect(h, ctypes.byref(rect)):
            l, t, r, b = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
            if (r - l) > 20 and (b - t) > 20:
                return (l, t, r, b)
    except Exception:
        pass
    return None


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def get_virtual_screen_bounds():
    """Return virtual multi-monitor (left, top, width, height) bounds."""
    try:
        u = ctypes.windll.user32
        vx = int(u.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(u.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = int(u.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
        vh = int(u.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
        if vw > 0 and vh > 0:
            return (vx, vy, vw, vh)
    except Exception:
        pass
    return (0, 0, 1920, 1080)


def capture_screen_region(mode="auto", target_hwnd=None, hud_hwnd=None, max_w=1280, hide_fn=None, show_fn=None):
    """Capture a single external window or multi-monitor virtual screen without 0.8s iconify delays.

    Returns (data_url, meta_dict) where meta_dict contains origin/size/mode/hwnd for accurate coordinate mapping.
    """
    import base64
    import io
    import time
    from PIL import ImageGrab

    resolved_hwnd = int(target_hwnd or get_foreground_hwnd() or 0)
    win_rect = None
    if mode in ("window", "auto") and resolved_hwnd and resolved_hwnd != int(hud_hwnd or 0):
        win_rect = get_window_rect(resolved_hwnd)

    did_hide = False
    if win_rect and mode != "all_monitors":
        left, top, right, bottom = win_rect
        img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True).convert("RGB")
        actual_mode = "window"
        bounds = (left, top, right - left, bottom - top)
    else:
        # Multi-monitor desktop capture: hide HUD briefly if needed without slow taskbar minimize animation
        vx, vy, vw, vh = get_virtual_screen_bounds()
        if hide_fn and show_fn:
            try:
                hide_fn()
                did_hide = True
                time.sleep(0.08)
            except Exception:
                did_hide = False
        try:
            img = ImageGrab.grab(all_screens=True).convert("RGB")
        finally:
            if did_hide and show_fn:
                try:
                    show_fn()
                except Exception:
                    pass
        actual_mode = "all_monitors"
        bounds = (vx, vy, img.size[0], img.size[1])

    orig_w, orig_h = img.size
    if orig_w > max_w and orig_w > 0:
        img = img.resize((max_w, max(1, int(orig_h * max_w / orig_w))))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=75)
    url = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    return url, {
        "mode": actual_mode,
        "hwnd": resolved_hwnd,
        "origin_x": bounds[0],
        "origin_y": bounds[1],
        "width": orig_w,
        "height": orig_h,
    }


def format_uia_summary(elements, max_items=28):
    """Render concise redacted UIA element list with screen centers for multimodal/vision grounding."""
    if not elements:
        return ""
    lines = []
    for el in elements[:max_items]:
        cx, cy = (el.get("center") or [0, 0])[:2]
        ctype = el.get("type") or "control"
        name = el.get("name") or el.get("automation_id") or ""
        if name:
            lines.append(f"[{ctype}] {name} @({cx},{cy})")
    return "\n".join(lines)


def find_uia_element(target_text, hwnd=None):
    """Find best-matching visible UI element by Name or AutomationId and return its dict + center."""
    q = (target_text or "").strip().lower()
    if not q:
        return None
    tree = extract_uia_tree(hwnd=hwnd, max_elements=80, max_depth=5)
    for el in tree:
        if q == el["name"].lower() or (el["automation_id"] and q == el["automation_id"].lower()):
            return el
    for el in tree:
        if q in el["name"].lower() or (el["automation_id"] and q in el["automation_id"].lower()):
            return el
    q_toks = [t for t in q.split() if len(t) > 1]
    if q_toks:
        for el in tree:
            low = el["name"].lower()
            if all(t in low for t in q_toks):
                return el
    return None


def get_foreground_window_info():
    """Return dict {hwnd, title, pid, process_name} for the current foreground window."""
    hwnd = get_foreground_hwnd()
    title = get_window_title(hwnd)
    pid = 0
    proc_name = ""
    if hwnd:
        try:
            pid_c = ctypes.c_ulong(0)
            ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_c))
            pid = int(pid_c.value or 0)
            if pid:
                import psutil
                proc_name = psutil.Process(pid).name()
        except Exception as exc:
            print(f"foreground window process lookup warning: {exc}")
    return {"hwnd": hwnd, "title": title, "pid": pid, "process_name": proc_name}


def list_windows(limit=40):
    """List visible top-level windows with non-empty titles [{hwnd, title, pid, process_name}]."""
    results = []
    try:
        import win32gui
        import win32process
        import psutil

        def _cb(hwnd, _):
            if len(results) >= limit:
                return
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return
            pid = 0
            pname = ""
            try:
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid:
                    pname = psutil.Process(pid).name()
            except Exception:
                pname = ""
            results.append({"hwnd": int(hwnd), "title": title, "pid": int(pid), "process_name": pname})

        win32gui.EnumWindows(_cb, None)
    except Exception:
        try:
            import pygetwindow as gw
            for w in gw.getAllWindows():
                title = (getattr(w, "title", "") or "").strip()
                if title:
                    results.append({"hwnd": int(getattr(w, "_hWnd", 0) or 0), "title": title, "pid": 0, "process_name": ""})
                    if len(results) >= limit:
                        break
        except Exception as exc:
            print(f"list_windows warning: {exc}")
    return results


def control_window(action, target=""):
    """Perform window actions: focus/switch, minimize, maximize, restore, snap_left, snap_right, close."""
    act = (action or "").strip().lower()
    if act in ("info", "active", "inspect"):
        return {"ok": True, "action": act, "window": get_foreground_window_info()}
    if act == "list":
        return {"ok": True, "action": act, "windows": list_windows()}

    hwnd = get_foreground_hwnd()
    title_used = get_window_title(hwnd)
    if target:
        wins = list_windows(limit=60)
        q = target.strip().lower()
        chosen = None
        for w in wins:
            if q in w["title"].lower() or (w["process_name"] and q in w["process_name"].lower()):
                chosen = w
                break
        if not chosen:
            return {"ok": False, "action": act, "error": f"No visible window matching '{target}'."}
        hwnd = chosen["hwnd"]
        title_used = chosen["title"]

    if not hwnd:
        return {"ok": False, "action": act, "error": "No active window found."}

    try:
        user32 = ctypes.windll.user32
        if act in ("focus", "switch", "activate"):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        elif act == "minimize":
            user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        elif act == "maximize":
            user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        elif act == "restore":
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        elif act == "close":
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        elif act in ("snap_left", "snap_right"):
            user32.ShowWindow(hwnd, 9)
            user32.SetForegroundWindow(hwnd)
            import pyautogui
            pyautogui.hotkey("win", "left" if act == "snap_left" else "right")
        else:
            return {"ok": False, "action": act, "error": f"Unsupported window action '{act}'."}
        return {"ok": True, "action": act, "hwnd": hwnd, "title": title_used}
    except Exception as exc:
        return {"ok": False, "action": act, "error": str(exc)}


def verify_ui_change(before_info, after_info):
    """Return True if foreground hwnd or title changed between two window snapshots."""
    if not isinstance(before_info, dict) or not isinstance(after_info, dict):
        return False
    return (
        before_info.get("hwnd") != after_info.get("hwnd")
        or (before_info.get("title") or "") != (after_info.get("title") or "")
    )
