"""Offline unit tests for core.messaging_hub and messaging voice security.

Run:  python test_messaging_hub.py
"""
import datetime
from email.message import EmailMessage
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from core.messaging_hub import (
    MessagingHub,
    extract_email_body,
    get_email_config,
    normalize_contacts_dict,
    parse_draft_voice_command,
    parse_schedule_time,
    parse_schedule_voice_command,
    save_env_keys,
    send_email_smtp,
    test_email_protocols,
)
from core.voice_auth import is_sensitive_command


class TestScheduleParser(unittest.TestCase):
    def test_relative_and_iso_times(self):
        base = datetime.datetime(2026, 12, 19, 14, 0, 0).timestamp()
        ts1, err1 = parse_schedule_time("in 15m", now_ts=base)
        self.assertEqual(err1, "")
        self.assertAlmostEqual(ts1 - base, 900.0, places=2)

        ts2, err2 = parse_schedule_time("in 2 hours", now_ts=base)
        self.assertEqual(err2, "")
        self.assertAlmostEqual(ts2 - base, 7200.0, places=2)

        ts3, err3 = parse_schedule_time("2030-05-01 09:30", now_ts=base)
        self.assertEqual(err3, "")
        self.assertEqual(datetime.datetime.fromtimestamp(ts3).strftime("%Y-%m-%d %H:%M"), "2030-05-01 09:30")

    def test_clock_and_tomorrow_times(self):
        base = datetime.datetime(2026, 12, 19, 14, 0, 0).timestamp()
        ts_pm, err_pm = parse_schedule_time("at 6:30 pm", now_ts=base)
        self.assertEqual(err_pm, "")
        self.assertEqual(datetime.datetime.fromtimestamp(ts_pm).strftime("%Y-%m-%d %H:%M"), "2026-12-19 18:30")

        ts_tm, err_tm = parse_schedule_time("tomorrow 9am", now_ts=base)
        self.assertEqual(err_tm, "")
        self.assertEqual(datetime.datetime.fromtimestamp(ts_tm).strftime("%Y-%m-%d %H:%M"), "2026-12-20 09:00")

    def test_invalid_time_fails(self):
        ts, err = parse_schedule_time("whenever")
        self.assertIsNone(ts)
        self.assertTrue(bool(err))


class TestEmailParsingAndReadOnlyFetch(unittest.TestCase):
    def test_extract_email_body_html_fallback(self):
        msg = EmailMessage()
        msg["From"] = "Prof <prof@uni.edu>"
        msg["Subject"] = "Project Deadline"
        msg.add_alternative("<html><body><p>Please submit by <b>Friday</b>.</p></body></html>", subtype="html")
        body = extract_email_body(msg)
        self.assertIn("Please submit by Friday .", body)

    def test_fetch_unread_uses_readonly_and_peek(self):
        raw_msg = EmailMessage()
        raw_msg["From"] = "Alice <alice@example.com>"
        raw_msg["Subject"] = "Meeting Notes"
        raw_msg.set_content("Can we meet at 4 PM?")

        fake_box = MagicMock()
        fake_box.__enter__.return_value = fake_box
        fake_box.search.return_value = ("OK", [b"101"])
        fake_box.fetch.return_value = ("OK", [(b"101 (BODY[] {120})", raw_msg.as_bytes())])

        with patch.dict(os.environ, {"EMAIL_ADDRESS": "me@example.com", "EMAIL_APP_PASSWORD": "secret"}):
            with patch("core.messaging_hub.imaplib.IMAP4_SSL", return_value=fake_box):
                with tempfile.TemporaryDirectory() as tmp:
                    hub = MessagingHub(os.path.join(tmp, "sched.json"))
                    res = hub.fetch_unread_emails(limit=3)

        self.assertTrue(res["ok"])
        self.assertEqual(res["unread_count"], 1)
        self.assertEqual(res["items"][0]["sender"], "Alice")
        self.assertEqual(res["items"][0]["sender_email"], "alice@example.com")
        fake_box.select.assert_called_once_with("INBOX", readonly=True)
        fake_box.fetch.assert_called_once_with(b"101", "(BODY.PEEK[])")


