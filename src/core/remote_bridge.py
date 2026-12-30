"""QR Code generator (via OpenCV + Pillow) and optional Telegram Bot remote bridge."""
import os
import secrets
import threading
import time
import requests


def generate_qr_pil(text, size=260, border=22):
    """Generate a high-contrast scannable QR PIL Image with a white quiet zone."""
    import cv2
    from PIL import Image
    enc = cv2.QRCodeEncoder.create()
    mat = enc.encode(str(text))
    scaled = cv2.resize(mat, (size, size), interpolation=cv2.INTER_NEAREST)
    bordered = cv2.copyMakeBorder(
        scaled, border, border, border, border,
        borderType=cv2.BORDER_CONSTANT, value=255,
    )
    return Image.fromarray(bordered).convert("RGB")


class TelegramBridge:
    """Optional long-polling Telegram Bot bridge with strict chat-ID / pairing-code auth."""

    def __init__(self, get_token, get_chat_id, on_paired, on_command, log_fn, on_approval=None):
        self.get_token = get_token
        self.get_chat_id = get_chat_id
        self.on_paired = on_paired
        self.on_command = on_command
        self.log_fn = log_fn
        self.on_approval = on_approval
        self._stop = threading.Event()
        self._thread = None
        self._offset = 0
        self.running = False
        self.bot_username = ""
        self.last_error = ""
        self.pair_code = str(secrets.randbelow(900000) + 100000)

    def _api(self, token, method):
        return f"https://api.telegram.org/bot{token}/{method}"

    def check_token(self, token=None):
        tok = (token if token is not None else self.get_token() or "").strip()
        if not tok:
            return False, "No Telegram bot token configured."
        try:
            r = requests.get(self._api(tok, "getMe"), timeout=8).json()
            if r.get("ok"):
                uname = (r.get("result") or {}).get("username", "bot")
                self.bot_username = uname
                self.last_error = ""
                return True, f"@{uname}"
            err = r.get("description") or "Invalid bot token"
            self.last_error = err
            return False, err
        except Exception as e:
            self.last_error = str(e)
            return False, str(e)

    def send_message(self, text, chat_id=None):
        tok = (self.get_token() or "").strip()
        cid = str(chat_id or self.get_chat_id() or "").strip()
        if not tok or not cid:
            return False
        msg = (str(text) or "").strip() or "Done."
        for i in range(0, len(msg), 3800):
            try:
                requests.post(
                    self._api(tok, "sendMessage"),
                    json={"chat_id": cid, "text": msg[i:i + 3800]},
                    timeout=10,
                )
            except Exception:
                return False
        return True

    def send_approval_prompt(self, req_id, summary, chat_id=None):
        """Send an inline Approve / Deny button prompt for a guarded action."""
        tok = (self.get_token() or "").strip()
        cid = str(chat_id or self.get_chat_id() or "").strip()
        if not tok or not cid:
            return False
        rid = str(req_id or "").strip()[:32]
        text = f"Approval Required\n{str(summary or 'Guarded action').strip()[:3500]}"
        markup = {
            "inline_keyboard": [
                [
                    {"text": "Approve", "callback_data": f"approve:{rid}"},
                    {"text": "Deny", "callback_data": f"deny:{rid}"},
                ]
            ]
        }
        try:
            r = requests.post(
                self._api(tok, "sendMessage"),
                json={"chat_id": cid, "text": text, "reply_markup": markup},
                timeout=10,
            )
            return r.status_code == 200 and r.json().get("ok", False)
        except Exception:
            return False

    def send_photo(self, photo_path, caption="", chat_id=None):
        tok = (self.get_token() or "").strip()
        cid = str(chat_id or self.get_chat_id() or "").strip()
        if not tok or not cid or not os.path.isfile(photo_path):
            return False
        try:
            with open(photo_path, "rb") as f:
                r = requests.post(
                    self._api(tok, "sendPhoto"),
                    data={"chat_id": cid, "caption": (caption or "")[:900]},
                    files={"photo": f},
                    timeout=20,
                )
            return r.status_code == 200 and r.json().get("ok", False)
        except Exception:
            return False

    def start(self):
        if self._thread and self._thread.is_alive():
            return True, f"Already running ({self.bot_username or 'bot'})"
        tok = (self.get_token() or "").strip()
        if not tok:
            return False, "Telegram bot token not set."
        ok, info = self.check_token(tok)
        if not ok:
            return False, info
        self._stop.clear()
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True, info

    def stop(self):
        self._stop.set()
        self.running = False

    def _loop(self):
        while not self._stop.is_set():
            tok = (self.get_token() or "").strip()
            if not tok:
                self.running = False
                break
            try:
                resp = requests.get(
                    self._api(tok, "getUpdates"),
                    params={"offset": self._offset, "timeout": 20, "allowed_updates": '["message","callback_query"]'},
                    timeout=25,
                ).json()
                if not resp.get("ok"):
                    self.last_error = resp.get("description") or "Telegram API error"
                    self._stop.wait(4.0)
                    continue
                self.last_error = ""
                for upd in resp.get("result", []):
                    self._offset = max(self._offset, int(upd.get("update_id", 0)) + 1)
                    cb = upd.get("callback_query")
                    if cb:
                        self._handle_callback_query(tok, cb)
                        continue
                    msg = upd.get("message") or {}
                    text = (msg.get("text") or "").strip()
                    cid = str((msg.get("chat") or {}).get("id") or "").strip()
                    if not text or not cid:
                        continue
                    self._handle_incoming(cid, text)
            except Exception as e:
                self.last_error = str(e)
                self._stop.wait(3.0)
        self.running = False

    def _handle_callback_query(self, tok, cb):
        cb_id = str(cb.get("id") or "").strip()
        data = str(cb.get("data") or "").strip()
        msg = cb.get("message") or {}
        cid = str((msg.get("chat") or {}).get("id") or "").strip()
        msg_id = msg.get("message_id")
        auth_cid = str(self.get_chat_id() or "").strip()
        if not auth_cid or cid != auth_cid:
            self.log_fn(f"Telegram: Blocked unauthorized callback from chat {cid}.")
            return
        if ":" not in data:
            return
        action, req_id = data.split(":", 1)
        if action not in ("approve", "deny"):
            return
        approved = action == "approve"
        if callable(self.on_approval):
            try:
                self.on_approval(req_id, approved, cid)
            except Exception as exc:
                self.log_fn(f"Telegram approval error: {exc}")
        if tok and cb_id:
            try:
                requests.post(
                    self._api(tok, "answerCallbackQuery"),
                    json={"callback_query_id": cb_id, "text": "Approved" if approved else "Denied"},
                    timeout=8,
                )
            except Exception:
                pass
        if tok and cid and msg_id is not None:
            status_label = "APPROVED" if approved else "DENIED"
            orig = str(msg.get("text") or "").strip()
            try:
                requests.post(
                    self._api(tok, "editMessageText"),
                    json={"chat_id": cid, "message_id": msg_id, "text": f"{orig}\n\n[{status_label}]"},
                    timeout=8,
                )
            except Exception:
                pass

    def _handle_incoming(self, cid, text):
        auth_cid = str(self.get_chat_id() or "").strip()
        if not auth_cid:
            if text.strip() == f"/pair {self.pair_code}":
                self.on_paired(cid)
                self.send_message(
                    f"Paired with JARVIS! Authorized Chat ID: {cid}\nSend /help to see remote commands.",
                    chat_id=cid,
                )
                self.log_fn(f"Telegram: Paired with authorized chat {cid}.")
            else:
                self.send_message(
                    "Not paired yet. Enter the 6-digit pairing code shown in JARVIS HUD:\n/pair <code>",
                    chat_id=cid,
                )
            return
        if cid != auth_cid:
            self.log_fn(f"Telegram: Blocked unauthorized message from chat {cid}.")
            return
        try:
            self.on_command(text, cid, self)
        except Exception as e:
            self.send_message(f"Error: {e}", chat_id=cid)
