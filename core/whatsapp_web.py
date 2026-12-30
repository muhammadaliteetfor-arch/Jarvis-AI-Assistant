"""Deterministic WhatsApp Web automation via Playwright/CDP DOM selectors with structured fallback."""
import os
import time
import webbrowser


class WhatsAppWebDriver:
    """Prefers Playwright DOM selectors over fixed sleeps/hotkeys; falls back cleanly to pygetwindow/pyautogui."""

    def __init__(self, cdp_url=None, user_data_dir=None):
        self.cdp_url = (cdp_url or os.getenv("WHATSAPP_CDP_URL") or "").strip()
        self.user_data_dir = user_data_dir or os.path.join(os.path.expanduser("~"), ".jarvis_whatsapp_profile")
        self._pw = None
        self._browser = None
        self._page = None

    def has_playwright(self):
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            return False

    def _ensure_page(self):
        from playwright.sync_api import sync_playwright

        if self._page is not None and not self._page.is_closed():
            return self._page
        self._pw = sync_playwright().start()
        if self.cdp_url:
            self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url)
            ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
            self._page = ctx.pages[0] if ctx.pages else ctx.new_page()
        else:
            os.makedirs(self.user_data_dir, exist_ok=True)
            ctx = self._pw.chromium.launch_persistent_context(self.user_data_dir, headless=False)
            self._page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if "web.whatsapp.com" not in (self._page.url or ""):
            self._page.goto("https://web.whatsapp.com", wait_until="domcontentloaded", timeout=30000)
        return self._page

    def open_chat(self, contact_name):
        """Open a WhatsApp Web chat deterministically via Playwright DOM or window-focus fallback."""
        name = (contact_name or "").strip()
        if not name:
            return False, "Missing contact name."
        if self.has_playwright():
            try:
                page = self._ensure_page()
                search_sel = 'div[contenteditable="true"][data-tab="3"], div[role="textbox"][title*="Search"]'
                box = page.wait_for_selector(search_sel, timeout=18000)
                box.click()
                page.keyboard.press("Control+A")
                page.keyboard.type(name, delay=30)
                first_hit = page.wait_for_selector(f'span[title*="{name}" i], div[role="listitem"]', timeout=8000)
                first_hit.click()
                return True, f"Opened WhatsApp chat for {name} via Playwright DOM."
            except Exception as exc:
                return False, f"Playwright WhatsApp navigation failed: {exc}"

        return self._fallback_open_chat(name)

    def send_in_open_chat(self, text):
        msg = (text or "").strip()
        if not msg:
            return False, "Empty message."
        if self.has_playwright() and self._page is not None and not self._page.is_closed():
            try:
                compose_sel = 'footer div[contenteditable="true"][role="textbox"]'
                box = self._page.wait_for_selector(compose_sel, timeout=8000)
                box.click()
                self._page.keyboard.type(msg, delay=20)
                self._page.keyboard.press("Enter")
                return True, "WhatsApp message sent via Playwright DOM."
            except Exception as exc:
                return False, f"Playwright send failed: {exc}"

        try:
            import pyautogui
            pyautogui.write(msg, interval=0.025)
            pyautogui.press("enter")
            return True, "WhatsApp message sent."
        except Exception as exc:
            return False, str(exc)

    def _fallback_open_chat(self, name):
        """Deterministic window-focus fallback when Playwright is not installed."""
        import pyautogui
        activated = False
        try:
            import pygetwindow as gw
            for w in gw.getAllWindows():
                if "whatsapp" in (w.title or "").lower():
                    if getattr(w, "isMinimized", False):
                        w.restore()
                    w.activate()
                    activated = True
                    break
        except Exception:
            pass
        if not activated:
            webbrowser.open("https://web.whatsapp.com")
            time.sleep(6.5)
        else:
            time.sleep(0.8)
        pyautogui.hotkey("ctrl", "alt", "slash")
        time.sleep(0.5)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.write(name, interval=0.04)
        time.sleep(1.5)
        pyautogui.press("down")
        time.sleep(0.25)
        pyautogui.press("enter")
        return True, f"Opened WhatsApp chat for {name}."

    def close(self):
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass
        self._page = None
        self._browser = None
        self._pw = None