class TestDraftSummarizeAndSchedule(unittest.TestCase):
    def _contacts(self, name):
        db = {
            "ali": {"phone": "+923001234567", "email": "ali@example.com"},
            "sara": {"phone": "+923111112222"},
        }
        k = (name or "").strip().lower()
        return (k, db[k]) if k in db else (None, None)

    def test_draft_reply_email_and_whatsapp(self):
        prompts = []

        def fake_ai(prompt):
            prompts.append(prompt)
            if "email" in prompt.lower():
                return "Subject: Re: Demo\n\nHi Ali,\nConfirmed for 5 PM.\nBest,\nJarvis"
            return "Subject: Ignore\n\nSure Ali, see you at 5 PM!"

        with tempfile.TemporaryDirectory() as tmp:
            hub = MessagingHub(
                os.path.join(tmp, "sched.json"),
                ask_text_fn=fake_ai,
                resolve_contact_fn=self._contacts,
            )
            em = hub.draft_reply(
                incoming_text="Can we do the demo at 5?",
                channel="email",
                contact_name="ali",
                tone="professional",
                subject_hint="Demo",
            )
            self.assertTrue(em["ok"])
            self.assertEqual(em["target"], "ali@example.com")
            self.assertEqual(em["subject"], "Re: Demo")
            self.assertIn("Confirmed for 5 PM.", em["body"])

            wa = hub.draft_reply(
                incoming_text="Coming at 5?",
                channel="whatsapp",
                contact_name="ali",
                tone="short",
            )
            self.assertTrue(wa["ok"])
            self.assertEqual(wa["target"], "+923001234567")
            self.assertEqual(wa["subject"], "")
            self.assertEqual(wa["body"], "Sure Ali, see you at 5 PM!")

    def test_summarize_thread_and_offline_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            hub = MessagingHub(os.path.join(tmp, "sched.json"), ask_text_fn=lambda _p: None)
            res = hub.summarize_thread("Ali: Are we meeting?\nBilal: Yes at 3 PM.")
            self.assertTrue(res["ok"])
            self.assertIn("Ali: Are we meeting?", res["summary"])

            digest = hub.summarize_emails_list(
                [{"sender": "Prof", "subject": "Quiz tomorrow"}], total_count=2
            )
            self.assertIn("2 unread email(s)", digest)
            self.assertIn("Quiz tomorrow", digest)

    def test_schedule_persistence_and_dispatch(self):
        sent_wa = []
        sent_em = []
        dispatched = []

        def fake_wa(phone, text):
            sent_wa.append((phone, text))
            return "WhatsApp message sent"

        def fake_em(to, subj, body):
            sent_em.append((to, subj, body))
            return "Sorry, I could not send the email"

        with tempfile.TemporaryDirectory() as tmp:
            qpath = os.path.join(tmp, "sched.json")
            hub = MessagingHub(
                qpath,
                resolve_contact_fn=self._contacts,
                send_whatsapp_fn=fake_wa,
                send_email_fn=fake_em,
                on_dispatch=lambda it, ok, msg: dispatched.append((it["id"], ok, msg)),
            )

            now = 1_800_000_000.0
            ok1, it1 = hub.schedule_message("whatsapp", "ali", "On my way!", now + 60, now_ts=now)
            self.assertTrue(ok1)
            ok2, it2 = hub.schedule_message("email", "ali", "Report attached", now + 60, subject="Report", now_ts=now)
            self.assertTrue(ok2)
            # Missing email for sara must fail cleanly
            ok_bad, msg_bad = hub.schedule_message("email", "sara", "Hello", now + 60, now_ts=now)
            self.assertFalse(ok_bad)
            self.assertIn("No email address", msg_bad)

            # Reload from disk to verify persistence
            hub2 = MessagingHub(
                qpath,
                resolve_contact_fn=self._contacts,
                send_whatsapp_fn=fake_wa,
                send_email_fn=fake_em,
                on_dispatch=lambda it, ok, msg: dispatched.append((it["id"], ok, msg)),
            )
            self.assertEqual(len(hub2.list_items(status="scheduled")), 2)

            # Not due yet
            self.assertEqual(hub2.process_due(now_ts=now + 10), [])
            # Due now
            processed = hub2.process_due(now_ts=now + 65)
            self.assertEqual(len(processed), 2)
            self.assertEqual(sent_wa, [("+923001234567", "On my way!")])
            self.assertEqual(sent_em, [("ali@example.com", "Report", "Report attached")])
            self.assertEqual(hub2.get_item(it1["id"])["status"], "sent")
            self.assertEqual(hub2.get_item(it2["id"])["status"], "failed")
            # Second tick must not re-send
            self.assertEqual(hub2.process_due(now_ts=now + 120), [])
            self.assertEqual(len(dispatched), 2)

    def test_schedule_commands_are_sensitive(self):
        self.assertTrue(is_sensitive_command("schedule whatsapp to ali in 10 minutes saying hello"))
        self.assertTrue(is_sensitive_command("schedule an email to prof at 9am saying thanks"))

    def test_voice_command_parsers_multiword_and_reversed(self):
        self.assertEqual(
            parse_draft_voice_command("draft whatsapp reply to ali khan saying running late"),
            ("whatsapp", "ali khan", "running late"),
        )
        self.assertEqual(
            parse_draft_voice_command("auto-reply to dr ahmed via email about lab report"),
            ("email", "dr ahmed", "lab report"),
        )
        self.assertEqual(
            parse_schedule_voice_command("schedule whatsapp to ali khan in 10 minutes saying hello"),
            ("whatsapp", "ali khan", "in 10 minutes", "hello"),
        )
        self.assertEqual(
            parse_schedule_voice_command("schedule email to dr ahmed saying please review tomorrow 9am"),
            ("email", "dr ahmed", "tomorrow 9am", "please review"),
        )
        # Bare number inside message body shouldn't be mistaken for a clock time
        self.assertEqual(
            parse_schedule_voice_command("schedule whatsapp to ali saying send 5 files"),
            ("whatsapp", "ali", "", "send 5 files"),
        )

    def test_normalize_contacts_legacy_and_flat(self):
        legacy = {
            "contacts": [{"name": "Ali ", "phone": "0324-4841176"}],
            "email": "ali@example.com",
        }
        norm = normalize_contacts_dict(legacy, norm_phone_fn=lambda p: "+92" + p.lstrip("0").replace("-", ""))
        self.assertEqual(norm, {"ali": {"phone": "+923244841176", "email": "ali@example.com"}})

        flat = {"sara": {"email": "sara@example.com"}, "bad_entry": "ignore_me"}
        self.assertEqual(normalize_contacts_dict(flat), {"sara": {"email": "sara@example.com"}})


