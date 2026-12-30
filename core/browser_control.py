"""Chrome / web-page DOM controller via Playwright (CDP attach or managed launch).

Safety & Compatibility:
- Lazy Playwright import so startup and offline tests never fail when Playwright is absent.
- Read-only inspection (`status`, `list_tabs`, `get_url`, `get_title`, `read_text`,
  `list_elements`, `screenshot`) runs without friction.
- Mutating page actions (`click`, `fill`, `press`, `close_tab`) are gated by `ApprovalGate`
  when called through `core.agent_tools`.
- Only `http://` and `https://` URLs are allowed (plus optional `PermissionPolicy.check_url`).
- All caught errors are redacted via `core.privacy.redact_secrets`.
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, List, Optional

from core.privacy import redact_secrets


READ_ONLY_BROWSER_ACTIONS = frozenset({
    "status",
    "list_tabs",
    "get_url",
    "get_title",
    "read_text",
    "list_elements",
    "screenshot",
})

MUTATING_BROWSER_ACTIONS = frozenset({
    "click",
    "fill",
    "press",
    "close_tab",
})


class BrowserController:
    """Thread-safe controller for Chrome tabs and live web-page DOM elements."""

    def __init__(
        self,
        cdp_url: Optional[str] = None,
        screenshot_dir: Optional[str] = None,
        playwright_context: Any = None,
        page_override: Any = None,
    ) -> None:
        self.cdp_url = (cdp_url or os.getenv("JARVIS_CHROME_CDP_URL", "http://127.0.0.1:9222")).strip()
        self.screenshot_dir = screenshot_dir or os.path.join(os.path.expanduser("~"), "Pictures", "Jarvis")
        self._lock = threading.Lock()
        self._pw: Any = playwright_context
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = page_override

    def _has_playwright(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except Exception:
            return False

    def status(self) -> Dict[str, Any]:
        installed = self._has_playwright()
        connected = self._page is not None or self._browser is not None
        return {
            "ok": connected,
            "playwright_installed": installed,
            "connected": connected,
            "cdp_url": self.cdp_url,
            "hint": (
                "Connected."
                if connected
                else (
                    "Install playwright (pip install playwright) and launch Chrome with "
                    "--remote-debugging-port=9222 to attach directly to your open browser."
                )
            ),
        }

    def connect(self, cdp_url: Optional[str] = None) -> Dict[str, Any]:
        """Attach to a running Chrome instance over CDP."""
        target_url = (cdp_url or self.cdp_url).strip()
        if not target_url.startswith(("http://", "https://", "ws://", "wss://")):
            return {"ok": False, "error": "Invalid CDP URL."}
        with self._lock:
            try:
                from playwright.sync_api import sync_playwright
                if self._pw is None:
                    self._pw = sync_playwright().start()
                self._browser = self._pw.chromium.connect_over_cdp(target_url)
                contexts = list(getattr(self._browser, "contexts", []) or [])
                self._context = contexts[0] if contexts else self._browser.new_context()
                pages = list(getattr(self._context, "pages", []) or [])
                self._page = pages[0] if pages else self._context.new_page()
                return {"ok": True, "url": getattr(self._page, "url", ""), "title": self._page.title()}
            except ImportError:
                return {
                    "ok": False,
                    "error": "Playwright is not installed. Run: .venv\\Scripts\\python.exe -m pip install playwright",
                }
            except Exception as exc:
                safe_err, _ = redact_secrets(str(exc))
                return {"ok": False, "error": f"CDP connect failed: {safe_err}"}

    def _require_page(self) -> tuple[Any, Optional[str]]:
        if self._page is not None:
            return self._page, None
        res = self.connect()
        if res.get("ok") and self._page is not None:
            return self._page, None
        return None, res.get("error") or "No active browser page connected."

    def list_tabs(self) -> Dict[str, Any]:
        if self._context is None and self._page is not None:
            return {"ok": True, "tabs": [{"index": 0, "url": getattr(self._page, "url", ""), "title": self._page.title()}]}
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        pages = list(getattr(self._context, "pages", [page]) or [page])
        tabs = []
        for idx, p in enumerate(pages):
            try:
                tabs.append({"index": idx, "url": getattr(p, "url", ""), "title": p.title()})
            except Exception:
                tabs.append({"index": idx, "url": "", "title": ""})
        return {"ok": True, "tabs": tabs}

    def switch_tab(self, index: int) -> Dict[str, Any]:
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        pages = list(getattr(self._context, "pages", [page]) or [page])
        idx = int(index)
        if idx < 0 or idx >= len(pages):
            return {"ok": False, "error": f"Tab index {idx} out of range (0..{len(pages) - 1})."}
        self._page = pages[idx]
        try:
            self._page.bring_to_front()
        except Exception:
            pass
        return {"ok": True, "index": idx, "url": getattr(self._page, "url", ""), "title": self._page.title()}

    def close_tab(self, index: Optional[int] = None) -> Dict[str, Any]:
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        target = page
        if index is not None and self._context is not None:
            pages = list(getattr(self._context, "pages", []) or [])
            if 0 <= int(index) < len(pages):
                target = pages[int(index)]
        try:
            target.close()
            if target is self._page:
                remaining = list(getattr(self._context, "pages", []) or []) if self._context is not None else []
                self._page = remaining[0] if remaining else None
            return {"ok": True, "closed": True}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def open_url(self, url: str, permission_policy: Any = None) -> Dict[str, Any]:
        target = str(url or "").strip()
        if not target.startswith(("http://", "https://")):
            return {"ok": False, "error": "Only http:// and https:// URLs are allowed."}
        if permission_policy is not None:
            chk = permission_policy.check_url(target)
            if not chk.get("allowed"):
                return {"ok": False, "error": chk.get("reason", "URL blocked by PermissionPolicy.")}
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            page.goto(target, timeout=15000, wait_until="domcontentloaded")
            return {"ok": True, "url": getattr(page, "url", target), "title": page.title()}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def read_text(self, max_chars: int = 3000) -> Dict[str, Any]:
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            raw = page.inner_text("body")
            clean, _ = redact_secrets(str(raw or "").strip())
            return {
                "ok": True,
                "url": getattr(page, "url", ""),
                "title": page.title(),
                "text": clean[: max(100, int(max_chars))],
            }
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def list_elements(self, selector: str = "a, button, input, textarea, [role='button']", limit: int = 25) -> Dict[str, Any]:
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            loc = page.locator(selector)
            count = min(int(limit), int(loc.count()))
            items: List[Dict[str, str]] = []
            for i in range(count):
                el = loc.nth(i)
                try:
                    txt = (el.inner_text(timeout=500) or "").strip()[:80]
                except Exception:
                    txt = ""
                try:
                    tag = str(el.evaluate("e => e.tagName.toLowerCase()") or "")
                except Exception:
                    tag = ""
                items.append({"index": str(i), "tag": tag, "text": redact_secrets(txt)[0]})
            return {"ok": True, "elements": items}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def click(self, selector: str) -> Dict[str, Any]:
        sel = str(selector or "").strip()
        if not sel:
            return {"ok": False, "error": "selector is required"}
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            page.locator(sel).first.click(timeout=5000)
            return {"ok": True, "clicked": sel, "url": getattr(page, "url", "")}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def fill(self, selector: str, value: str) -> Dict[str, Any]:
        sel = str(selector or "").strip()
        if not sel:
            return {"ok": False, "error": "selector is required"}
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            page.locator(sel).first.fill(str(value or ""), timeout=5000)
            return {"ok": True, "filled": sel}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def press(self, key: str) -> Dict[str, Any]:
        k = str(key or "").strip()
        if not k:
            return {"ok": False, "error": "key is required"}
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            page.keyboard.press(k)
            return {"ok": True, "pressed": k}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def screenshot(self) -> Dict[str, Any]:
        page, err = self._require_page()
        if err or page is None:
            return {"ok": False, "error": err}
        try:
            os.makedirs(self.screenshot_dir, exist_ok=True)
            path = os.path.join(self.screenshot_dir, f"browser_{time.strftime('%Y%m%d_%H%M%S')}.png")
            page.screenshot(path=path)
            return {"ok": True, "path": path}
        except Exception as exc:
            safe_err, _ = redact_secrets(str(exc))
            return {"ok": False, "error": safe_err}

    def execute(self, action: str, args: Optional[Dict[str, Any]] = None, permission_policy: Any = None) -> Dict[str, Any]:
        act = (action or "").strip().lower()
        p = dict(args or {})
        if act == "status":
            return self.status()
        if act == "list_tabs":
            return self.list_tabs()
        if act == "switch_tab":
            return self.switch_tab(int(p.get("index") or 0))
        if act == "close_tab":
            return self.close_tab(p.get("index"))
        if act == "open_url":
            return self.open_url(str(p.get("url") or ""), permission_policy=permission_policy)
        if act == "get_url":
            page, err = self._require_page()
            return {"ok": False, "error": err} if err or page is None else {"ok": True, "url": getattr(page, "url", "")}
        if act == "get_title":
            page, err = self._require_page()
            return {"ok": False, "error": err} if err or page is None else {"ok": True, "title": page.title()}
        if act == "read_text":
            return self.read_text(int(p.get("max_chars") or 3000))
        if act == "list_elements":
            return self.list_elements(str(p.get("selector") or "a, button, input, textarea, [role='button']"))
        if act == "click":
            return self.click(str(p.get("selector") or ""))
        if act == "fill":
            return self.fill(str(p.get("selector") or ""), str(p.get("value") or ""))
        if act == "press":
            return self.press(str(p.get("key") or ""))
        if act == "go_back":
            page, err = self._require_page()
            if err or page is None:
                return {"ok": False, "error": err}
            page.go_back()
            return {"ok": True, "url": getattr(page, "url", "")}
        if act == "reload":
            page, err = self._require_page()
            if err or page is None:
                return {"ok": False, "error": err}
            page.reload()
            return {"ok": True, "url": getattr(page, "url", "")}
        if act == "screenshot":
            return self.screenshot()
        return {"ok": False, "error": f"Unsupported browser action: {act}"}
