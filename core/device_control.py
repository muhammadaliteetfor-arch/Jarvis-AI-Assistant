"""Windows device control: exact volume/brightness, PC health, screen recorder, clipboard history, and folder organizer."""
import ctypes
import os
import re
import shutil
import subprocess
import threading
import time
from ctypes import POINTER, c_float, c_long, c_uint, c_uint32, c_void_p, cast

try:
    from ctypes import HRESULT
except ImportError:  # Non-Windows CI / headless Linux
    HRESULT = c_long


def _volume_endpoint():
    """Return Windows Core Audio IAudioEndpointVolume pointer via comtypes."""
    import comtypes
    from comtypes import CLSCTX_ALL, COMMETHOD, GUID, IUnknown

    class IAudioEndpointVolume(IUnknown):
        _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_ = [
            COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], c_void_p, "pNotify")),
            COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(c_uint), "pnChannelCount")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
            COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
        ]

    class IMMDevice(IUnknown):
        _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_ = [
            COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], c_uint32, "dwClsCtx"), (["in"], c_void_p, "pActivationParams"), (["out"], POINTER(c_void_p), "ppInterface")),
        ]

    class IMMDeviceEnumerator(IUnknown):
        _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_ = [
            COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_uint, "dataFlow"), (["in"], c_uint32, "dwStateMask"), (["out"], POINTER(c_void_p), "ppDevices")),
            COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_uint, "dataFlow"), (["in"], c_uint, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
        ]

    try:
        comtypes.CoInitialize()
    except Exception:
        pass
    en = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), IMMDeviceEnumerator, CLSCTX_ALL)
    dev = en.GetDefaultAudioEndpoint(0, 1)
    ptr = dev.Activate(ctypes.byref(IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
    return cast(ptr, POINTER(IAudioEndpointVolume))


def get_volume_percent():
    try:
        ep = _volume_endpoint()
        return int(round(ep.GetMasterVolumeLevelScalar() * 100))
    except Exception:
        return None


def set_volume_percent(pct):
    """Set Windows master volume to an exact percentage (0-100)."""
    pct = max(0, min(100, int(pct)))
    try:
        ep = _volume_endpoint()
        ep.SetMasterVolumeLevelScalar(pct / 100.0, None)
        return True, pct
    except Exception:
        return False, pct


def set_brightness_percent(pct):
    """Set screen brightness to an exact percentage (0-100)."""
    pct = max(5, min(100, int(pct)))
    try:
        import screen_brightness_control as sbc
        sbc.set_brightness(pct)
        return True, pct
    except Exception:
        return False, pct


def get_wifi_status():
    """Return dict with connected bool, ssid, and signal on Windows."""
    try:
        res = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True, text=True, timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = res.stdout or ""
        state_m = re.search(r"^\s*State\s*:\s*(.+)$", out, re.MULTILINE | re.I)
        ssid_m = re.search(r"^\s*SSID\s*:\s*(.+)$", out, re.MULTILINE | re.I)
        sig_m = re.search(r"^\s*Signal\s*:\s*(.+)$", out, re.MULTILINE | re.I)
        state = state_m.group(1).strip().lower() if state_m else ""
        if "connected" in state and "disconnected" not in state:
            return {
                "connected": True,
                "ssid": ssid_m.group(1).strip() if ssid_m else "Wi-Fi",
                "signal": sig_m.group(1).strip() if sig_m else "",
            }
        return {"connected": False, "ssid": "", "signal": ""}
    except Exception:
        return {"connected": False, "ssid": "", "signal": ""}


def get_pc_health():
    """Collect CPU, RAM, Disk, Battery, Volume, and Wi-Fi status."""
    info = {}
    try:
        import psutil
        info["cpu"] = int(round(psutil.cpu_percent(interval=0.2)))
        vm = psutil.virtual_memory()
        info["ram"] = int(round(vm.percent))
        info["ram_used_gb"] = round(vm.used / (1024 ** 3), 1)
        info["ram_total_gb"] = round(vm.total / (1024 ** 3), 1)
        bat = psutil.sensors_battery()
        if bat:
            info["battery"] = int(round(bat.percent))
            info["charging"] = bool(bat.power_plugged)
    except Exception as exc:
        print(f"get_pc_health psutil warning: {exc}")
    try:
        du = shutil.disk_usage(os.path.abspath(os.sep))
        info["disk"] = int(round(du.used / du.total * 100))
        info["disk_free_gb"] = round(du.free / (1024 ** 3), 1)
    except Exception as exc:
        print(f"get_pc_health disk warning: {exc}")
    vol = get_volume_percent()
    if vol is not None:
        info["volume"] = vol
    info["wifi"] = get_wifi_status()
    return info


def format_pc_health(info=None):
    info = info or get_pc_health()
    parts = []
    if "cpu" in info:
        parts.append(f"CPU is at {info['cpu']}%")
    if "ram" in info:
        parts.append(f"RAM is at {info['ram']}% ({info.get('ram_used_gb', '?')}/{info.get('ram_total_gb', '?')} GB)")
    if "disk" in info:
        parts.append(f"Disk is {info['disk']}% used with {info.get('disk_free_gb', '?')} GB free")
    if "battery" in info:
        parts.append(f"Battery is {info['battery']}%" + (" and charging" if info.get("charging") else ""))
    wifi = info.get("wifi") or {}
    if wifi.get("connected"):
        sig = f" ({wifi['signal']})" if wifi.get("signal") else ""
        parts.append(f"Wi-Fi connected to {wifi['ssid']}{sig}")
    else:
        parts.append("Wi-Fi is disconnected")
    return ". ".join(parts) + "." if parts else "System health info is unavailable."


class ScreenRecorder:
    """Background screen recorder saving MP4/AVI into ~/Videos/Jarvis."""

    def __init__(self):
        self.recording = False
        self._stop = threading.Event()
        self._thread = None
        self.last_path = ""

    def start(self, fps=10.0):
        if self.recording:
            return False, "Screen recording is already running."
        try:
            import cv2
            import numpy as np
            from PIL import ImageGrab
        except Exception as e:
            return False, f"Screen recording needs pillow, numpy, and opencv: {e}"

        out_dir = os.path.join(os.path.expanduser("~"), "Videos", "Jarvis")
        os.makedirs(out_dir, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        sample = ImageGrab.grab()
        w, h = sample.size
        path = os.path.join(out_dir, f"jarvis_rec_{stamp}.mp4")
        writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
        if not writer.isOpened():
            path = os.path.join(out_dir, f"jarvis_rec_{stamp}.avi")
            writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"XVID"), fps, (w, h))
        if not writer.isOpened():
            return False, "Could not initialize video writer."

        self.last_path = path
        self._stop.clear()
        self.recording = True

        def _loop():
            interval = 1.0 / fps
            try:
                while not self._stop.is_set():
                    t0 = time.time()
                    img = ImageGrab.grab()
                    frame = cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)
                    if frame.shape[1] != w or frame.shape[0] != h:
                        frame = cv2.resize(frame, (w, h))
                    writer.write(frame)
                    dt = time.time() - t0
                    if dt < interval:
                        self._stop.wait(interval - dt)
            finally:
                writer.release()
                self.recording = False

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()
        return True, path

    def stop(self):
        if not self.recording:
            return False, "No screen recording is active."
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        self.recording = False
        return True, self.last_path


