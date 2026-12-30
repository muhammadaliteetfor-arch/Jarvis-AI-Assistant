"""Face-Only Protected Projects Vault: encrypts project folders with Fernet + Windows DPAPI (no PIN/password)."""
import ctypes
from ctypes import POINTER, Structure, byref, c_byte, c_uint32
import io
import json
import os
import re
import shutil
import time
import zipfile


class _DATA_BLOB(Structure):
    _fields_ = [("cbData", c_uint32), ("pbData", POINTER(c_byte))]


def _dpapi_protect(raw_bytes):
    """Seal key bytes to the current Windows user account via DPAPI CryptProtectData."""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = (c_byte * len(raw_bytes)).from_buffer_copy(raw_bytes)
    in_blob = _DATA_BLOB(len(raw_bytes), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(byref(in_blob), "JarvisProjectVault", None, None, None, 0, byref(out_blob)):
        raise OSError("CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(enc_bytes):
    """Unseal DPAPI-protected bytes on the current Windows user account."""
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    buf = (c_byte * len(enc_bytes)).from_buffer_copy(enc_bytes)
    in_blob = _DATA_BLOB(len(enc_bytes), buf)
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(byref(in_blob), None, None, None, None, 0, byref(out_blob)):
        raise OSError("CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")[:48] or "project"


def _norm(path):
    return os.path.normcase(os.path.abspath(path))


class ProjectVault:
    """Manages face-protected project folders and AES/Fernet encrypted vaults on disk."""

    def __init__(self, base_dir):
        self.base_dir = os.path.abspath(base_dir)
        self.vault_dir = os.path.join(self.base_dir, "Project_Vault")
        self.reg_path = os.path.join(self.base_dir, "protected_projects.json")
        self.dpapi_key_path = os.path.join(self.vault_dir, "vault_key.dpapi")
        self.raw_key_path = os.path.join(self.vault_dir, "vault_key.bin")
        os.makedirs(self.vault_dir, exist_ok=True)
        self.projects = self._load()

    def _load(self):
        try:
            with open(self.reg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self):
        with open(self.reg_path, "w", encoding="utf-8") as f:
            json.dump(self.projects, f, indent=2)

    def _get_fernet(self):
        from cryptography.fernet import Fernet
        if os.path.isfile(self.dpapi_key_path):
            key = _dpapi_unprotect(open(self.dpapi_key_path, "rb").read())
            return Fernet(key)
        if os.path.isfile(self.raw_key_path):
            return Fernet(open(self.raw_key_path, "rb").read())
        key = Fernet.generate_key()
        try:
            sealed = _dpapi_protect(key)
            with open(self.dpapi_key_path, "wb") as f:
                f.write(sealed)
        except Exception:
            with open(self.raw_key_path, "wb") as f:
                f.write(key)
        return Fernet(key)

    def is_safe_target(self, folder_path):
        """Prevent locking root drives, Windows system folders, home dir, or Jarvis itself."""
        ap = _norm(folder_path)
        if not os.path.isdir(folder_path):
            return False, "Folder does not exist."
        home = _norm(os.path.expanduser("~"))
        forbidden = {
            _norm(self.base_dir),
            home,
            _norm(os.path.join(home, "Desktop")),
            _norm(os.path.join(home, "Documents")),
            _norm(os.path.join(home, "Downloads")),
            _norm(os.path.splitdrive(ap)[0] + os.sep),
        }
        if ap in forbidden or _norm(self.base_dir).startswith(ap + os.sep):
            return False, "Cannot lock system, home, or Jarvis's own running folder."
        return True, ""

    def find_entry(self, query):
        q = (query or "").strip().lower()
        if not q:
            return None, None
        for slug, info in self.projects.items():
            if q == slug or q == info.get("name", "").lower():
                return slug, info
        for slug, info in self.projects.items():
            if q in slug or q in info.get("name", "").lower():
                return slug, info
        return None, None

    def is_protected_path(self, path):
        np = _norm(path)
        for info in self.projects.values():
            pp = _norm(info.get("path", ""))
            if pp and (np == pp or np.startswith(pp + os.sep)):
                return info
        return None

    def register_and_lock(self, folder_path, auto_relock=True):
        ok, err = self.is_safe_target(folder_path)
        if not ok:
            return False, err
        name = os.path.basename(os.path.abspath(folder_path))
        slug = _slug(name)
        if slug in self.projects and _norm(self.projects[slug]["path"]) != _norm(folder_path):
            slug = f"{slug}_{int(time.time()) % 10000}"
        self.projects[slug] = {
            "name": name,
            "path": os.path.abspath(folder_path),
            "vault_file": os.path.join(self.vault_dir, slug + ".jvault"),
            "locked": False,
            "auto_relock": bool(auto_relock),
            "unlocked_this_session": False,
        }
        self._save()
        return self.lock_project(slug)

    def lock_project(self, query):
        slug, info = self.find_entry(query)
        if not info:
            return False, "Protected project not found."
        src = info["path"]
        if info.get("locked") and os.path.isfile(info["vault_file"]):
            return True, f"Project {info['name']} is already locked."
        if not os.path.isdir(src):
            return False, f"Project folder missing: {src}"

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for root_dir, _, files in os.walk(src):
                for fn in files:
                    full = os.path.join(root_dir, fn)
                    rel = os.path.relpath(full, src)
                    zf.write(full, rel)
        token = self._get_fernet().encrypt(buf.getvalue())
        tmp_vault = info["vault_file"] + ".tmp"
        with open(tmp_vault, "wb") as f:
            f.write(token)
        os.replace(tmp_vault, info["vault_file"])

        # Remove plaintext folder only after encrypted vault is safely on disk
        try:
            shutil.rmtree(src)
        except Exception as e:
            return False, f"Encrypted backup created, but could not remove open folder (close VS Code/files using it): {e}"
        info["locked"] = True
        info["unlocked_this_session"] = False
        self._save()
        return True, f"Project {info['name']} encrypted and locked in Project Vault."

    def unlock_project(self, query):
        slug, info = self.find_entry(query)
        if not info:
            return False, "Protected project not found."
        if not info.get("locked"):
            return True, info["path"]
        vf = info["vault_file"]
        if not os.path.isfile(vf):
            return False, "Encrypted vault file missing."

        raw = self._get_fernet().decrypt(open(vf, "rb").read())
        dest = info["path"]
        os.makedirs(dest, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
            dest_abs = os.path.abspath(dest)
            for member in zf.infolist():
                target = os.path.abspath(os.path.join(dest_abs, member.filename))
                if not (target == dest_abs or target.startswith(dest_abs + os.sep)):
                    raise ValueError("Unsafe path inside vault archive")
            zf.extractall(dest_abs)

        info["locked"] = False
        info["unlocked_this_session"] = True
        self._save()
        return True, dest

    def auto_relock_session(self):
        relocked = []
        for slug, info in list(self.projects.items()):
            if not info.get("locked") and info.get("auto_relock") and info.get("unlocked_this_session"):
                ok, _ = self.lock_project(slug)
                if ok:
                    relocked.append(info["name"])
        return relocked

    def list_summary(self):
        if not self.projects:
            return []
        return [
            {"name": v["name"], "locked": bool(v.get("locked")), "path": v["path"]}
            for v in self.projects.values()
        ]
