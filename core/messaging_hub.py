"""WhatsApp & Email Smart Auto-Responder, Thread Summarizer, and Message Scheduler."""
import datetime
import email
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import formataddr
import html
import imaplib
import json
import mimetypes
import os
import re
import smtplib
import threading
import time
import uuid


_TAG_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"[ \t]+")
_BLANK_LINES_RE = re.compile(r"\n{3,}")
_EMAIL_ADDR_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_PHONE_RE = re.compile(r"^\+?[\d\s\-()]{7,20}$")


def get_email_config(settings=None):
    """Build unified SMTP + IMAP email configuration from .env and optional settings dict."""
    st = settings if isinstance(settings, dict) else {}

    def _pick(env_key, st_key, default=""):
        val = os.getenv(env_key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
        sval = st.get(st_key)
        return str(sval).strip() if sval is not None and str(sval).strip() != "" else default

    def _port(env_key, st_key, default_port):
        raw = _pick(env_key, st_key, str(default_port))
        try:
            p = int(raw)
            return p if 1 <= p <= 65535 else default_port
        except (TypeError, ValueError):
            return default_port

    smtp_port = _port("SMTP_PORT", "smtp_port", 465)
    default_sec = "starttls" if smtp_port == 587 else "ssl"
    sec = _pick("SMTP_SECURITY", "smtp_security", default_sec).lower()
    if sec not in ("ssl", "starttls", "none"):
        sec = default_sec

    return {
        "email": _pick("EMAIL_ADDRESS", "email_address", ""),
        "password": _pick("EMAIL_APP_PASSWORD", "email_app_password", ""),
        "from_name": _pick("EMAIL_FROM_NAME", "email_from_name", ""),
        "smtp_host": _pick("SMTP_HOST", "smtp_host", "smtp.gmail.com"),
        "smtp_port": smtp_port,
        "smtp_security": sec,
        "imap_host": _pick("IMAP_HOST", "imap_host", "imap.gmail.com"),
        "imap_port": _port("IMAP_PORT", "imap_port", 993),
        "imap_folder": _pick("IMAP_FOLDER", "imap_folder", "INBOX"),
    }


def save_env_keys(env_path, updates):
    """Update or append KEY=VALUE pairs in .env without clobbering existing lines or comments."""
    clean = {str(k).strip(): str(v).replace("\r", "").replace("\n", "") for k, v in (updates or {}).items() if str(k).strip()}
    if not clean:
        return
    lines = []
    if os.path.isfile(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()

    seen = set()
    new_lines = []
    for ln in lines:
        stripped = ln.strip()
        matched_key = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            cand = stripped.split("=", 1)[0].strip()
            if cand in clean:
                matched_key = cand
        if matched_key is not None:
            new_lines.append(f"{matched_key}={clean[matched_key]}")
            seen.add(matched_key)
        else:
            new_lines.append(ln)

    for k, v in clean.items():
        if k not in seen:
            new_lines.append(f"{k}={v}")

    parent = os.path.dirname(os.path.abspath(env_path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(env_path, "w", encoding="utf-8") as f:
        f.write("\n".join(new_lines) + "\n")
    for k, v in clean.items():
        os.environ[k] = v


def _open_smtp_client(cfg, timeout=30):
    host = cfg["smtp_host"]
    port = int(cfg["smtp_port"])
    sec = cfg["smtp_security"]
    if sec == "ssl":
        srv = smtplib.SMTP_SSL(host, port, timeout=timeout)
        srv.ehlo()
        return srv
    srv = smtplib.SMTP(host, port, timeout=timeout)
    srv.ehlo()
    if sec == "starttls":
        srv.starttls()
        srv.ehlo()
    return srv


def send_email_smtp(
    to,
    subject,
    body,
    cfg=None,
    cc="",
    bcc="",
    reply_to="",
    in_reply_to="",
    attachments=None,
):
    """Send an email over configured SMTP (SSL 465, STARTTLS 587, or plain)."""
    conf = cfg or get_email_config()
    user, pwd = conf.get("email", ""), conf.get("password", "")
    if not user or not pwd:
        return False, "Email is not set up. Add EMAIL_ADDRESS and EMAIL_APP_PASSWORD in .env or Gmail Setup."

    msg = EmailMessage()
    from_name = conf.get("from_name", "")
    msg["From"] = formataddr((from_name, user)) if from_name else user
    msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    if reply_to:
        msg["Reply-To"] = reply_to
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg["Subject"] = subject or "Message from Jarvis"
    msg.set_content(body or "")

    for path in (attachments or []):
        if not path or not os.path.isfile(path):
            continue
        ctype, _ = mimetypes.guess_type(path)
        maintype, subtype = (ctype.split("/", 1) if ctype and "/" in ctype else ("application", "octet-stream"))
        with open(path, "rb") as f:
            msg.add_attachment(f.read(), maintype=maintype, subtype=subtype, filename=os.path.basename(path))

    try:
        with _open_smtp_client(conf, timeout=30) as srv:
            srv.login(user, pwd)
            srv.send_message(msg)
        return True, f"Email sent via SMTP ({conf['smtp_host']}:{conf['smtp_port']})"
    except Exception as e:
        return False, f"SMTP send failed: {e}"


def test_smtp_connection(cfg=None):
    """Verify SMTP host, port, TLS/SSL handshake, and login credentials."""
    conf = cfg or get_email_config()
    user, pwd = conf.get("email", ""), conf.get("password", "")
    if not user or not pwd:
        return False, "Missing EMAIL_ADDRESS or EMAIL_APP_PASSWORD."
    try:
        with _open_smtp_client(conf, timeout=15) as srv:
            srv.login(user, pwd)
        return True, f"SMTP OK ({conf['smtp_host']}:{conf['smtp_port']} {conf['smtp_security'].upper()})"
    except Exception as e:
        return False, f"SMTP failed ({conf['smtp_host']}:{conf['smtp_port']}): {e}"


def test_imap_connection(cfg=None):
    """Verify IMAP host, port, SSL login, and read-only folder access."""
    conf = cfg or get_email_config()
    user, pwd = conf.get("email", ""), conf.get("password", "")
    if not user or not pwd:
        return False, "Missing EMAIL_ADDRESS or EMAIL_APP_PASSWORD."
    folder = conf.get("imap_folder") or "INBOX"
    try:
        with imaplib.IMAP4_SSL(conf["imap_host"], int(conf["imap_port"]), timeout=15) as box:
            box.login(user, pwd)
            box.select(folder, readonly=True)
            _, u_data = box.search(None, "UNSEEN")
            _, a_data = box.search(None, "ALL")
            unseen = len(u_data[0].split()) if u_data and u_data[0] else 0
            total = len(a_data[0].split()) if a_data and a_data[0] else 0
        return True, f"IMAP OK ({conf['imap_host']}:{conf['imap_port']} {folder}: {unseen} unread / {total} total)"
    except Exception as e:
        return False, f"IMAP failed ({conf['imap_host']}:{conf['imap_port']}): {e}"


def test_email_protocols(cfg=None):
    """Test both SMTP (sending) and IMAP (receiving) protocols."""
    conf = cfg or get_email_config()
    s_ok, s_msg = test_smtp_connection(conf)
    i_ok, i_msg = test_imap_connection(conf)
    return {
        "ok": s_ok and i_ok,
        "smtp_ok": s_ok,
        "smtp_msg": s_msg,
        "imap_ok": i_ok,
        "imap_msg": i_msg,
    }


def normalize_contacts_dict(raw, norm_phone_fn=None):
    """Normalize flat or legacy nested contacts JSON into {lower_name: {'phone': ..., 'email': ...}}."""
    if not isinstance(raw, dict):
        return {}
    out = {}
    legacy_list = raw.get("contacts")
    top_email = raw.get("email") if isinstance(raw.get("email"), str) else ""
    if isinstance(legacy_list, list):
        for idx, item in enumerate(legacy_list):
            if not isinstance(item, dict):
                continue
            cname = str(item.get("name") or "").strip().lower()
            if not cname:
                continue
            entry = {}
            ph = str(item.get("phone") or "").strip()
            em = str(item.get("email") or (top_email if idx == 0 and len(legacy_list) == 1 else "")).strip()
            if ph:
                entry["phone"] = norm_phone_fn(ph) if norm_phone_fn else ph
            if em:
                entry["email"] = em
            if entry:
                out[cname] = entry

    for k, v in raw.items():
        if k in ("contacts", "email") and isinstance(legacy_list, list):
            continue
        if not isinstance(v, dict):
            continue
        cname = str(k or "").strip().lower()
        if not cname:
            continue
        entry = {}
        ph = str(v.get("phone") or "").strip()
        em = str(v.get("email") or "").strip()
        if ph:
            entry["phone"] = norm_phone_fn(ph) if norm_phone_fn else ph
        if em:
            entry["email"] = em
        if entry:
            out[cname] = entry
    return out


def _clean_text(raw):
    txt = (raw or "").replace("\r\n", "\n").replace("\r", "\n")
    txt = _BLANK_LINES_RE.sub("\n\n", txt)
    return txt.strip()


def _html_to_text(raw_html):
    text = _TAG_RE.sub(" ", raw_html or "")
    text = html.unescape(text)
    lines = [_WS_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    return _clean_text("\n".join(ln for ln in lines if ln))


def _decode_mime_header(val):
    if not val:
        return ""
    try:
        return str(make_header(decode_header(val))).strip()
    except Exception:
        return str(val).strip()


def extract_email_body(msg, max_chars=2500):
    """Extract clean plain-text body from an email.message.Message."""
    if msg is None:
        return ""
    plain_parts = []
    html_parts = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/plain":
                plain_parts.append(decoded)
            elif ctype == "text/html":
                html_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload is not None:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except Exception:
                decoded = payload.decode("utf-8", errors="replace")
        else:
            decoded = str(msg.get_payload() or "")
        ctype = (msg.get_content_type() or "text/plain").lower()
        if ctype == "text/html":
            html_parts.append(decoded)
        else:
            plain_parts.append(decoded)

    text = _clean_text("\n".join(plain_parts)) if plain_parts else _html_to_text("\n".join(html_parts))
    return text[:max_chars]


def parse_schedule_time(expr, now_ts=None):
    """Parse relative or clock schedule text into an epoch timestamp.

    Supports:
    - 'in 10m', 'in 15 minutes', 'in 2 hours', 'after 30s'
    - 'at 5:30 pm', '5:30 pm', '17:45', 'tomorrow 9am', 'tomorrow at 9:30 am'
    - 'YYYY-MM-DD HH:MM'
    Returns (timestamp_or_None, error_or_empty).
    """
    s = (expr or "").strip().lower()
    if not s:
        return None, "Specify when to send (e.g., 'in 15m', 'at 6:30 pm', or 'tomorrow 9am')."
    now_val = float(now_ts if now_ts is not None else time.time())
    now_dt = datetime.datetime.fromtimestamp(now_val)

    # ISO date + time: YYYY-MM-DD HH:MM
    m_iso = re.match(r"^(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})(?:\s*(a\.?m\.?|p\.?m\.?))?$", s)
    if m_iso:
        try:
            d = datetime.date.fromisoformat(m_iso.group(1))
            hr, mn = int(m_iso.group(2)), int(m_iso.group(3))
            ap = (m_iso.group(4) or "").replace(".", "")[:1]
            if ap == "p" and hr < 12:
                hr += 12
            elif ap == "a" and hr == 12:
                hr = 0
            if hr > 23 or mn > 59:
                return None, "Invalid hour or minute."
            dt = datetime.datetime(d.year, d.month, d.day, hr, mn, 0)
            return dt.timestamp(), ""
        except ValueError:
            return None, "Invalid date/time format."

    # Relative: in/after N sec/min/hr
    m_rel = re.search(
        r"\b(?:(?:in|after|for)\s+)?(\d+(?:\.\d+)?|an?|one|half\s+an?)\s*"
        r"(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)\b",
        s,
    )
    if m_rel:
        raw_n = m_rel.group(1).strip()
        if raw_n.startswith("half"):
            num = 0.5
        elif raw_n in ("a", "an", "one"):
            num = 1.0
        else:
            num = float(raw_n)
        unit = m_rel.group(2)
        if unit.startswith("s"):
            secs = num
        elif unit.startswith("h"):
            secs = num * 3600.0
        else:
            secs = num * 60.0
        if secs <= 0:
            return None, "Schedule delay must be greater than zero."
        return now_val + secs, ""

    # Clock time with optional 'tomorrow'
    is_tomorrow = "tomorrow" in s
    m_clk = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(a\.?m\.?|p\.?m\.?)?\b", s)
    if m_clk and (m_clk.group(2) is not None or m_clk.group(3) or "at " in s or is_tomorrow):
        hr = int(m_clk.group(1))
        mn = int(m_clk.group(2) or 0)
        ap = (m_clk.group(3) or "").replace(".", "")[:1]
        if hr > 23 or mn > 59:
            return None, "Invalid time of day."
        if ap == "p" and hr < 12:
            hr += 12
        elif ap == "a" and hr == 12:
            hr = 0
        hours = [hr] if (ap or hr > 12) else [hr % 12, hr % 12 + 12]
        candidates = []
        base_dt = now_dt + datetime.timedelta(days=1) if is_tomorrow else now_dt
        for h in hours:
            cand = base_dt.replace(hour=h, minute=mn, second=0, microsecond=0)
            if not is_tomorrow and cand <= now_dt:
                cand += datetime.timedelta(days=1)
            candidates.append(cand)
        return min(candidates).timestamp(), ""

    return None, "Could not understand schedule time. Try 'in 15m', 'at 6:30 pm', or 'tomorrow 9am'."


_TAIL_WHEN_RE = re.compile(
    r"^(?P<prefix>.+?)\s+(?P<when>"
    r"(?:in|after|for)\s+(?:\d+(?:\.\d+)?|an?|one|half\s+an?)\s*(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h)"
    r"|tomorrow\s+(?:at\s+)?\d{1,2}(?::\d{2})?(?:\s*(?:a\.?m\.?|p\.?m\.?))?"
    r"|at\s+\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?"
    r"|\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)"
    r"|\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}(?:\s*(?:a\.?m\.?|p\.?m\.?))?"
    r")$",
    re.IGNORECASE,
)


def parse_draft_voice_command(command):
    """Parse 'draft/auto-reply <channel> to <multi-word name> [saying/about <notes>]'.

    Returns (channel, recipient, instruction) or None.
    """
    c = (command or "").strip().lower()
    if not c:
        return None
    m_ch = re.match(
        r"^(?:draft|compose|prepare|auto[\s-]?reply)\s+(?:an?\s+)?(whatsapp|email)\s+(?:reply|message)?\s*(?:to\s+)?(.+)$",
        c,
    )
    if m_ch:
        ch, rest = m_ch.group(1), m_ch.group(2).strip()
        parts = re.split(r"\s+(?:saying|that says|about|that|regarding)\s+", rest, maxsplit=1)
        who = parts[0].strip()
        instr = parts[1].strip() if len(parts) > 1 else ""
        return (ch, who, instr) if who else None

    m_rep = re.match(r"^(?:(?:draft|compose|prepare)\s+(?:a\s+)?reply|auto[\s-]?reply(?:\s+reply)?)\s+(?:to\s+)?(.+)$", c)
    if m_rep:
        rest = m_rep.group(1).strip()
        parts = re.split(r"\s+(?:saying|that says|about|that|regarding)\s+", rest, maxsplit=1)
        who_part = parts[0].strip()
        instr = parts[1].strip() if len(parts) > 1 else ""
        ch = "whatsapp"
        m_via = re.match(r"^(.+?)\s+(?:on|via)\s+(whatsapp|email)$", who_part)
        if m_via:
            who_part, ch = m_via.group(1).strip(), m_via.group(2)
        return (ch, who_part, instr) if who_part else None
    return None


def parse_schedule_voice_command(command):
    """Parse 'schedule whatsapp/email [message] to <multi-word name> <when> saying <body>'
    or reversed '<name> saying <body> <when>'.

    Returns (channel, recipient, when_expr, body) or None.
    """
    c = (command or "").strip().lower()
    m = re.match(r"^schedule\s+(?:an?\s+)?(whatsapp|email)(?:\s+message)?\s+(?:to\s+)?(.+)$", c)
    if not m:
        return None
    ch, rest = m.group(1), m.group(2).strip()
    parts = re.split(r"\s+(?:saying|that says|about|body)\s+", rest, maxsplit=1)
    if len(parts) != 2:
        return None
    head, tail = parts[0].strip(), parts[1].strip()
    if not head or not tail:
        return None

    m_head = _TAIL_WHEN_RE.match(head)
    if m_head:
        return ch, m_head.group("prefix").strip(), m_head.group("when").strip(), tail

    m_tail = _TAIL_WHEN_RE.match(tail)
    if m_tail:
        return ch, head, m_tail.group("when").strip(), m_tail.group("prefix").strip()

    return ch, head, "", tail


def _parse_draft_output(raw_text, channel, fallback_subject="Re: Follow-up"):
    """Split AI-generated draft into (subject, body) cleanly."""
    txt = (raw_text or "").strip()
    if channel != "email":
        # Strip accidental Subject: header on WhatsApp drafts
        txt = re.sub(r"^Subject:\s*.*?\n+", "", txt, flags=re.IGNORECASE).strip()
        return "", txt

    m = re.match(r"^Subject:\s*(.+?)\r?\n+(.*)$", txt, flags=re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return fallback_subject, txt


class MessagingHub:
    """Thread-safe smart auto-responder, thread summarizer, and message scheduler."""

    VALID_CHANNELS = ("whatsapp", "email")
    VALID_TONES = ("professional", "friendly", "short", "urdu")

    def __init__(
        self,
        json_path,
        ask_text_fn=None,
        resolve_contact_fn=None,
        send_whatsapp_fn=None,
        send_email_fn=None,
        get_email_cfg_fn=None,
        log_fn=None,
        on_dispatch=None,
    ):
        self.json_path = json_path
        self.ask_text_fn = ask_text_fn
        self.resolve_contact_fn = resolve_contact_fn
        self.send_whatsapp_fn = send_whatsapp_fn
        self.send_email_fn = send_email_fn
        self.get_email_cfg_fn = get_email_cfg_fn or get_email_config
        self.log_fn = log_fn or (lambda _m: None)
        self.on_dispatch = on_dispatch
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._ensure_file()

    def _ensure_file(self):
        if os.path.isfile(self.json_path):
            return
        self._save_items([])

    def _load_items(self):
        try:
            with open(self.json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return []

    def _save_items(self, items):
        parent = os.path.dirname(os.path.abspath(self.json_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(self.json_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    def resolve_recipient(self, channel, recipient, target=""):
        """Public wrapper resolving contact name or direct phone/email into (name, target)."""
        return self._resolve_target(channel, recipient, target=target)

    def _resolve_target(self, channel, recipient, target=""):
        t = (target or "").strip()
        r = (recipient or "").strip()
        if t:
            return r or t, t
        if channel == "email" and _EMAIL_ADDR_RE.match(r):
            return r, r
        if channel == "whatsapp" and _PHONE_RE.match(r) and any(ch.isdigit() for ch in r):
            return r, r
        if self.resolve_contact_fn and r:
            key, info = self.resolve_contact_fn(r)
            if info:
                field = "email" if channel == "email" else "phone"
                val = (info.get(field) or "").strip()
                if val:
                    return key or r, val
        return r, ""

    # ---------------- Read-Only Unread Email Fetch, Search & Summaries ----------------
    def _fetch_imap_messages(self, criteria="UNSEEN", folder=None, limit=5, readonly=True):
        conf = self.get_email_cfg_fn() if self.get_email_cfg_fn else get_email_config()
        user, pwd = conf.get("email", ""), conf.get("password", "")
        if not user or not pwd:
            return {
                "ok": False,
                "matched_count": 0,
                "items": [],
                "error": "Email is not set up. Add EMAIL_ADDRESS and EMAIL_APP_PASSWORD in .env or Gmail Setup.",
            }
        target_folder = folder or conf.get("imap_folder") or "INBOX"
        try:
            with imaplib.IMAP4_SSL(conf["imap_host"], int(conf["imap_port"]), timeout=20) as box:
                box.login(user, pwd)
                box.select(target_folder, readonly=readonly)
                _, data = box.search(None, criteria)
                raw_ids = data[0].split() if data and data[0] else []
                total = len(raw_ids)
                items = []
                for msg_id in raw_ids[-max(1, int(limit)):][::-1]:
                    _, fetched = box.fetch(msg_id, "(BODY.PEEK[])")
                    raw_bytes = b""
                    for part in fetched or []:
                        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                            raw_bytes = bytes(part[1])
                            break
                    if not raw_bytes:
                        continue
                    msg = email.message_from_bytes(raw_bytes)
                    sender_raw = _decode_mime_header(msg.get("From", ""))
                    sender_name = re.sub(r"<.*?>", "", sender_raw).strip(' "') or sender_raw or "Unknown"
                    m_addr = re.search(r"<([^>]+)>", sender_raw)
                    sender_email = (m_addr.group(1) if m_addr else sender_raw).strip()
                    subject = _decode_mime_header(msg.get("Subject", "")) or "(no subject)"
                    date_str = _decode_mime_header(msg.get("Date", ""))
                    message_id = (msg.get("Message-ID") or "").strip()
                    body = extract_email_body(msg, max_chars=2000)
                    items.append({
                        "id": msg_id.decode(errors="ignore"),
                        "message_id": message_id,
                        "sender": sender_name,
                        "sender_email": sender_email,
                        "subject": subject,
                        "date": date_str,
                        "body": body,
                        "preview": " ".join(body.split())[:220],
                    })
                return {"ok": True, "matched_count": total, "items": items, "error": ""}
        except Exception as e:
            return {"ok": False, "matched_count": 0, "items": [], "error": f"Could not read inbox: {e}"}

    def fetch_unread_emails(self, limit=5):
        """Fetch unread emails in read-only IMAP mode without marking them read.

        Returns dict: {"ok": bool, "unread_count": int, "items": [...], "error": str}
        """
        res = self._fetch_imap_messages(criteria="UNSEEN", limit=limit, readonly=True)
        return {
            "ok": res["ok"],
            "unread_count": res["matched_count"],
            "items": res["items"],
            "error": res["error"],
        }

    def search_emails(self, query="", folder=None, limit=8):
        """Search IMAP mailbox in read-only mode by sender/subject or 'ALL'/'UNSEEN'."""
        q = (query or "").strip()
        if not q or q.upper() in ("ALL", "UNSEEN"):
            criteria = q.upper() if q else "ALL"
        else:
            safe_q = q.replace('"', "")
            criteria = f'(OR FROM "{safe_q}" SUBJECT "{safe_q}")'
        res = self._fetch_imap_messages(criteria=criteria, folder=folder, limit=limit, readonly=True)
        return {
            "ok": res["ok"],
            "count": res["matched_count"],
            "items": res["items"],
            "error": res["error"],
        }

    def mark_email_read(self, msg_id, read=True, folder=None):
        """Mark a specific IMAP message ID as read or unread."""
        if not msg_id:
            return False, "Missing email ID."
        conf = self.get_email_cfg_fn() if self.get_email_cfg_fn else get_email_config()
        user, pwd = conf.get("email", ""), conf.get("password", "")
        if not user or not pwd:
            return False, "Email credentials are not configured."
        target_folder = folder or conf.get("imap_folder") or "INBOX"
        try:
            with imaplib.IMAP4_SSL(conf["imap_host"], int(conf["imap_port"]), timeout=15) as box:
                box.login(user, pwd)
                box.select(target_folder, readonly=False)
                op = "+FLAGS" if read else "-FLAGS"
                box.store(str(msg_id).encode(), op, "\\Seen")
            return True, f"Marked email #{msg_id} as {'read' if read else 'unread'}."
        except Exception as e:
            return False, f"Failed to update flag: {e}"

    def summarize_emails_list(self, items, total_count=None):
        """Summarize pre-fetched email dicts into a concise briefing."""
        if not items:
            return "You have no unread emails."
        count = total_count if total_count is not None else len(items)
        digest_lines = []
        for idx, it in enumerate(items[:8], 1):
            snippet = (it.get("body") or it.get("preview") or "").strip()[:450]
            digest_lines.append(
                f"{idx}. From: {it.get('sender', 'Unknown')} ({it.get('sender_email', '')}) | "
                f"Subject: {it.get('subject', '(no subject)')}\n   Snippet: {snippet}"
            )
        prompt = (
            f"Summarize these {len(items)} recent unread emails (out of {count} total unread). "
            "Highlight urgent items, deadlines, and who needs a reply in 3-5 crisp bullet points:\n\n"
            + "\n".join(digest_lines)
        )
        ans = (self.ask_text_fn(prompt) or "").strip() if self.ask_text_fn else ""
        if ans:
            return ans
        # Deterministic fallback if LLM is offline/unavailable
        lines = [f"{count} unread email(s):"]
        for it in items[:5]:
            lines.append(f"- {it.get('sender', 'Unknown')}: {it.get('subject', '(no subject)')}")
        return "\n".join(lines)

    def summarize_unread_emails(self, limit=5):
        """Fetch unread emails in read-only mode and summarize them."""
        res = self.fetch_unread_emails(limit=limit)
        if not res["ok"]:
            return {"ok": False, "unread_count": 0, "items": [], "summary": res["error"]}
        summary = self.summarize_emails_list(res["items"], total_count=res["unread_count"])
        return {
            "ok": True,
            "unread_count": res["unread_count"],
            "items": res["items"],
            "summary": summary,
        }

    def summarize_thread(self, thread_text):
        """Summarize a pasted WhatsApp chat thread or long email thread."""
        raw = (thread_text or "").strip()
        if not raw:
            return {"ok": False, "summary": "Paste or select a message thread first."}
        clipped = raw[:5000]
        prompt = (
            "Summarize this message/email thread clearly:\n"
            "1) Main topic & key points (2-3 bullets)\n"
            "2) Questions asked or action items pending\n"
            "3) Suggested reply angle in 1 short sentence.\n\n"
            f"{clipped}"
        )
        ans = (self.ask_text_fn(prompt) or "").strip() if self.ask_text_fn else ""
        if not ans:
            lines = [ln.strip() for ln in clipped.splitlines() if ln.strip()]
            ans = "Thread preview: " + " | ".join(lines[:4])[:400]
        return {"ok": True, "summary": ans}

    # ---------------- Smart Draft & Preview Generation ----------------
    def draft_reply(
        self,
        incoming_text="",
        channel="whatsapp",
        contact_name="",
        tone="professional",
        instruction="",
        subject_hint="",
    ):
        """Generate a ready-to-preview reply without sending anything automatically."""
        ch = (channel or "whatsapp").strip().lower()
        if ch not in self.VALID_CHANNELS:
            ch = "whatsapp"
        tn = (tone or "professional").strip().lower()
        if tn not in self.VALID_TONES:
            tn = "professional"

        tone_desc = {
            "professional": "polite, clear, and professional",
            "friendly": "warm, natural, and friendly",
            "short": "brief and direct (1-2 sentences)",
            "urdu": "natural conversational Urdu (اردو script)",
        }[tn]

        who = (contact_name or "").strip()
        resolved_name, target = self._resolve_target(ch, who)
        fallback_subj = (
            subject_hint.strip()
            if subject_hint and subject_hint.strip().lower().startswith("re:")
            else (f"Re: {subject_hint.strip()}" if subject_hint and subject_hint.strip() else "Message from Ali")
        )

        context_bits = []
        if resolved_name:
            context_bits.append(f"Recipient: {resolved_name}")
        if subject_hint:
            context_bits.append(f"Original Subject: {subject_hint}")
        if incoming_text and incoming_text.strip():
            context_bits.append(f"Incoming message/thread:\n{incoming_text.strip()[:3500]}")
        if instruction and instruction.strip():
            context_bits.append(f"User's intent/notes: {instruction.strip()}")

        if not context_bits:
            return {
                "ok": False,
                "channel": ch,
                "recipient": resolved_name,
                "target": target,
                "subject": fallback_subj if ch == "email" else "",
                "body": "",
                "tone": tn,
                "error": "Provide an incoming message or reply instruction first.",
            }

        if ch == "email":
            fmt_rule = (
                "Format your response strictly as:\n"
                "Subject: <short subject line>\n\n"
                "<email body ready to send>"
            )
        else:
            fmt_rule = "Output ONLY the WhatsApp reply text ready to send (no Subject line, no quotes)."

        prompt = (
            f"Draft a {tone_desc} {ch} message.\n"
            f"{fmt_rule}\n\n"
            + "\n\n".join(context_bits)
        )
        raw = (self.ask_text_fn(prompt) or "").strip() if self.ask_text_fn else ""
        if not raw:
            # Deterministic fallback if AI unavailable
            if instruction and instruction.strip():
                body = instruction.strip()
            else:
                body = f"Hi {resolved_name or 'there'}, thanks for your message! I'll get back to you shortly."
            subj = fallback_subj if ch == "email" else ""
        else:
            subj, body = _parse_draft_output(raw, ch, fallback_subject=fallback_subj)

        return {
            "ok": bool(body),
            "channel": ch,
            "recipient": resolved_name or who,
            "target": target,
            "subject": subj if ch == "email" else "",
            "body": body,
            "tone": tn,
            "error": "" if body else "Failed to draft reply.",
        }

    # ---------------- Queue CRUD: Drafts & Scheduled Sends ----------------
    def list_items(self, status=None):
        with self._lock:
            items = self._load_items()
        if status:
            items = [it for it in items if it.get("status") == status]
        items.sort(key=lambda x: (x.get("status") != "scheduled", float(x.get("send_at") or x.get("created_at") or 0)))
        return [dict(it) for it in items]

    def get_item(self, item_id):
        with self._lock:
            for it in self._load_items():
                if it.get("id") == item_id:
                    return dict(it)
        return None

    def save_draft(self, channel, recipient, body, subject="", target=""):
        ch = (channel or "whatsapp").strip().lower()
        if ch not in self.VALID_CHANNELS:
            return False, "Channel must be 'whatsapp' or 'email'."
        text = (body or "").strip()
        if not text:
            return False, "Message body cannot be empty."
        resolved_name, resolved_target = self._resolve_target(ch, recipient, target=target)
        entry = {
            "id": uuid.uuid4().hex[:10],
            "channel": ch,
            "recipient": resolved_name or (recipient or "").strip() or "unknown",
            "target": resolved_target,
            "subject": (subject or "").strip() if ch == "email" else "",
            "body": text,
            "status": "draft",
            "send_at": 0.0,
            "created_at": time.time(),
            "sent_at": 0.0,
            "error": "",
        }
        with self._lock:
            items = self._load_items()
            items.append(entry)
            self._save_items(items)
        return True, entry

    def schedule_message(self, channel, recipient, body, send_at_ts, subject="", target="", now_ts=None):
        ch = (channel or "whatsapp").strip().lower()
        if ch not in self.VALID_CHANNELS:
            return False, "Channel must be 'whatsapp' or 'email'."
        text = (body or "").strip()
        if not text:
            return False, "Message body cannot be empty."
        try:
            ts = float(send_at_ts)
        except (TypeError, ValueError):
            return False, "Invalid schedule timestamp."
        ref_now = float(now_ts if now_ts is not None else time.time())
        if ts < ref_now - 5.0:
            return False, "Scheduled time must be in the future."

        resolved_name, resolved_target = self._resolve_target(ch, recipient, target=target)
        if not resolved_target:
            need = "email address" if ch == "email" else "phone number"
            return False, f"No {need} found for '{recipient}'. Add it in Contacts or enter it directly."

        entry = {
            "id": uuid.uuid4().hex[:10],
            "channel": ch,
            "recipient": resolved_name or recipient,
            "target": resolved_target,
            "subject": ((subject or "").strip() or "Message from Jarvis") if ch == "email" else "",
            "body": text,
            "status": "scheduled",
            "send_at": ts,
            "created_at": ref_now,
            "sent_at": 0.0,
            "error": "",
        }
        with self._lock:
            items = self._load_items()
            items.append(entry)
            self._save_items(items)
        return True, entry

    def cancel_item(self, item_id):
        with self._lock:
            items = self._load_items()
            kept = []
            removed = None
            for it in items:
                if it.get("id") == item_id:
                    removed = it
                else:
                    kept.append(it)
            if removed is None:
                return False, "Item not found."
            self._save_items(kept)
        return True, f"Removed {removed.get('channel', 'message')} for {removed.get('recipient', 'contact')}."

    def cancel_by_recipient(self, recipient_query=""):
        q = (recipient_query or "").strip().lower()
        with self._lock:
            items = self._load_items()
            kept = []
            cancelled = 0
            for it in items:
                is_sched = it.get("status") == "scheduled"
                matches = (not q) or (q in (it.get("recipient") or "").lower())
                if is_sched and matches:
                    cancelled += 1
                else:
                    kept.append(it)
            self._save_items(kept)
        return cancelled

    def send_item_now(
        self,
        channel,
        recipient,
        body,
        subject="",
        target="",
        item_id=None,
        cc="",
        in_reply_to="",
        attachments=None,
    ):
        """Dispatch a WhatsApp message or Email immediately via configured senders."""
        ch = (channel or "whatsapp").strip().lower()
        if ch not in self.VALID_CHANNELS:
            return False, "Channel must be 'whatsapp' or 'email'."
        text = (body or "").strip()
        if not text:
            return False, "Message body cannot be empty."

        resolved_name, resolved_target = self._resolve_target(ch, recipient, target=target)
        if not resolved_target:
            need = "email address" if ch == "email" else "phone number"
            return False, f"No {need} found for '{recipient}'."

        ok, msg = self._dispatch_payload(
            ch, resolved_target, text, subject=subject,
            cc=cc, in_reply_to=in_reply_to, attachments=attachments,
        )
        if item_id:
            with self._lock:
                items = self._load_items()
                for it in items:
                    if it.get("id") == item_id:
                        it["status"] = "sent" if ok else "failed"
                        it["sent_at"] = time.time() if ok else 0.0
                        it["error"] = "" if ok else msg
                        break
                self._save_items(items)
        return ok, msg

    def _dispatch_payload(self, channel, target, body, subject="", cc="", in_reply_to="", attachments=None):
        try:
            if channel == "whatsapp":
                if not self.send_whatsapp_fn:
                    return False, "WhatsApp sender is not configured."
                res = str(self.send_whatsapp_fn(target, body) or "")
                ok = "could not" not in res.lower() and "error" not in res.lower() and "not " not in res.lower()
                return ok, res or ("WhatsApp message sent" if ok else "WhatsApp send failed")
            if channel == "email":
                if (cc or in_reply_to or attachments) or not self.send_email_fn:
                    conf = self.get_email_cfg_fn() if self.get_email_cfg_fn else get_email_config()
                    return send_email_smtp(
                        target, subject or "Message from Jarvis", body,
                        cfg=conf, cc=cc, in_reply_to=in_reply_to, attachments=attachments,
                    )
                res = str(self.send_email_fn(target, subject or "Message from Jarvis", body) or "")
                low = res.lower()
                ok = ("sent" in low) and ("could not" not in low) and ("not set up" not in low)
                return ok, res or ("Email sent" if ok else "Email send failed")
            return False, f"Unsupported channel: {channel}"
        except Exception as e:
            return False, str(e)

    def process_due(self, now_ts=None):
        """Send all scheduled messages whose send_at <= now_ts. Returns list of processed items."""
        now_val = float(now_ts if now_ts is not None else time.time())
        due_batch = []
        with self._lock:
            items = self._load_items()
            changed = False
            for it in items:
                if it.get("status") == "scheduled" and float(it.get("send_at", 0)) <= now_val:
                    it["status"] = "sending"
                    changed = True
                    due_batch.append(dict(it))
            if changed:
                self._save_items(items)

        results = []
        for it in due_batch:
            ok, msg = self._dispatch_payload(
                it.get("channel", ""),
                it.get("target", ""),
                it.get("body", ""),
                subject=it.get("subject", ""),
            )
            with self._lock:
                items = self._load_items()
                for cur in items:
                    if cur.get("id") == it["id"]:
                        cur["status"] = "sent" if ok else "failed"
                        cur["sent_at"] = time.time() if ok else 0.0
                        cur["error"] = "" if ok else msg
                        results.append(dict(cur))
                        break
                self._save_items(items)

            who = it.get("recipient") or it.get("target")
            ch_label = "WhatsApp" if it.get("channel") == "whatsapp" else "Email"
            self.log_fn(
                f"Scheduler: Sent {ch_label} to {who}." if ok
                else f"Scheduler: Failed {ch_label} to {who} ({msg})."
            )
            if self.on_dispatch:
                try:
                    self.on_dispatch(it, ok, msg)
                except Exception:
                    pass
        return results

    def start_scheduler(self, interval_s=5.0):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        wait_s = max(1.0, float(interval_s))

        def _loop():
            while not self._stop.wait(wait_s):
                try:
                    self.process_due()
                except Exception:
                    pass

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop_scheduler(self):
        self._stop.set()