class ClipboardHistory:
    """Lightweight clipboard watcher keeping the last N unique copied texts."""

    def __init__(self, max_items=25):
        self.max_items = max_items
        self.items = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._last = ""

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.wait(1.2):
            try:
                import pyperclip
                cur = (pyperclip.paste() or "").strip()
            except Exception:
                continue
            if not cur or cur == self._last or len(cur) > 8000:
                continue
            self._last = cur
            with self._lock:
                self.items = [x for x in self.items if x["text"] != cur]
                self.items.insert(0, {"text": cur, "time": time.strftime("%I:%M %p")})
                self.items = self.items[: self.max_items]

    def list_items(self, limit=10):
        with self._lock:
            return list(self.items[:limit])

    def copy_index(self, idx):
        with self._lock:
            if idx < 0 or idx >= len(self.items):
                return None
            txt = self.items[idx]["text"]
        try:
            import pyperclip
            self._last = txt
            pyperclip.copy(txt)
            return txt
        except Exception:
            return None


_ORG_RULES = {
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".ico"},
    "Documents": {".pdf", ".doc", ".docx", ".txt", ".md", ".rtf", ".xls", ".xlsx", ".csv", ".ppt", ".pptx"},
    "Videos": {".mp4", ".mkv", ".avi", ".mov", ".webm"},
    "Audio": {".mp3", ".wav", ".flac", ".m4a", ".ogg"},
    "Archives": {".zip", ".rar", ".7z", ".tar", ".gz"},
    "Installers": {".exe", ".msi", ".msix"},
    "Code": {".py", ".js", ".ts", ".html", ".css", ".json", ".cpp", ".c", ".java"},
}


