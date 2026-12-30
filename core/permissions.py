"""Canonical path scoping, per-tool enable/disable flags, and URL/domain allowlist policy."""
import ipaddress
import os
from pathlib import Path
from urllib.parse import urlparse


VALID_PATH_MODES = ("read_only", "workspace_write", "explicit_confirm")

_BLOCKED_HOST_NAMES = {"localhost", "localhost.localdomain", "metadata.google.internal"}
_SYSTEM_DIR_NAMES = {"windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information"}


def _canonical(path_value):
    return Path(os.path.expandvars(os.path.expanduser(str(path_value or ".")))).resolve(strict=False)


def _is_within(child_path, root_path):
    try:
        c = os.path.normcase(str(child_path))
        r = os.path.normcase(str(root_path))
        return os.path.commonpath([c, r]) == r
    except ValueError:
        return False


class PermissionPolicy:
    """Enforces workspace path boundaries, tool enable flags, and URL/domain safety."""

    def __init__(
        self,
        workspace_dir,
        extra_read_roots=None,
        extra_write_roots=None,
        get_settings_fn=None,
        save_settings_fn=None,
        is_vault_path_fn=None,
        is_sensitive_path_fn=None,
    ):
        self.workspace_dir = _canonical(workspace_dir)
        self.get_settings_fn = get_settings_fn or (lambda: {})
        self.save_settings_fn = save_settings_fn
        self.is_vault_path_fn = is_vault_path_fn
        self.is_sensitive_path_fn = is_sensitive_path_fn
        self._default_read_roots = [self.workspace_dir] + [_canonical(p) for p in (extra_read_roots or []) if p]
        self._default_write_roots = [self.workspace_dir] + [_canonical(p) for p in (extra_write_roots or []) if p]

    def mode(self):
        m = str((self.get_settings_fn() or {}).get("permission_mode", "workspace_write")).strip().lower()
        return m if m in VALID_PATH_MODES else "workspace_write"

    def set_mode(self, new_mode):
        m = str(new_mode or "").strip().lower()
        if m not in VALID_PATH_MODES:
            return False
        if self.save_settings_fn:
            st = dict(self.get_settings_fn() or {})
            st["permission_mode"] = m
            self.save_settings_fn(st)
        return True

    def read_roots(self):
        st = self.get_settings_fn() or {}
        custom = [_canonical(p) for p in (st.get("allowed_read_roots") or []) if p]
        roots = []
        for p in self._default_read_roots + custom:
            if p not in roots:
                roots.append(p)
        return roots

    def write_roots(self):
        st = self.get_settings_fn() or {}
        custom = [_canonical(p) for p in (st.get("allowed_write_roots") or []) if p]
        roots = []
        for p in self._default_write_roots + custom:
            if p not in roots:
                roots.append(p)
        return roots

    def tool_flags(self):
        flags = (self.get_settings_fn() or {}).get("tool_flags")
        return dict(flags) if isinstance(flags, dict) else {}

    def is_tool_enabled(self, tool_name):
        flags = self.tool_flags()
        if tool_name in flags:
            return bool(flags[tool_name])
        return True

    def set_tool_enabled(self, tool_name, enabled):
        if not self.save_settings_fn:
            return False
        st = dict(self.get_settings_fn() or {})
        flags = dict(st.get("tool_flags") or {})
        flags[str(tool_name)] = bool(enabled)
        st["tool_flags"] = flags
        self.save_settings_fn(st)
        return True

    def check_path(self, target_path, access="read"):
        """Validate canonical path against vault exclusions, OS safety, and workspace roots."""
        resolved = _canonical(target_path)
        res_str = str(resolved)
        parts_low = {p.lower() for p in resolved.parts}

        if parts_low & _SYSTEM_DIR_NAMES:
            return {"allowed": False, "requires_confirm": False, "resolved": res_str, "reason": "Blocked protected OS directory."}

        if self.is_vault_path_fn and self.is_vault_path_fn(res_str):
            return {"allowed": False, "requires_confirm": False, "resolved": res_str, "reason": "Path belongs to encrypted Project Vault."}

        if self.is_sensitive_path_fn and self.is_sensitive_path_fn(res_str):
            return {"allowed": False, "requires_confirm": False, "resolved": res_str, "reason": "Path is a protected credential/config file."}

        if access == "read":
            if any(_is_within(resolved, r) for r in self.read_roots()):
                return {"allowed": True, "requires_confirm": False, "resolved": res_str, "reason": "ok"}
            if self.mode() == "explicit_confirm":
                return {"allowed": True, "requires_confirm": True, "resolved": res_str, "reason": "Path outside read allowlist; confirmation required."}
            return {"allowed": False, "requires_confirm": False, "resolved": res_str, "reason": f"Read access denied outside workspace/allowlist: {res_str}"}

        # Write access
        pmode = self.mode()
        if pmode == "read_only":
            return {"allowed": False, "requires_confirm": False, "resolved": res_str, "reason": "Permission mode is read_only."}

        if any(_is_within(resolved, r) for r in self.write_roots()):
            return {
                "allowed": True,
                "requires_confirm": (pmode == "explicit_confirm"),
                "resolved": res_str,
                "reason": "ok",
            }

        if any(_is_within(resolved, r) for r in self.read_roots()):
            return {
                "allowed": True,
                "requires_confirm": True,
                "resolved": res_str,
                "reason": "Write target is outside active workspace; explicit confirmation required.",
            }

        return {"allowed": False, "requires_confirm": False, "resolved": res_str, "reason": f"Write access denied outside workspace allowlist: {res_str}"}

    def check_url(self, url):
        """Validate URL scheme and optional domain allowlist/denylist."""
        raw = str(url or "").strip()
        if not raw:
            return {"allowed": False, "url": raw, "reason": "Empty URL."}
        parsed = urlparse(raw)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return {"allowed": False, "url": raw, "reason": f"Unsupported URL scheme '{scheme}'. Only http/https are allowed."}

        host = (parsed.hostname or "").strip().lower()
        if not host:
            return {"allowed": False, "url": raw, "reason": "URL has no valid hostname."}
        if host in _BLOCKED_HOST_NAMES:
            return {"allowed": False, "url": raw, "reason": f"Blocked internal/metadata host: {host}"}

        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return {"allowed": False, "url": raw, "reason": f"Blocked private/local IP target: {host}"}
        except ValueError:
            pass

        st = self.get_settings_fn() or {}
        denylist = [str(d).strip().lower() for d in (st.get("url_denylist") or []) if str(d).strip()]
        for bad in denylist:
            if host == bad or host.endswith("." + bad):
                return {"allowed": False, "url": raw, "reason": f"Domain is in url_denylist: {host}"}

        allowlist = [str(d).strip().lower() for d in (st.get("url_allowlist") or []) if str(d).strip()]
        if allowlist:
            matched = any(host == ok_d or host.endswith("." + ok_d) for ok_d in allowlist)
            if not matched:
                return {"allowed": False, "url": raw, "reason": f"Domain '{host}' is not in configured url_allowlist."}

        return {"allowed": True, "url": raw, "reason": "ok"}