class TestSmtpAndImapProtocols(unittest.TestCase):
    def test_get_email_config_and_save_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_p = os.path.join(tmp, ".env")
            with open(env_p, "w", encoding="utf-8") as f:
                f.write("# comment\nGROQ_API_KEY=keep_me\nSMTP_PORT=465\n")
            save_env_keys(env_p, {"SMTP_PORT": "587", "SMTP_SECURITY": "starttls", "IMAP_HOST": "imap.gmail.com"})
            txt = open(env_p, encoding="utf-8").read()
            self.assertIn("# comment", txt)
            self.assertIn("GROQ_API_KEY=keep_me", txt)
            self.assertIn("SMTP_PORT=587", txt)
            self.assertIn("SMTP_SECURITY=starttls", txt)
            self.assertIn("IMAP_HOST=imap.gmail.com", txt)

        with patch.dict(os.environ, {"SMTP_PORT": "587"}, clear=True):
            cfg = get_email_config({"email_address": "u@gmail.com", "email_app_password": "app"})
            self.assertEqual(cfg["smtp_port"], 587)
            self.assertEqual(cfg["smtp_security"], "starttls")
            self.assertEqual(cfg["imap_port"], 993)

    def test_send_email_smtp_ssl_and_starttls_with_attachment(self):
        ssl_srv = MagicMock()
        ssl_srv.__enter__.return_value = ssl_srv
        tls_srv = MagicMock()
        tls_srv.__enter__.return_value = tls_srv

        with tempfile.TemporaryDirectory() as tmp:
            att = os.path.join(tmp, "note.txt")
            with open(att, "w", encoding="utf-8") as f:
                f.write("hello attachment")

            cfg_ssl = {
                "email": "me@gmail.com", "password": "pwd", "from_name": "Ali",
                "smtp_host": "smtp.gmail.com", "smtp_port": 465, "smtp_security": "ssl",
            }
            with patch("core.messaging_hub.smtplib.SMTP_SSL", return_value=ssl_srv):
                ok, msg = send_email_smtp(
                    "to@example.com", "Subj", "Body", cfg=cfg_ssl,
                    cc="cc@example.com", in_reply_to="<id1@mail>", attachments=[att],
                )
            self.assertTrue(ok)
            self.assertIn("465", msg)
            ssl_srv.login.assert_called_once_with("me@gmail.com", "pwd")
            sent_msg = ssl_srv.send_message.call_args[0][0]
            self.assertEqual(sent_msg["In-Reply-To"], "<id1@mail>")
            self.assertEqual(sent_msg["Cc"], "cc@example.com")
            self.assertEqual(len(list(sent_msg.iter_attachments())), 1)

            cfg_tls = dict(cfg_ssl, smtp_port=587, smtp_security="starttls")
            with patch("core.messaging_hub.smtplib.SMTP", return_value=tls_srv):
                ok_t, msg_t = send_email_smtp("to@example.com", "Subj", "Body", cfg=cfg_tls)
            self.assertTrue(ok_t)
            tls_srv.starttls.assert_called_once()
            tls_srv.login.assert_called_once_with("me@gmail.com", "pwd")

    def test_protocol_diagnostics_and_search_mark_read(self):
        smtp_srv = MagicMock()
        smtp_srv.__enter__.return_value = smtp_srv
        imap_box = MagicMock()
        imap_box.__enter__.return_value = imap_box
        imap_box.search.side_effect = [("OK", [b"1 2"]), ("OK", [b"1 2 3 4"])]

        cfg = {
            "email": "me@gmail.com", "password": "pwd", "from_name": "",
            "smtp_host": "smtp.gmail.com", "smtp_port": 465, "smtp_security": "ssl",
            "imap_host": "imap.gmail.com", "imap_port": 993, "imap_folder": "INBOX",
        }
        with patch("core.messaging_hub.smtplib.SMTP_SSL", return_value=smtp_srv):
            with patch("core.messaging_hub.imaplib.IMAP4_SSL", return_value=imap_box):
                res = test_email_protocols(cfg)
        self.assertTrue(res["ok"])
        self.assertIn("SMTP OK", res["smtp_msg"])
        self.assertIn("2 unread / 4 total", res["imap_msg"])

        # Mark read uses writable select + store \\Seen
        mark_box = MagicMock()
        mark_box.__enter__.return_value = mark_box
        with tempfile.TemporaryDirectory() as tmp:
            hub = MessagingHub(os.path.join(tmp, "s.json"), get_email_cfg_fn=lambda: cfg)
            with patch("core.messaging_hub.imaplib.IMAP4_SSL", return_value=mark_box):
                ok_m, _ = hub.mark_email_read("42", read=True)
        self.assertTrue(ok_m)
        mark_box.select.assert_called_once_with("INBOX", readonly=False)
        mark_box.store.assert_called_once_with(b"42", "+FLAGS", "\\Seen")


if __name__ == "__main__":
    unittest.main(verbosity=2)