def organize_folder(folder_path, undo_mgr=None):
    """Sort loose files in folder_path into typed subfolders and record moves for rollback."""
    if not os.path.isdir(folder_path):
        return 0, "Folder not found."
    moved = 0
    moves = []
    created_dirs = []
    errors = 0
    for name in os.listdir(folder_path):
        src = os.path.join(folder_path, name)
        if not os.path.isfile(src) or name.startswith("."):
            continue
        ext = os.path.splitext(name)[1].lower()
        bucket = "Other"
        for cat, exts in _ORG_RULES.items():
            if ext in exts:
                bucket = cat
                break
        dest_dir = os.path.join(folder_path, bucket)
        if not os.path.isdir(dest_dir):
            os.makedirs(dest_dir, exist_ok=True)
            created_dirs.append(dest_dir)
        dest = os.path.join(dest_dir, name)
        if os.path.exists(dest):
            stem, suf = os.path.splitext(name)
            dest = os.path.join(dest_dir, f"{stem}_{int(time.time())}{suf}")
        try:
            shutil.move(src, dest)
            moved += 1
            moves.append({"src": src, "dest": dest})
        except OSError:
            errors += 1
    if undo_mgr is not None and moves:
        undo_mgr.record_batch_moves(moves, created_dirs=created_dirs, label=f"Organize {os.path.basename(folder_path)}")
    suffix = f" ({errors} skipped)" if errors else ""
    return moved, f"Organized {moved} files into subfolders{suffix}."


def find_chrome_exe():
    """Return full path to Google Chrome executable on Windows if installed."""
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        shutil.which("chrome") or "",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def use_chrome_as_default():
    """Force webbrowser.open (and libraries like pywhatkit) to open URLs in Google Chrome instead of Edge."""
    import webbrowser
    chrome_exe = find_chrome_exe()
    if not chrome_exe:
        return None
    try:
        webbrowser.register("chrome", None, webbrowser.BackgroundBrowser(chrome_exe), preferred=True)
    except Exception:
        pass
    _orig_open = webbrowser.open

    def _open_in_chrome(url, new=0, autoraise=True):
        try:
            subprocess.Popen(
                [chrome_exe, str(url)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            return _orig_open(url, new=new, autoraise=autoraise)

    webbrowser.open = _open_in_chrome
    webbrowser.open_new = lambda url: _open_in_chrome(url, new=1)
    webbrowser.open_new_tab = lambda url: _open_in_chrome(url, new=2)
    return chrome_exe


def get_mounted_drives():
    """Return mounted local drive root paths via psutil.disk_partitions(all=False)."""
    drives = []
    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            mp = part.mountpoint
            if mp and os.path.isdir(mp) and mp not in drives:
                drives.append(mp)
    except Exception as exc:
        print(f"get_mounted_drives warning: {exc}")
    if not drives:
        for drv in ("C:\\", "D:\\", "E:\\"):
            if os.path.isdir(drv):
                drives.append(drv)
    return drives


def media_control(action):
    """Send Windows media/volume hotkey: play_pause, next_track, prev_track, mute, volume_up, volume_down."""
    key_map = {
        "play_pause": ("playpause", 1),
        "next_track": ("nexttrack", 1),
        "prev_track": ("prevtrack", 1),
        "mute": ("volumemute", 1),
        "volume_up": ("volumeup", 5),
        "volume_down": ("volumedown", 5),
    }
    spec = key_map.get((action or "").strip().lower())
    if not spec:
        return False, f"Unknown media action '{action}'."
    try:
        import pyautogui
        key, count = spec
        for _ in range(count):
            pyautogui.press(key)
        return True, f"Executed {action}."
    except Exception as exc:
        return False, str(exc)


def virtual_desktop(action):
    """Switch or manage Windows virtual desktops: next, prev, new, close."""
    act = (action or "").strip().lower()
    combos = {
        "next": ("ctrl", "win", "right"),
        "prev": ("ctrl", "win", "left"),
        "new": ("ctrl", "win", "d"),
        "close": ("ctrl", "win", "f4"),
    }
    combo = combos.get(act)
    if not combo:
        return False, f"Unknown virtual desktop action '{action}'."
    try:
        import pyautogui
        pyautogui.hotkey(*combo)
        return True, f"Virtual desktop {act}."
    except Exception as exc:
        return False, str(exc)


def lock_screen():
    """Lock the Windows workstation."""
    try:
        ctypes.windll.user32.LockWorkStation()
        return True, "Workstation locked."
    except Exception as exc:
        return False, str(exc)


def transform_clipboard(action="read", text=None):
    """Read or transform clipboard text: read, upper, lower, title, strip."""
    try:
        import pyperclip
        cur = str(text if text is not None else (pyperclip.paste() or ""))
    except Exception as exc:
        return False, f"Clipboard unavailable: {exc}"
    act = (action or "read").strip().lower()
    if act == "read":
        return True, cur
    if act == "upper":
        out = cur.upper()
    elif act == "lower":
        out = cur.lower()
    elif act == "title":
        out = cur.title()
    elif act == "strip":
        out = "\n".join(line.strip() for line in cur.splitlines()).strip()
    else:
        return False, f"Unknown clipboard transform '{act}'."
    try:
        import pyperclip
        pyperclip.copy(out)
    except Exception as exc:
        return False, f"Clipboard write failed: {exc}"
    return True, out


def rename_path(src, new_name, undo_mgr=None):
    """Rename a file or folder and record an UndoManager move snapshot."""
    if not os.path.exists(src):
        return False, f"Source not found: {src}"
    clean = re.sub(r'[<>:"/\\|?*]', "", (new_name or "").strip()).strip(". ")
    if not clean:
        return False, "Invalid new name."
    parent = os.path.dirname(os.path.abspath(src))
    dest = os.path.join(parent, clean)
    if os.path.exists(dest):
        return False, f"Target already exists: {dest}"
    try:
        shutil.move(src, dest)
        if undo_mgr is not None:
            undo_mgr.record_batch_moves(
                [{"src": os.path.abspath(src), "dest": os.path.abspath(dest)}],
                label=f"Rename {os.path.basename(src)} -> {clean}",
            )
        return True, dest
    except OSError as exc:
        return False, str(exc)


def copy_path(src, dest_dir, undo_mgr=None):
    """Copy a file to dest_dir and record an UndoManager snapshot for easy rollback."""
    if not os.path.isfile(src):
        return False, f"Source file not found: {src}"
    if not os.path.isdir(dest_dir):
        os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(os.path.abspath(dest_dir), os.path.basename(src))
    if os.path.exists(dest):
        return False, f"Destination already exists: {dest}"
    try:
        if undo_mgr is not None:
            undo_mgr.record_file_write(dest, label=f"Copy {os.path.basename(src)}")
        shutil.copy2(src, dest)
        return True, dest
    except OSError as exc:
        return False, str(exc)


def move_path(src, dest_dir, undo_mgr=None):
    """Move a file or folder to dest_dir and record an UndoManager batch_moves snapshot."""
    if not os.path.exists(src):
        return False, f"Source not found: {src}"
    created_dirs = []
    dest_dir_abs = os.path.abspath(dest_dir)
    if not os.path.isdir(dest_dir_abs):
        os.makedirs(dest_dir_abs, exist_ok=True)
        created_dirs.append(dest_dir_abs)
    dest = os.path.join(dest_dir_abs, os.path.basename(src))
    if os.path.exists(dest):
        return False, f"Destination already exists: {dest}"
    try:
        shutil.move(src, dest)
        if undo_mgr is not None:
            undo_mgr.record_batch_moves(
                [{"src": os.path.abspath(src), "dest": os.path.abspath(dest)}],
                created_dirs=created_dirs,
                label=f"Move {os.path.basename(src)} -> {os.path.basename(dest_dir_abs)}",
            )
        return True, dest
    except OSError as exc:
        return False, str(exc)
