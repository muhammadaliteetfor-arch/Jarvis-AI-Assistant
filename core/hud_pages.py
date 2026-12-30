"""Interactive HUD dashboard pages for AI Core & Memory, AI Voice & Messaging, and Settings & Vault."""
import datetime
import os
import re
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox
from core.hud_theme import FONT_DISPLAY, FONT_MONO, FONT_UI, px_font


def _streak(dates):
    if not dates:
        return 0
    s = set(dates)
    d = datetime.date.today()
    if d.isoformat() not in s:
        d -= datetime.timedelta(days=1)
    cnt = 0
    while d.isoformat() in s:
        cnt += 1
        d -= datetime.timedelta(days=1)
    return cnt


_CAT_MAP = {
    "food": ("lunch", "dinner", "breakfast", "food", "snack", "tea", "coffee", "pizza", "burger", "grocery", "groceries"),
    "transport": ("uber", "careem", "indrive", "bus", "petrol", "fuel", "taxi", "ride", "transport", "ticket"),
    "bills": ("bill", "electricity", "gas", "water", "internet", "wifi", "rent", "recharge", "mobile"),
    "study": ("book", "books", "course", "tuition", "notebook", "stationery", "exam", "fee"),
    "shopping": ("clothes", "shoes", "amazon", "daraz", "shopping", "gadget", "phone"),
}


def _category_for(note):
    low = (note or "").lower()
    for cat, kws in _CAT_MAP.items():
        if any(k in low for k in kws):
            return cat
    return "other"


def _fmt_num(n):
    val = float(n)
    return str(int(val)) if val.is_integer() else f"{val:.2f}"


class HudDashboard:
    """Builds and manages the Mark 85 styled center pages for AI Core, AI Voice, and Settings."""

    TAB_NAMES = ["Command Center", "AI Core", "AI Voice", "Settings", "Memory", "Conversations", "Productivity & Vault"]

    def __init__(self, root, ctx):
        self.root = root
        self.ctx = ctx
        self.active_tab = "Command Center"
        self.pages = {}
        self._theme_hooks = []
        self._ollama_info = {"checked": False, "available": False, "model": None}
        self._alert_files = []
        self._alert_img_ref = None
        self._fact_indices = []

        self._core_sub_frames = {}
        self._core_sub_btns = {}
        self._core_active = "Subsystems & LLM"

        self._voice_sub_frames = {}
        self._voice_sub_btns = {}
        self._voice_active = "Voice & Biometrics"

        self._settings_sub_frames = {}
        self._settings_sub_btns = {}
        self._settings_active = "System & Security"

        self._msg_channel_btns = {}
        self._msg_channel = "whatsapp"
        self._msg_tone = "professional"
        self._unread_mail_items = []
        self._msg_queue_items = []
        self._msg_reply_to_id = ""
        self._msg_selected_imap_id = ""
        self._msg_attachments = []

        pal = self._pal()
        self.host = tk.Frame(root, bg=pal["panel"], highlightbackground=pal["cyan"], highlightthickness=1)

        self._build_ai_core_page()
        self._build_ai_voice_page()
        self._build_settings_page()
        self.apply_theme(pal)

    # ---------------- theme helpers ----------------
    def _pal(self):
        return self.ctx["theme"]()

    def _reg(self, widget, role):
        self._theme_hooks.append((widget, role))
        return widget

    def _card(self, parent, title=None):
        pal = self._pal()
        f = self._reg(
            tk.Frame(parent, bg=pal["card"], highlightbackground=pal["edge"], highlightthickness=1),
            "card_edge",
        )
        if title:
            hdr = self._reg(tk.Frame(f, bg=pal["card"]), "card")
            hdr.pack(fill="x", padx=10, pady=(7, 4))
            self._reg(
                tk.Label(hdr, text=title, bg=pal["card"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 11, "bold"), anchor="w"),
                "card_cyan",
            ).pack(side="left")
            self._reg(tk.Frame(f, bg=pal["edge"], height=1), "edge_line").pack(fill="x", padx=10, pady=(0, 6))
        return f

    def _btn(self, parent, text, cmd, accent=False, danger=False, padx=10, pady=4):
        pal = self._pal()
        if accent:
            bg, fg, role = pal["blue_top"], "#ffffff", "btn_accent"
        elif danger:
            bg, fg, role = pal["red_deep"], "#ffd6dc", "btn_danger"
        else:
            bg, fg, role = pal["panel_alt"], pal["text"], "btn"
        b = tk.Button(
            parent, text=text, command=cmd, bg=bg, fg=fg,
            activebackground=pal["cyan"], activeforeground="#03101f",
            relief="flat", bd=0, highlightbackground=pal["edge"], highlightthickness=1,
            font=px_font(FONT_DISPLAY, 10, "bold"), padx=padx, pady=pady, cursor="hand2",
        )
        return self._reg(b, role)

    def _entry(self, parent, width=None):
        pal = self._pal()
        kw = dict(
            bg=pal["entry"], fg=pal["text_hi"], insertbackground=pal["cyan"],
            relief="flat", bd=0, highlightbackground=pal["edge"], highlightthickness=1,
            font=px_font(FONT_UI, 10),
        )
        if width is not None:
            kw["width"] = width
        return self._reg(tk.Entry(parent, **kw), "entry")

    def _listbox(self, parent, height=8):
        pal = self._pal()
        lb = tk.Listbox(
            parent, height=height, bg=pal["entry"], fg=pal["text"],
            selectbackground=pal["blue_top"], selectforeground="#ffffff",
            relief="flat", bd=0, highlightthickness=1, highlightbackground=pal["edge"],
            font=px_font(FONT_UI, 10), activestyle="none",
        )
        return self._reg(lb, "listbox")

    def _textbox(self, parent, height=8):
        pal = self._pal()
        tb = tk.Text(
            parent, height=height, state="disabled", wrap="word",
            bg=pal["entry"], fg=pal["text"], bd=0,
            highlightthickness=1, highlightbackground=pal["edge"],
            font=px_font(FONT_UI, 10), padx=8, pady=6,
        )
        return self._reg(tb, "textbox")

    def _editor(self, parent, height=5):
        pal = self._pal()
        tb = tk.Text(
            parent, height=height, wrap="word",
            bg=pal["entry"], fg=pal["text_hi"], insertbackground=pal["cyan"], bd=0,
            highlightthickness=1, highlightbackground=pal["edge"],
            font=px_font(FONT_UI, 10), padx=7, pady=5,
        )
        return self._reg(tb, "editor")

    def apply_theme(self, pal):
        try:
            self.host.configure(bg=pal["panel"], highlightbackground=pal["cyan"])
        except Exception:
            pass
        for w, role in self._theme_hooks:
            try:
                if role == "bg":
                    w.configure(bg=pal["bg"])
                elif role == "panel":
                    w.configure(bg=pal["panel"])
                elif role == "card":
                    w.configure(bg=pal["card"])
                elif role == "panel_edge":
                    w.configure(bg=pal["panel"], highlightbackground=pal["edge"])
                elif role == "card_edge":
                    w.configure(bg=pal["card"], highlightbackground=pal["edge"])
                elif role == "edge_line":
                    w.configure(bg=pal["edge"])
                elif role in ("panel_cyan", "card_cyan"):
                    bg_k = "card" if role.startswith("card") else "panel"
                    w.configure(bg=pal[bg_k], fg=pal["cyan_bright"])
                elif role in ("panel_text", "card_text"):
                    bg_k = "card" if role.startswith("card") else "panel"
                    w.configure(bg=pal[bg_k], fg=pal["text"])
                elif role in ("panel_dim", "card_dim"):
                    bg_k = "card" if role.startswith("card") else "panel"
                    w.configure(bg=pal[bg_k], fg=pal["dim"])
                elif role == "bg_text":
                    w.configure(bg=pal["entry"], fg=pal["text"])
                elif role == "entry":
                    w.configure(bg=pal["entry"], fg=pal["text_hi"], insertbackground=pal["cyan"], highlightbackground=pal["edge"])
                elif role == "listbox":
                    w.configure(bg=pal["entry"], fg=pal["text"], selectbackground=pal["blue_top"], selectforeground="#ffffff", highlightbackground=pal["edge"])
                elif role == "textbox":
                    w.configure(bg=pal["entry"], fg=pal["text"], highlightbackground=pal["edge"])
                elif role == "editor":
                    w.configure(bg=pal["entry"], fg=pal["text_hi"], insertbackground=pal["cyan"], highlightbackground=pal["edge"])
                elif role == "btn":
                    w.configure(bg=pal["panel_alt"], fg=pal["text"], highlightbackground=pal["edge"], activebackground=pal["cyan"], activeforeground="#03101f")
                elif role == "btn_accent":
                    w.configure(bg=pal["blue_top"], fg="#ffffff", highlightbackground=pal["cyan"], activebackground=pal["cyan"], activeforeground="#03101f")
                elif role == "btn_danger":
                    w.configure(bg=pal["red_deep"], fg="#ffd6dc", highlightbackground=pal["red"], activebackground=pal["red_bright"], activeforeground="#ffffff")
            except Exception:
                pass
        self._style_subtabs(self._core_sub_btns, self._core_active)
        self._style_subtabs(self._voice_sub_btns, self._voice_active)
        self._style_subtabs(self._settings_sub_btns, self._settings_active)
        self._style_subtabs(self._msg_channel_btns, self._msg_channel)

    def _style_subtabs(self, btn_map, active_name):
        pal = self._pal()
        for name, b in btn_map.items():
            try:
                if name == active_name:
                    b.configure(bg=pal["blue_top"], fg="#ffffff", highlightbackground=pal["cyan"])
                else:
                    b.configure(bg=pal["entry"], fg=pal["dim"], highlightbackground=pal["edge_dim"])
            except Exception:
                pass

    # ---------------- tab routing ----------------
    def hide(self):
        for frame in self.pages.values():
            frame.pack_forget()

    def show(self, name):
        if name not in self.TAB_NAMES:
            name = "Command Center"
        self.active_tab = name
        if name == "Command Center":
            self.hide()
            return None

        target_page = name
        if name == "Memory":
            target_page = "AI Core"
            if self._core_active == "Subsystems & LLM":
                self._switch_core_sub("Facts & Memory", refresh=False)
        elif name == "Conversations":
            target_page = "AI Voice"
            self._switch_voice_sub("Chat History", refresh=False)
        elif name == "Productivity & Vault":
            target_page = "Settings"
            if self._settings_active == "System & Security":
                self._switch_settings_sub("Tasks & Habits", refresh=False)

        for key, frame in self.pages.items():
            if key == target_page:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()

        self.refresh(name)
        return self.host

    def show_security_alerts(self):
        self.show("Settings")
        self._switch_settings_sub("Security Alerts")

    def show_smart_messaging(self):
        self.show("AI Voice")
        self._switch_voice_sub("Smart Messaging")

    def show_schedule_page(self):
        self.show("Settings")
        self._switch_settings_sub("Schedule & Focus")

    def show_tasks_page(self):
        self.show("Settings")
        self._switch_settings_sub("Tasks & Habits")

    def refresh_active(self):
        if self.active_tab != "Command Center":
            self.refresh(self.active_tab)

    def refresh(self, name=None):
        target = name or self.active_tab
        if target in ("AI Core", "Memory"):
            self._refresh_core_page()
        elif target in ("AI Voice", "Conversations"):
            self._refresh_voice_page()
        elif target in ("Settings", "Productivity & Vault"):
            self._refresh_settings_page()

    # =========================================================================
    # PAGE 1: AI CORE & MEMORY
    # =========================================================================
    def _build_ai_core_page(self):
        pal = self._pal()
        page = self._reg(tk.Frame(self.host, bg=pal["panel"]), "panel")
        self.pages["AI Core"] = page

        hdr = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        hdr.pack(fill="x", padx=12, pady=(10, 6))
        self._reg(tk.Label(hdr, text="AI CORE  //  ENGINE, MEMORY & RAG", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 14, "bold")), "panel_cyan").pack(side="left")

        sub_bar = self._reg(tk.Frame(hdr, bg=pal["panel"]), "panel")
        sub_bar.pack(side="right")
        for sname in ("Subsystems & LLM", "Facts & Memory", "Audit Logs", "RAG Documents", "Contacts", "Clipboard & Screen"):
            b = self._btn(sub_bar, sname, lambda n=sname: self._switch_core_sub(n), padx=8, pady=3)
            b.pack(side="left", padx=(4, 0))
            self._core_sub_btns[sname] = b

        self._reg(tk.Frame(page, bg=pal["edge"], height=1), "edge_line").pack(fill="x", padx=12, pady=(0, 8))
        body = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        body.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        self._build_sub_ai_subsystems(body)
        self._build_sub_facts(body)
        self._build_sub_audit_logs(body)
        self._build_sub_rag(body)
        self._build_sub_contacts(body)
        self._build_sub_clipboard(body)
        self._switch_core_sub("Subsystems & LLM", refresh=False)

    def _switch_core_sub(self, name, refresh=True):
        self._core_active = name
        for k, f in self._core_sub_frames.items():
            if k == name:
                f.pack(fill="both", expand=True)
            else:
                f.pack_forget()
        self._style_subtabs(self._core_sub_btns, name)
        if refresh:
            self._refresh_core_page()

    def _refresh_core_page(self):
        s = self._core_active
        if s == "Subsystems & LLM":
            self._refresh_ai_core()
        elif s == "Facts & Memory":
            self._refresh_facts_list()
            self._refresh_habits_corrections_ui()
            self._load_project_note_ui()
            habits = self.ctx["memory"].get("habits", {})
            top = sorted(habits.items(), key=lambda kv: kv[1], reverse=True)[:4]
            h_txt = ", ".join(f"{k} ({v}x)" for k, v in top) if top else "none yet"
            self.mem_habits_lbl.config(text=f"Frequent commands: {h_txt}")
        elif s == "Audit Logs":
            self._refresh_audit_logs()
        elif s == "RAG Documents":
            self._refresh_rag_info()
        elif s == "Contacts":
            self._refresh_contacts()
        elif s == "Clipboard & Screen":
            self._refresh_clipboard_ui()

    def _build_sub_ai_subsystems(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._core_sub_frames["Subsystems & LLM"] = f

        grid_box = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        grid_box.pack(fill="both", expand=True)
        grid_box.columnconfigure(0, weight=1)
        grid_box.columnconfigure(1, weight=1)
        grid_box.rowconfigure(1, weight=1)

        c_llm = self._card(grid_box, "LLM ENGINE & OFFLINE FALLBACK")
        c_llm.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 8))
        self.ai_cloud_lbl = self._reg(tk.Label(c_llm, text="", bg=pal["card"], fg=pal["text"], font=px_font(FONT_MONO, 10), justify="left", anchor="w"), "card_text")
        self.ai_cloud_lbl.pack(fill="x", padx=10, pady=(0, 4))
        self.ai_off_lbl = self._reg(tk.Label(c_llm, text="Offline Ollama: checking...", bg=pal["card"], fg=pal["dim"], font=px_font(FONT_MONO, 10), justify="left", anchor="w"), "card_dim")
        self.ai_off_lbl.pack(fill="x", padx=10, pady=(0, 8))
        llm_btns = self._reg(tk.Frame(c_llm, bg=pal["card"]), "card")
        llm_btns.pack(fill="x", padx=10, pady=(0, 10))
        self._btn(llm_btns, "Test Groq", self.ctx["test_llm"], accent=True, padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(llm_btns, "Check Ollama", self._probe_ollama, padx=9, pady=4).pack(side="left", padx=(0, 6))
        self.ai_tier_btn = self._btn(llm_btns, "Tier: AUTO", self._cycle_model_tier_ui, padx=9, pady=4)
        self.ai_tier_btn.pack(side="left", padx=(0, 6))
        self._btn(llm_btns, "↻ Refresh", lambda: self._refresh_ai_core(check_ollama=True), padx=9, pady=4).pack(side="left")

        c_sec = self._card(grid_box, "RUNTIME DIAGNOSTICS & BRIDGES")
        c_sec.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 8))
        self.ai_sec_lbl = self._reg(tk.Label(c_sec, text="", bg=pal["card"], fg=pal["text"], font=px_font(FONT_MONO, 10), justify="left", anchor="w"), "card_text")
        self.ai_sec_lbl.pack(fill="x", padx=10, pady=(0, 8))
        sec_btns = self._reg(tk.Frame(c_sec, bg=pal["card"]), "card")
        sec_btns.pack(fill="x", padx=10, pady=(0, 10))
        self.ai_proactive_btn = self._btn(sec_btns, "Proactive: ON", self._toggle_proactive, padx=8, pady=4)
        self.ai_proactive_btn.pack(side="left", padx=(0, 6))
        self._btn(sec_btns, "Reload MCP", self._reload_mcp, padx=8, pady=4).pack(side="left", padx=(0, 6))
        self._btn(sec_btns, "MCP Health", self._check_mcp_health, padx=8, pady=4).pack(side="left", padx=(0, 6))
        self._btn(sec_btns, "📱 Phone QR", self._open_phone_qr, accent=True, padx=8, pady=4).pack(side="left", padx=(0, 6))
        self.ai_tg_btn = self._btn(sec_btns, "✈ Telegram", self._open_telegram, padx=8, pady=4)
        self.ai_tg_btn.pack(side="left")

        c_feat = self._card(grid_box, "LOADED FEATURE PLUGINS")
        c_feat.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        self.ai_feat_box = self._textbox(c_feat, height=12)
        self.ai_feat_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))

        c_sub = self._card(grid_box, "AGENTS, MCP & WATCHERS")
        c_sub.grid(row=1, column=1, sticky="nsew", padx=(6, 0))
        self.ai_sub_box = self._textbox(c_sub, height=12)
        self.ai_sub_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _probe_ollama(self):
        self.ai_off_lbl.config(text="Offline Ollama: checking...")

        def _run():
            st = self.ctx["offline_llm"].status()
            self._ollama_info = {"checked": True, "available": st.get("available"), "model": st.get("model")}
            try:
                self.root.after(0, self._render_ollama)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _render_ollama(self):
        if not self._ollama_info["checked"]:
            return
        if self._ollama_info["available"]:
            self.ai_off_lbl.config(text=f"Offline Ollama: Ready ({self._ollama_info['model']})", fg=self._pal()["green"])
        else:
            self.ai_off_lbl.config(text="Offline Ollama: Not running (127.0.0.1:11434)", fg=self._pal()["dim"])

    def _toggle_proactive(self):
        st = self.ctx["get_state"]()
        pro = st["proactive"]
        pro.enabled = not pro.enabled
        self.ctx["log"](f"Jarvis: Proactive watcher {'enabled' if pro.enabled else 'paused'}.")
        self._refresh_ai_core()

    def _open_phone_qr(self):
        fn = self.ctx.get("show_phone_qr")
        if fn:
            fn()

    def _open_telegram(self):
        fn = self.ctx.get("open_telegram")
        if fn:
            fn()

    def _reload_mcp(self):
        def _run():
            loaded = self.ctx["get_state"]()["mcp_mgr"].load()
            self.ctx["log"]("MCP servers reloaded: " + (", ".join(loaded) if loaded else "none configured"))
            try:
                self.root.after(0, self._refresh_ai_core)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _check_mcp_health(self):
        def _run():
            fn = self.ctx.get("mcp_health_check")
            res = fn() if callable(fn) else self.ctx["get_state"]()["mcp_mgr"].health_check(reconnect=True)
            parts = [f"{k}: {'OK' if v.get('ok') else v.get('status')} ({v.get('tools', 0)} tools)" for k, v in (res or {}).items()]
            self.ctx["log"]("MCP Health: " + (", ".join(parts) if parts else "no servers configured"))
            try:
                self.root.after(0, self._refresh_ai_core)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _cycle_model_tier_ui(self):
        fn = self.ctx.get("cycle_model_tier")
        if fn:
            fn()
        self._refresh_ai_core()

    def _refresh_ai_core(self, check_ollama=False):
        st = self.ctx["get_state"]()
        ai_s = st["ai_stats"]
        ok_txt = "Ready" if ai_s["ok"] is None else ("Connected" if ai_s["ok"] else "Error/Offline")
        lat = "--" if ai_s["last"] is None else f"{ai_s['last']:.2f}s"
        mr = self.ctx.get("model_router")
        if mr:
            rsum = mr.summary()
            last_d = rsum.get("last") or {}
            tiers = rsum.get("tiers") or {}
            tier_line = " | ".join(
                f"{tk_k}:{tiers[tk_k]['calls']}({tiers[tk_k]['avg_ms']}ms)"
                for tk_k in ("fast", "reasoning", "vision", "local")
                if tk_k in tiers
            )
            self.ai_cloud_lbl.config(
                text=f"Route: {last_d.get('route', 'cloud').upper()} ({last_d.get('model', st['model'])})\n"
                     f"Status: {ok_txt} | Latency: {lat} | Calls: {ai_s['calls']}\n"
                     f"Tiers: {tier_line}"
            )
            if hasattr(self, "ai_tier_btn"):
                self.ai_tier_btn.config(text=f"Tier: {rsum.get('mode', 'auto').upper()}")
        else:
            self.ai_cloud_lbl.config(text=f"Cloud: Groq ({st['model']})\nStatus: {ok_txt}  |  Latency: {lat}  |  Calls: {ai_s['calls']}")
        if not self._ollama_info["checked"] or check_ollama:
            self._probe_ollama()
        else:
            self._render_ollama()

        has_face = bool(st.get("face_enrolled"))
        sess = st.get("biometric_session")
        sess_st = sess.status() if sess is not None else {"unlocked": False, "remaining_ttl_s": 0.0}
        sess_txt = f"Active ({int(sess_st['remaining_ttl_s'])}s)" if sess_st.get("unlocked") else "Locked"
        v_samples = int(st.get("voice_samples", 0))
        v_mode = st["settings"].get("voice_auth_mode", "sensitive" if v_samples > 0 else "off")
        if v_samples <= 0:
            v_mode = "off"
        v_txt = f"Ready ({v_samples} samples, {v_mode.upper()})" if v_samples > 0 else "Not enrolled"
        b_label = "ONNX Ready" if (st.get("face_ready") and has_face) else ("Models Verified (Not Enrolled)" if st.get("face_ready") else "Integrity Fail (Closed)")
        self.ai_sec_lbl.config(
            text=(
                f"Voice: {'Online' if st['running'] else 'Standby'} ({st['voice']})\n"
                f"Language: {st['lang']['mode']}  |  Friend: {'ON' if st['friend_mode']['on'] else 'OFF'}\n"
                f"Biometric Lock: {b_label} | Session: {sess_txt}\n"
                f"Voice Guard: {v_txt}"
            )
        )
        pro = st["proactive"]
        self.ai_proactive_btn.config(text=f"Proactive: {'ON' if pro.enabled else 'OFF'}")
        tg_on = bool(st.get("telegram_running", False))
        tg_name = st.get("telegram_user") or ""
        self.ai_tg_btn.config(text=f"✈ TG: {('@' + tg_name) if (tg_on and tg_name) else ('ON' if tg_on else 'OFF')}")

        feats = st["loaded_features"]
        self.ai_feat_box.configure(state="normal")
        self.ai_feat_box.delete("1.0", tk.END)
        if not feats:
            self.ai_feat_box.insert(tk.END, "No feature modules loaded.\n")
        else:
            for fname, mod in sorted(feats.items()):
                helps = getattr(mod, "HELP", []) or []
                sample = f" -> '{helps[0]}'" if helps else ""
                self.ai_feat_box.insert(tk.END, f"• {fname}{sample}\n")
        self.ai_feat_box.configure(state="disabled")

        now = time.time()
        mcp = st["mcp_mgr"]
        pres_on = bool(st["settings"].get("presence_guard", True))
        walk_s = int(st["settings"].get("walkaway_seconds", 45))
        surf_on = bool(st["settings"].get("surfer_autolock", False))
        self.ai_sub_box.configure(state="normal")
        self.ai_sub_box.delete("1.0", tk.END)
        self.ai_sub_box.insert(tk.END, "Active Agents:\n")
        for n in st["agent_names"]:
            on = st["running"] if n == "Voice Agent" else (True if n == "System Agent" else st["agent_state"].get(n, 0.0) > now)
            self.ai_sub_box.insert(tk.END, f"  {'●' if on else '○'} {n} ({'Active' if on else 'Standby'})\n")
        self.ai_sub_box.insert(tk.END, f"\nMCP Servers ({len(mcp.servers)}):\n")
        if mcp.servers:
            for sname, srv in mcp.servers.items():
                self.ai_sub_box.insert(tk.END, f"  • {sname}: {len(getattr(srv, 'tools', []))} tools\n")
        else:
            self.ai_sub_box.insert(tk.END, "  (none in mcp_servers.json)\n")
        self.ai_sub_box.insert(tk.END, f"\nWatchers ({len(pro.watchers)} custom):\n")
        if pro.watchers:
            for w in pro.watchers:
                self.ai_sub_box.insert(tk.END, f"  • {w.get('label', 'Watcher')} ({int(w.get('interval', 60)//60)}m)\n")
        else:
            self.ai_sub_box.insert(tk.END, "  • 90m break + 15m urgent email built-in\n")
        self.ai_sub_box.insert(tk.END, f"\nPresence Guard: {'ON' if pres_on else 'OFF'} (Walk-Away {walk_s}s | Surfer {'ON' if surf_on else 'OFF'})\n")
        self.ai_sub_box.configure(state="disabled")

    # -- Sub: Facts & Memory (Editable Facts, Habits, Corrections & Per-Project Notes) --
    def _build_sub_facts(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._core_sub_frames["Facts & Memory"] = f
        self._hc_entries = []

        split = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        split.pack(fill="both", expand=True)
        split.columnconfigure(0, weight=3)
        split.columnconfigure(1, weight=2)
        split.rowconfigure(0, weight=1)

        left = self._reg(tk.Frame(split, bg=pal["panel"]), "panel")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        srow = self._reg(tk.Frame(left, bg=pal["panel"]), "panel")
        srow.pack(fill="x", pady=(0, 5))
        self._reg(tk.Label(srow, text="Filter:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 6))
        self.mem_filter_ent = self._entry(srow)
        self.mem_filter_ent.pack(side="left", fill="x", expand=True, ipady=3)
        self.mem_filter_ent.bind("<KeyRelease>", lambda e: self._refresh_facts_list())
        self._btn(srow, "Deduplicate", self._dedup_memory_ui, accent=True, padx=8, pady=3).pack(side="left", padx=(6, 0))
        self._btn(srow, "Delete", self._delete_selected_fact, danger=True, padx=8, pady=3).pack(side="left", padx=(4, 0))

        self.mem_facts_lb = self._listbox(left, height=9)
        self.mem_facts_lb.pack(fill="both", expand=True, pady=(0, 5))
        self.mem_facts_lb.bind("<<ListboxSelect>>", lambda e: self._load_fact_to_editor())

        arow = self._reg(tk.Frame(left, bg=pal["panel"]), "panel")
        arow.pack(fill="x", pady=(0, 5))
        self.mem_add_ent = self._entry(arow)
        self.mem_add_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.mem_add_ent.bind("<Return>", lambda e: self._add_fact_ui())
        self._btn(arow, "+ Add", self._add_fact_ui, accent=True, padx=8, pady=4).pack(side="left", padx=(5, 0))
        self._btn(arow, "Update", self._update_selected_fact_ui, padx=8, pady=4).pack(side="left", padx=(4, 0))

        self._reg(tk.Label(left, text="Habits & Corrections (select to edit/delete):", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(anchor="w")
        self.hc_lb = self._listbox(left, height=4)
        self.hc_lb.pack(fill="x", pady=(2, 4))
        self.hc_lb.bind("<<ListboxSelect>>", lambda e: self._load_hc_to_editor())

        hc_row = self._reg(tk.Frame(left, bg=pal["panel"]), "panel")
        hc_row.pack(fill="x", pady=(0, 4))
        self.hc_edit_ent = self._entry(hc_row)
        self.hc_edit_ent.pack(side="left", fill="x", expand=True, ipady=3)
        self._btn(hc_row, "Save Item", self._save_hc_ui, padx=8, pady=3).pack(side="left", padx=(4, 0))
        self._btn(hc_row, "Del Item", self._delete_hc_ui, danger=True, padx=8, pady=3).pack(side="left", padx=(4, 0))

        self.mem_habits_lbl = self._reg(tk.Label(left, text="", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9), anchor="w"), "panel_dim")
        self.mem_habits_lbl.pack(fill="x")

        # Right: Per-Project Structured Markdown Notes
        right = self._card(split, "PROJECT MARKDOWN NOTES")
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        prow = self._reg(tk.Frame(right, bg=pal["card"]), "card")
        prow.pack(fill="x", padx=10, pady=(0, 6))
        self._reg(tk.Label(prow, text="Project:", bg=pal["card"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "card_dim").pack(side="left", padx=(0, 4))
        self.proj_note_name_ent = self._entry(prow)
        self.proj_note_name_ent.pack(side="left", fill="x", expand=True, ipady=3)
        self.proj_note_name_ent.insert(0, os.path.basename(self.ctx["base_dir"]))
        self._btn(prow, "Load", self._load_project_note_ui, padx=7, pady=3).pack(side="left", padx=(4, 0))
        self._btn(prow, "Save", self._save_project_note_ui, accent=True, padx=7, pady=3).pack(side="left", padx=(4, 0))

        self.proj_note_txt = self._editor(right, height=14)
        self.proj_note_txt.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _refresh_facts_list(self):
        mem = self.ctx["memory"]
        q = self.mem_filter_ent.get().strip().lower()
        sem = mem.get("semantic", [])
        self._fact_indices = []
        self.mem_facts_lb.delete(0, tk.END)
        if sem:
            for idx in range(len(sem) - 1, -1, -1):
                it = sem[idx]
                txt = str(it.get("text", "")).strip()
                dt = it.get("date", "")
                line = f"[{dt}] {txt}" if dt else txt
                if q and q not in line.lower():
                    continue
                self._fact_indices.append(("sem", idx, txt))
                self.mem_facts_lb.insert(tk.END, "  " + line)
        else:
            facts = mem.get("facts", [])
            for idx in range(len(facts) - 1, -1, -1):
                txt = str(facts[idx]).strip()
                if q and q not in txt.lower():
                    continue
                self._fact_indices.append(("fact", idx, txt))
                self.mem_facts_lb.insert(tk.END, "  " + txt)

    def _load_fact_to_editor(self):
        sel = self.mem_facts_lb.curselection()
        if not sel or sel[0] >= len(self._fact_indices):
            return
        _, _, txt = self._fact_indices[sel[0]]
        self.mem_add_ent.delete(0, tk.END)
        self.mem_add_ent.insert(0, txt)

    def _update_selected_fact_ui(self):
        sel = self.mem_facts_lb.curselection()
        new_txt = self.mem_add_ent.get().strip()
        if not sel or sel[0] >= len(self._fact_indices) or not new_txt:
            return
        _, idx, _ = self._fact_indices[sel[0]]
        ok, msg = self.ctx["sem_mem"].update_fact(idx, new_txt)
        if ok:
            self.ctx["log"]("Memory: " + msg)
            self.ctx["refresh_info"]()
            self._refresh_facts_list()

    def _dedup_memory_ui(self):
        stats = self.ctx["sem_mem"].cleanup_duplicates(
            undo_mgr=self.ctx.get("undo_mgr"),
            memory_file_path=self.ctx.get("memory_file"),
        )
        self.ctx["log"](
            f"Memory cleaned: facts {stats['facts_before']}->{stats['facts_after']}, "
            f"habits {stats['habits_before']}->{stats['habits_after']}."
        )
        self._refresh_facts_list()
        self._refresh_habits_corrections_ui()
        self.ctx["refresh_info"]()

    def _refresh_habits_corrections_ui(self):
        if not hasattr(self, "hc_lb"):
            return
        mem = self.ctx["memory"]
        self._hc_entries = []
        self.hc_lb.delete(0, tk.END)
        for idx, c in enumerate(mem.get("corrections", [])):
            self._hc_entries.append(("corr", idx, c))
            self.hc_lb.insert(tk.END, f"  [FIX] {c.get('wrong', '')} => {c.get('right', '')}")
        for k, cnt in sorted((mem.get("habits") or {}).items(), key=lambda kv: kv[1], reverse=True):
            self._hc_entries.append(("habit", k, cnt))
            self.hc_lb.insert(tk.END, f"  [HABIT {cnt}x] {k}")

    def _load_hc_to_editor(self):
        sel = self.hc_lb.curselection()
        if not sel or sel[0] >= len(self._hc_entries):
            return
        kind, key_or_idx, val = self._hc_entries[sel[0]]
        self.hc_edit_ent.delete(0, tk.END)
        if kind == "habit":
            self.hc_edit_ent.insert(0, str(key_or_idx))
        else:
            self.hc_edit_ent.insert(0, f"{val.get('wrong', '')} => {val.get('right', '')}")

    def _save_hc_ui(self):
        sel = self.hc_lb.curselection()
        raw = self.hc_edit_ent.get().strip()
        if not sel or sel[0] >= len(self._hc_entries) or not raw:
            return
        kind, key_or_idx, _ = self._hc_entries[sel[0]]
        sm = self.ctx["sem_mem"]
        if kind == "habit":
            sm.update_habit(key_or_idx, raw)
        elif "=>" in raw:
            wrong, right = raw.split("=>", 1)
            sm.update_correction(key_or_idx, wrong, right)
        self._refresh_habits_corrections_ui()

    def _delete_hc_ui(self):
        sel = self.hc_lb.curselection()
        if not sel or sel[0] >= len(self._hc_entries):
            return
        kind, key_or_idx, _ = self._hc_entries[sel[0]]
        sm = self.ctx["sem_mem"]
        if kind == "habit":
            sm.delete_habit(key_or_idx)
        else:
            sm.delete_correction(key_or_idx)
        self.hc_edit_ent.delete(0, tk.END)
        self._refresh_habits_corrections_ui()

    def _load_project_note_ui(self):
        pn = self.ctx.get("project_notes")
        if not pn or not hasattr(self, "proj_note_txt"):
            return
        name = self.proj_note_name_ent.get().strip() or os.path.basename(self.ctx["base_dir"])
        txt = pn.load(name)
        self.proj_note_txt.delete("1.0", tk.END)
        self.proj_note_txt.insert("1.0", txt)

    def _save_project_note_ui(self):
        pn = self.ctx.get("project_notes")
        if not pn or not hasattr(self, "proj_note_txt"):
            return
        name = self.proj_note_name_ent.get().strip() or os.path.basename(self.ctx["base_dir"])
        path = pn.save(name, self.proj_note_txt.get("1.0", tk.END), undo_mgr=self.ctx.get("undo_mgr"))
        self.ctx["log"](f"Project Memory Note saved: {os.path.basename(path)}")

    def _add_fact_ui(self):
        txt = self.mem_add_ent.get().strip()
        if not txt:
            return
        self.ctx["sem_mem"].add(txt, kind="fact")
        self.mem_add_ent.delete(0, tk.END)
        self.ctx["refresh_info"]()
        self._refresh_facts_list()

    def _delete_selected_fact(self):
        sel = self.mem_facts_lb.curselection()
        if not sel or sel[0] >= len(self._fact_indices):
            return
        kind, idx, txt = self._fact_indices[sel[0]]
        mem = self.ctx["memory"]
        if kind == "sem" and 0 <= idx < len(mem.get("semantic", [])):
            mem["semantic"].pop(idx)
        low = txt.lower()
        mem["facts"] = [f for f in mem.get("facts", []) if str(f).strip().lower() != low]
        self.ctx["save_memory"](mem)
        self.ctx["refresh_info"]()
        self._refresh_facts_list()

    # -- Sub: Searchable Disk Audit Logs --
    def _build_sub_audit_logs(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._core_sub_frames["Audit Logs"] = f
        self._audit_route_filter = ""

        top = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        top.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(top, text="Search:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 6))
        self.audit_q_ent = self._entry(top)
        self.audit_q_ent.pack(side="left", fill="x", expand=True, ipady=3)
        self.audit_q_ent.bind("<KeyRelease>", lambda e: self._refresh_audit_logs())
        self.audit_route_btn = self._btn(top, "Route: ALL", self._cycle_audit_route_filter, padx=8, pady=3)
        self.audit_route_btn.pack(side="left", padx=(6, 4))
        self._btn(top, "↻ Refresh", self._refresh_audit_logs, accent=True, padx=8, pady=3).pack(side="left")

        self.audit_box = self._textbox(f, height=16)
        self.audit_box.pack(fill="both", expand=True)

    def _cycle_audit_route_filter(self):
        opts = ("", "cloud", "local", "system")
        idx = (opts.index(self._audit_route_filter) + 1) % len(opts) if self._audit_route_filter in opts else 0
        self._audit_route_filter = opts[idx]
        lbl = self._audit_route_filter.upper() if self._audit_route_filter else "ALL"
        self.audit_route_btn.config(text=f"Route: {lbl}")
        self._refresh_audit_logs()

    def _refresh_audit_logs(self):
        al = self.ctx.get("audit_logger")
        if not al or not hasattr(self, "audit_box"):
            return
        q = self.audit_q_ent.get().strip() if hasattr(self, "audit_q_ent") else ""
        rows = al.query_logs(limit=150, query=q, route=self._audit_route_filter)
        self.audit_box.configure(state="normal")
        self.audit_box.delete("1.0", tk.END)
        if not rows:
            self.audit_box.insert(tk.END, "No matching audit log records on disk.")
        else:
            for r in rows:
                ts = r.get("iso_time", "")
                rt = (r.get("route") or "sys").upper()
                et = r.get("event_type", "")
                tier = f"[{r['tier']}]" if r.get("tier") else ""
                lat = f" {r['latency_ms']}ms" if r.get("latency_ms") is not None else ""
                tool = f" tool={r['tool_name']}" if r.get("tool_name") else ""
                err = f" ERR={r['error'][:120]}" if r.get("error") else ""
                extra = r.get("tool_outcome") or (str(r.get("details")) if r.get("details") else "")
                self.audit_box.insert(tk.END, f"{ts} [{rt}]{tier} {et}{tool}{lat}{err}\n  {str(extra)[:200]}\n")
        self.audit_box.configure(state="disabled")

    # -- Sub: RAG Documents --
    def _build_sub_rag(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._core_sub_frames["RAG Documents"] = f

        rtop = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        rtop.pack(fill="x", pady=(0, 6))
        self.rag_info_lbl = self._reg(tk.Label(rtop, text="", bg=pal["panel"], fg=pal["text"], font=px_font(FONT_MONO, 10), anchor="w"), "panel_text")
        self.rag_info_lbl.pack(side="left", fill="x", expand=True)
        self._btn(rtop, "+Folder", self._rag_add_folder, padx=9, pady=3).pack(side="right", padx=(6, 0))
        self._btn(rtop, "Re-index", self._rag_reindex, accent=True, padx=9, pady=3).pack(side="right")

        rsearch = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        rsearch.pack(fill="x", pady=(0, 6))
        self.rag_q_ent = self._entry(rsearch)
        self.rag_q_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.rag_q_ent.bind("<Return>", lambda e: self._rag_search_ui())
        self._btn(rsearch, "Search Docs", self._rag_search_ui, accent=True, padx=10, pady=4).pack(side="left", padx=(6, 0))

        self.rag_res_box = self._textbox(f, height=13)
        self.rag_res_box.pack(fill="both", expand=True)

    def _rag_add_folder(self):
        self.ctx["add_study_folder"]()
        self.root.after(1500, self._refresh_rag_info)

    def _rag_reindex(self):
        self.rag_info_lbl.config(text="Re-indexing local documents...")

        def _run():
            st = self.ctx["rag"].sync()
            try:
                self.root.after(0, lambda: (
                    self._refresh_rag_info(),
                    self.ctx["log"](f"RAG re-indexed: {st['files']} files ({st['updated']} updated)."),
                ))
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _rag_search_ui(self):
        q = self.rag_q_ent.get().strip()
        if not q:
            return
        hits = self.ctx["rag"].search(q, k=6)
        self.rag_res_box.configure(state="normal")
        self.rag_res_box.delete("1.0", tk.END)
        if not hits:
            self.rag_res_box.insert(tk.END, "No matching snippets found in indexed documents.\n")
        else:
            for h in hits:
                self.rag_res_box.insert(tk.END, f"[{h['name']}]  {h['path']}\n{h['snippet'][:320]}\n\n")
        self.rag_res_box.configure(state="disabled")

    def _refresh_rag_info(self):
        rag = self.ctx["rag"]
        folders_txt = ", ".join(os.path.basename(f) or f for f in rag.folders)
        try:
            with rag._connect() as con:
                cnt = con.execute("SELECT COUNT(*) FROM files").fetchone()[0]
                ch_cnt = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        except Exception:
            cnt, ch_cnt = 0, 0
        self.rag_info_lbl.config(text=f"Indexed: {cnt} files ({ch_cnt} chunks)  |  Folders: {folders_txt}")

    # -- Sub: Contacts --
    def _build_sub_contacts(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._core_sub_frames["Contacts"] = f

        self.contacts_lb = self._listbox(f, height=11)
        self.contacts_lb.pack(fill="both", expand=True, pady=(0, 8))
        self.contacts_lb.bind("<<ListboxSelect>>", lambda e: self._fill_contact_form())

        c_row1 = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        c_row1.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(c_row1, text="Name:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        self.con_name_ent = self._entry(c_row1, width=14)
        self.con_name_ent.pack(side="left", ipady=4)
        self._reg(tk.Label(c_row1, text="Phone:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(8, 4))
        self.con_phone_ent = self._entry(c_row1, width=16)
        self.con_phone_ent.pack(side="left", ipady=4)
        self._reg(tk.Label(c_row1, text="Email:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(8, 4))
        self.con_email_ent = self._entry(c_row1)
        self.con_email_ent.pack(side="left", fill="x", expand=True, ipady=4)

        c_row2 = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        c_row2.pack(fill="x")
        self._btn(c_row2, "Save / Update Contact", self._save_contact_ui, accent=True, padx=10, pady=4).pack(side="left", padx=(0, 6))
        self._btn(c_row2, "Delete Selected", self._delete_contact_ui, danger=True, padx=10, pady=4).pack(side="left")

    def _refresh_contacts(self):
        fn = self.ctx.get("get_contacts")
        cons = fn() if fn else {}
        self._contact_keys = sorted(cons.keys())
        self.contacts_lb.delete(0, tk.END)
        if not self._contact_keys:
            self.contacts_lb.insert(tk.END, "  No contacts yet. Add one below (or say: 'save contact ali number 03001234567').")
            return
        for k in self._contact_keys:
            info = cons.get(k)
            if not isinstance(info, dict):
                continue
            ph = info.get("phone") or "--"
            em = info.get("email") or "--"
            self.contacts_lb.insert(tk.END, f"  {k.title()}   |   📞 {ph}   |   ✉ {em}")

    def _fill_contact_form(self):
        sel = self.contacts_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_contact_keys", [])):
            return
        key = self._contact_keys[sel[0]]
        fn = self.ctx.get("get_contacts")
        raw_info = (fn() if fn else {}).get(key, {})
        info = raw_info if isinstance(raw_info, dict) else {}
        self.con_name_ent.delete(0, tk.END)
        self.con_name_ent.insert(0, key)
        self.con_phone_ent.delete(0, tk.END)
        self.con_phone_ent.insert(0, info.get("phone", ""))
        self.con_email_ent.delete(0, tk.END)
        self.con_email_ent.insert(0, info.get("email", ""))

    def _save_contact_ui(self):
        name = self.con_name_ent.get().strip().lower()
        phone = self.con_phone_ent.get().strip()
        email = self.con_email_ent.get().strip()
        if not name or (not phone and not email):
            return
        fn = self.ctx.get("save_contact")
        if fn:
            fn(name, phone=phone, email=email)
        self.con_name_ent.delete(0, tk.END)
        self.con_phone_ent.delete(0, tk.END)
        self.con_email_ent.delete(0, tk.END)
        self._refresh_contacts()

    def _delete_contact_ui(self):
        sel = self.contacts_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_contact_keys", [])):
            return
        key = self._contact_keys[sel[0]]
        fn = self.ctx.get("delete_contact")
        if fn:
            fn(key)
        self._refresh_contacts()

    # -- Sub: Clipboard & Screen --
    def _build_sub_clipboard(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._core_sub_frames["Clipboard & Screen"] = f
        self._clip_items = []

        ctop = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        ctop.pack(fill="x", pady=(0, 6))
        self._btn(ctop, "🖥 Fix Screen Error", self._fix_screen_error_ui, accent=True, padx=8, pady=3).pack(side="left", padx=(0, 4))
        for lbl, act in (("✨ Auto", "auto"), ("🔧 Fix", "fix"), ("✉ Reply", "reply"), ("🌐 Translate", "translate"), ("📝 Summarize", "summarize")):
            self._btn(ctop, lbl, lambda a=act: self._run_clipboard_ai(a), padx=7, pady=3).pack(side="left", padx=(0, 4))
        self._btn(ctop, "↻", self._refresh_clipboard_ui, padx=7, pady=3).pack(side="right")

        csplit = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        csplit.pack(fill="both", expand=True)
        csplit.columnconfigure(0, weight=2)
        csplit.columnconfigure(1, weight=3)
        csplit.rowconfigure(0, weight=1)

        cleft = self._reg(tk.Frame(csplit, bg=pal["panel"]), "panel")
        cleft.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.clip_lb = self._listbox(cleft, height=12)
        self.clip_lb.pack(fill="both", expand=True, pady=(0, 6))
        self._btn(cleft, "📋 Copy Selected Clip", self._copy_selected_clip, padx=8, pady=3).pack(anchor="w")

        cright = self._reg(tk.Frame(csplit, bg=pal["panel"]), "panel")
        cright.grid(row=0, column=1, sticky="nsew")
        self.clip_out_box = self._textbox(cright, height=12)
        self.clip_out_box.pack(fill="both", expand=True, pady=(0, 6))
        self._btn(cright, "📋 Copy AI Result", self._copy_clip_ai_result, accent=True, padx=8, pady=3).pack(anchor="w")

    def _refresh_clipboard_ui(self):
        ch = self.ctx.get("clip_history")
        if not ch or not hasattr(self, "clip_lb"):
            return
        items = ch.list_items(20)
        self._clip_items = items
        self.clip_lb.delete(0, tk.END)
        if not items:
            self.clip_lb.insert(tk.END, "  Clipboard history empty. Copy any error, code, or message.")
            return
        for it in items:
            preview = " ".join(it["text"].split())[:68]
            self.clip_lb.insert(tk.END, f"  [{it['time']}] {preview}")

    def _set_clip_output(self, text):
        self.clip_out_box.configure(state="normal")
        self.clip_out_box.delete("1.0", tk.END)
        self.clip_out_box.insert("1.0", text)
        self.clip_out_box.configure(state="disabled")

    def _selected_clip_text(self):
        sel = self.clip_lb.curselection()
        if sel and sel[0] < len(getattr(self, "_clip_items", [])):
            return self._clip_items[sel[0]]["text"]
        return None

    def _copy_selected_clip(self):
        txt = self._selected_clip_text()
        if not txt:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt)
            self.ctx["log"]("Clipboard: Copied selected item.")
        except Exception:
            pass

    def _copy_clip_ai_result(self):
        txt = self.clip_out_box.get("1.0", tk.END).strip()
        if not txt:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt)
            self.ctx["log"]("Clipboard AI: Copied result to clipboard.")
        except Exception:
            pass

    def _run_clipboard_ai(self, action):
        ai = self.ctx.get("screen_clip_ai")
        if not ai:
            return
        chosen_text = self._selected_clip_text()
        self._set_clip_output(f"Analyzing clipboard ({action})...")

        def _bg():
            res = ai.analyze_clipboard(action=action, text=chosen_text)
            out = f"[{res['kind'].upper()} -> {res['action'].upper()}]\n\n{res['result']}"
            self.ctx["log"](f"Clipboard AI ({res['action']}): {res['result'][:180]}")
            try:
                self.root.after(0, lambda: self._set_clip_output(out))
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _fix_screen_error_ui(self):
        ai = self.ctx.get("screen_clip_ai")
        if not ai:
            return
        self._set_clip_output("Capturing screen and diagnosing errors...")

        def _bg():
            res = ai.fix_screen_error()
            out = f"[SCREEN ERROR FIXER]\n\n{res['result']}"
            self.ctx["log"](f"Screen Error Fixer: {res['result'][:220]}")
            try:
                self.root.after(0, lambda: self._set_clip_output(out))
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    # =========================================================================
    # PAGE 2: AI VOICE & CONVERSATIONS
    # =========================================================================
    def _build_ai_voice_page(self):
        pal = self._pal()
        page = self._reg(tk.Frame(self.host, bg=pal["panel"]), "panel")
        self.pages["AI Voice"] = page

        hdr = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        hdr.pack(fill="x", padx=12, pady=(10, 6))
        self._reg(tk.Label(hdr, text="AI VOICE  //  BIOMETRICS, TRANSCRIPT & MESSAGING", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 14, "bold")), "panel_cyan").pack(side="left")

        sub_bar = self._reg(tk.Frame(hdr, bg=pal["panel"]), "panel")
        sub_bar.pack(side="right")
        for sname in ("Voice & Biometrics", "Chat History", "Smart Messaging"):
            b = self._btn(sub_bar, sname, lambda n=sname: self._switch_voice_sub(n), padx=10, pady=3)
            b.pack(side="left", padx=(4, 0))
            self._voice_sub_btns[sname] = b

        self._reg(tk.Frame(page, bg=pal["edge"], height=1), "edge_line").pack(fill="x", padx=12, pady=(0, 8))
        body = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        body.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        self._build_sub_voice_controls(body)
        self._build_sub_chat_history(body)
        self._build_sub_smart_messaging(body)
        self._switch_voice_sub("Voice & Biometrics", refresh=False)

    def _switch_voice_sub(self, name, refresh=True):
        self._voice_active = name
        for k, f in self._voice_sub_frames.items():
            if k == name:
                f.pack(fill="both", expand=True)
            else:
                f.pack_forget()
        self._style_subtabs(self._voice_sub_btns, name)
        if refresh:
            self._refresh_voice_page()

    def _refresh_voice_page(self):
        if self._voice_active == "Voice & Biometrics":
            self._refresh_voice_controls()
        elif self._voice_active == "Chat History":
            self._refresh_conversations()
        elif self._voice_active == "Smart Messaging":
            self._refresh_smart_messaging()

    def _build_sub_voice_controls(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._voice_sub_frames["Voice & Biometrics"] = f

        c_top = self._card(f, "LIVE VOICE PIPELINE & MODES")
        c_top.pack(fill="x", pady=(0, 8))
        self.vc_status_lbl = self._reg(tk.Label(c_top, text="", bg=pal["card"], fg=pal["text"], font=px_font(FONT_MONO, 10), justify="left", anchor="w"), "card_text")
        self.vc_status_lbl.pack(fill="x", padx=12, pady=(0, 8))
        row1 = self._reg(tk.Frame(c_top, bg=pal["card"]), "card")
        row1.pack(fill="x", padx=12, pady=(0, 6))
        self.vc_mic_btn = self._btn(row1, "🎙 Start Listening", lambda: self._act_and_refresh("toggle_mic"), accent=True, padx=10, pady=5)
        self.vc_mic_btn.pack(side="left", padx=(0, 6))
        self.vc_friend_btn = self._btn(row1, "Friend Mode: OFF", lambda: self._act_and_refresh("toggle_friend"), padx=10, pady=5)
        self.vc_friend_btn.pack(side="left", padx=(0, 6))
        self.vc_hand_btn = self._btn(row1, "Hand Control: OFF", lambda: self._act_and_refresh("toggle_hand"), padx=10, pady=5)
        self.vc_hand_btn.pack(side="left", padx=(0, 6))
        self._btn(row1, "⏹ Stop Speaking", lambda: self._act_and_refresh("stop_speaking"), danger=True, padx=10, pady=5).pack(side="left")

        row1b = self._reg(tk.Frame(c_top, bg=pal["card"]), "card")
        row1b.pack(fill="x", padx=12, pady=(0, 10))
        self.vc_lmode_btn = self._btn(row1b, "Mode: WAKE_WORD", lambda: self._act_and_refresh("cycle_listening_mode"), padx=9, pady=4)
        self.vc_lmode_btn.pack(side="left", padx=(0, 6))
        self.vc_ptt_btn = self._btn(row1b, "PTT Key: Ctrl+Shift+Space", lambda: self._act_and_refresh("cycle_ptt_hotkey"), padx=9, pady=4)
        self.vc_ptt_btn.pack(side="left", padx=(0, 6))
        self.vc_barge_btn = self._btn(row1b, "Barge-In: ON", lambda: self._act_and_refresh("toggle_barge_in"), padx=9, pady=4)
        self.vc_barge_btn.pack(side="left")

        c_bio = self._card(f, "VOICE BIOMETRIC AUTHENTICATION (VOICE GUARD)")
        c_bio.pack(fill="x", pady=(0, 8))
        self.vc_bio_lbl = self._reg(tk.Label(c_bio, text="", bg=pal["card"], fg=pal["text"], font=px_font(FONT_MONO, 10), justify="left", anchor="w"), "card_text")
        self.vc_bio_lbl.pack(fill="x", padx=12, pady=(0, 8))
        row2 = self._reg(tk.Frame(c_bio, bg=pal["card"]), "card")
        row2.pack(fill="x", padx=12, pady=(0, 10))
        self.vc_enroll_btn = self._btn(row2, "🎙 Enroll Voiceprint", lambda: self.ctx.get("open_voice_enroll", lambda: None)(), accent=True, padx=10, pady=5)
        self.vc_enroll_btn.pack(side="left", padx=(0, 6))
        self.vc_guard_btn = self._btn(row2, "🔊 Voice Guard: OFF", lambda: self._act_and_refresh("cycle_voice_guard"), padx=10, pady=5)
        self.vc_guard_btn.pack(side="left")

        c_recent = self._card(f, "RECENT VOICE TURNS")
        c_recent.pack(fill="both", expand=True)
        self.vc_recent_box = self._textbox(c_recent, height=8)
        self.vc_recent_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    def _act_and_refresh(self, key):
        fn = self.ctx.get(key)
        if fn:
            fn()
        self.root.after(120, self._refresh_voice_controls)

    def _refresh_voice_controls(self):
        st = self.ctx["get_state"]()
        lm = self.ctx["get_listening_mode"]() if callable(self.ctx.get("get_listening_mode")) else "wake_word"
        ptt_lbl = self.ctx["get_ptt_hotkey_label"]() if callable(self.ctx.get("get_ptt_hotkey_label")) else "Ctrl+Shift+Space"
        barge_on = bool(self.ctx["is_barge_in"]()) if callable(self.ctx.get("is_barge_in")) else True
        self.vc_status_lbl.config(
            text=f"Microphone Loop: {'LISTENING' if st['running'] else 'STANDBY'}  |  Mode: {lm.upper()}  |  Neural TTS: {st['voice']} (Stream PCM)  |  Language: {st['lang']['mode']}"
        )
        self.vc_mic_btn.config(text="⏹ Stop Listening" if st["running"] else "🎙 Start Listening")
        self.vc_friend_btn.config(text=f"Friend Mode: {'ON' if st['friend_mode']['on'] else 'OFF'}")
        self.vc_hand_btn.config(text=f"Hand Control: {'ON' if st['hand_mode']['on'] else 'OFF'}")
        if hasattr(self, "vc_lmode_btn"):
            self.vc_lmode_btn.config(text=f"Mode: {lm.upper()}")
            self.vc_ptt_btn.config(text=f"PTT Key: {ptt_lbl}")
            self.vc_barge_btn.config(text=f"Barge-In: {'ON' if barge_on else 'OFF'}")

        v_samples = int(st.get("voice_samples", 0))
        v_mode = st["settings"].get("voice_auth_mode", "sensitive" if v_samples > 0 else "off")
        if v_samples <= 0:
            v_mode = "off"
        self.vc_bio_lbl.config(
            text=f"Enrolled Samples: {v_samples}  |  Guard Mode: {v_mode.upper()}  (Sensitive mode protects lock/vault/messaging/system power commands)"
        )
        self.vc_enroll_btn.config(text="🎙 Update Voiceprint" if v_samples > 0 else "🎙 Enroll Voiceprint")
        self.vc_guard_btn.config(text=f"🔊 Voice Guard: {v_mode.upper()}")

        hist = self.ctx["get_history"]() or self.ctx["memory"].get("last_chat", [])
        self.vc_recent_box.configure(state="normal")
        self.vc_recent_box.delete("1.0", tk.END)
        for m in hist[-8:]:
            who = "You" if m.get("role") == "user" else "Jarvis"
            self.vc_recent_box.insert(tk.END, f"{who}: {m.get('content', '')}\n\n")
        if not hist:
            self.vc_recent_box.insert(tk.END, "No recent voice turns yet.")
        self.vc_recent_box.see(tk.END)
        self.vc_recent_box.configure(state="disabled")

    # -- Sub: Chat History --
    def _build_sub_chat_history(self, body):
        pal = self._pal()
        f_hist = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._voice_sub_frames["Chat History"] = f_hist

        fbar = self._reg(tk.Frame(f_hist, bg=pal["panel"]), "panel")
        fbar.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(fbar, text="Search:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 6))
        self.conv_filter_ent = self._entry(fbar)
        self.conv_filter_ent.pack(side="left", fill="x", expand=True, ipady=3)
        self.conv_filter_ent.bind("<KeyRelease>", lambda e: self._refresh_conversations())
        self._btn(fbar, "Copy All", self._copy_conv_history, padx=8, pady=3).pack(side="left", padx=(6, 4))
        self._btn(fbar, "Clear History", self._clear_conv_history, danger=True, padx=8, pady=3).pack(side="left")

        self.conv_box = self._textbox(f_hist, height=16)
        self.conv_box.tag_config("you", foreground=pal["cyan_bright"], font=px_font(FONT_UI, 10, "bold"))
        self.conv_box.tag_config("assistant", foreground=pal["text"], font=px_font(FONT_UI, 10))
        self.conv_box.tag_config("dim", foreground=pal["dim"], font=px_font(FONT_MONO, 9))
        self.conv_box.pack(fill="both", expand=True)

    def _refresh_conversations(self):
        if getattr(self, "_voice_active", "Voice & Biometrics") == "Smart Messaging":
            self._refresh_smart_messaging()
            return
        pal = self._pal()
        self.conv_box.tag_config("you", foreground=pal["cyan_bright"])
        self.conv_box.tag_config("assistant", foreground=pal["text"])
        self.conv_box.tag_config("dim", foreground=pal["dim"])
        hist = self.ctx["get_history"]() or self.ctx["memory"].get("last_chat", [])
        q = self.conv_filter_ent.get().strip().lower()
        self.conv_box.configure(state="normal")
        self.conv_box.delete("1.0", tk.END)
        shown = 0
        for idx, msg in enumerate(hist, 1):
            role = msg.get("role", "user")
            content = str(msg.get("content", "")).strip()
            if q and q not in content.lower() and q not in role.lower():
                continue
            shown += 1
            who = "You" if role == "user" else "Jarvis"
            self.conv_box.insert(tk.END, f"#{idx} ", "dim")
            self.conv_box.insert(tk.END, f"{who}: ", "you" if role == "user" else "assistant")
            self.conv_box.insert(tk.END, content + "\n\n", "assistant")
        if not shown:
            self.conv_box.insert(tk.END, "No conversation turns recorded yet.\nTalk or type in the command box to start.", "dim")
        self.conv_box.see(tk.END)
        self.conv_box.configure(state="disabled")

    def _copy_conv_history(self):
        txt = self.conv_box.get("1.0", tk.END).strip()
        if not txt:
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt)
            self.ctx["log"]("Jarvis: Copied conversation transcript to clipboard.")
        except Exception:
            pass

    def _clear_conv_history(self):
        if messagebox.askyesno("Clear Conversations", "Clear stored conversation history?", parent=self.root):
            self.ctx["clear_history"]()
            self._refresh_conversations()

    # -- Sub: Smart Messaging --
    def _build_sub_smart_messaging(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._voice_sub_frames["Smart Messaging"] = f

        top = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        top.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(top, text="Channel:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        for ch, lbl in (("whatsapp", "WhatsApp"), ("email", "Email")):
            b = self._btn(top, lbl, lambda c=ch: self._set_msg_channel(c), padx=8, pady=3)
            b.pack(side="left", padx=(0, 4))
            self._msg_channel_btns[ch] = b

        self.msg_tone_btn = self._btn(top, "Tone: Professional", self._cycle_msg_tone, padx=8, pady=3)
        self.msg_tone_btn.pack(side="left", padx=(6, 0))
        self._btn(top, "⚙ Gmail / SMTP", lambda: self.ctx.get("open_gmail_setup", lambda: None)(), padx=8, pady=3).pack(side="left", padx=(5, 0))

        self._btn(top, "📝 Summarize Thread", self._summarize_msg_thread_ui, padx=8, pady=3).pack(side="right")
        self._btn(top, "📥 Summarize Unread", self._summarize_unread_emails_ui, accent=True, padx=8, pady=3).pack(side="right", padx=(0, 5))

        rrow = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        rrow.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(rrow, text="To:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        self.msg_to_ent = self._entry(rrow, width=20)
        self.msg_to_ent.pack(side="left", ipady=3)
        self._btn(rrow, "📇", self._pick_msg_contact_popup, padx=6, pady=2).pack(side="left", padx=(4, 8))
        self._reg(tk.Label(rrow, text="Subject:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        self.msg_subj_ent = self._entry(rrow)
        self.msg_subj_ent.pack(side="left", fill="x", expand=True, ipady=3)

        split = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        split.pack(fill="both", expand=True, pady=(0, 6))
        split.columnconfigure(0, weight=1)
        split.columnconfigure(1, weight=1)
        split.rowconfigure(0, weight=1)

        left = self._reg(tk.Frame(split, bg=pal["panel"]), "panel")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        iqrow = self._reg(tk.Frame(left, bg=pal["panel"]), "panel")
        iqrow.pack(fill="x")
        self._reg(tk.Label(iqrow, text="Inbox:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(side="left", padx=(0, 4))
        self.msg_search_ent = self._entry(iqrow)
        self.msg_search_ent.pack(side="left", fill="x", expand=True, ipady=2)
        self.msg_search_ent.bind("<Return>", lambda e: self._search_emails_ui())
        self._btn(iqrow, "🔍", self._search_emails_ui, padx=6, pady=1).pack(side="left", padx=(4, 3))
        self._btn(iqrow, "✔ Read", self._mark_selected_email_read_ui, padx=6, pady=1).pack(side="left")

        self.msg_inbox_lb = self._listbox(left, height=3)
        self.msg_inbox_lb.pack(fill="x", pady=(2, 4))
        self.msg_inbox_lb.bind("<<ListboxSelect>>", lambda e: self._load_selected_unread_email())

        self.msg_in_txt = self._editor(left, height=5)
        self.msg_in_txt.pack(fill="both", expand=True, pady=(0, 5))

        lbtns = self._reg(tk.Frame(left, bg=pal["panel"]), "panel")
        lbtns.pack(fill="x")
        self._btn(lbtns, "✨ AI Draft Reply", self._ai_draft_reply_ui, accent=True, padx=9, pady=3).pack(side="left", padx=(0, 5))
        self._btn(lbtns, "Clear", lambda: self.msg_in_txt.delete("1.0", tk.END), padx=8, pady=3).pack(side="left")

        right = self._reg(tk.Frame(split, bg=pal["panel"]), "panel")
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self._reg(tk.Label(right, text="Draft Preview (edit before sending or scheduling):", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(anchor="w")
        self.msg_draft_txt = self._editor(right, height=6)
        self.msg_draft_txt.pack(fill="both", expand=True, pady=(2, 5))

        srow = self._reg(tk.Frame(right, bg=pal["panel"]), "panel")
        srow.pack(fill="x", pady=(0, 4))
        self._reg(tk.Label(srow, text="When:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(side="left", padx=(0, 4))
        self.msg_when_ent = self._entry(srow, width=14)
        self.msg_when_ent.insert(0, "in 10m")
        self.msg_when_ent.pack(side="left", ipady=3, padx=(0, 4))
        for p_lbl, p_val in (("+10m", "in 10m"), ("+1h", "in 1 hour"), ("9am", "tomorrow 9am")):
            self._btn(srow, p_lbl, lambda v=p_val: self._set_msg_when(v), padx=5, pady=2).pack(side="left", padx=(0, 3))

        rbtns = self._reg(tk.Frame(right, bg=pal["panel"]), "panel")
        rbtns.pack(fill="x")
        self._btn(rbtns, "💾 Draft", self._save_msg_draft_ui, padx=7, pady=3).pack(side="left", padx=(0, 4))
        self._btn(rbtns, "⏰ Schedule", self._schedule_msg_ui, accent=True, padx=7, pady=3).pack(side="left", padx=(0, 4))
        self.msg_attach_btn = self._btn(rbtns, "📎", self._pick_msg_attachment_ui, padx=7, pady=3)
        self.msg_attach_btn.pack(side="left", padx=(0, 4))
        self._btn(rbtns, "📤 Send Now", self._send_msg_now_ui, padx=7, pady=3).pack(side="left")

        qhdr = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        qhdr.pack(fill="x")
        self._reg(tk.Label(qhdr, text="SCHEDULED & DRAFTS QUEUE", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 10, "bold")), "panel_cyan").pack(side="left")
        self.msg_status_lbl = self._reg(tk.Label(qhdr, text="", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim")
        self.msg_status_lbl.pack(side="right")

        self.msg_queue_lb = self._listbox(f, height=4)
        self.msg_queue_lb.pack(fill="x", pady=(2, 5))

        qbtns = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        qbtns.pack(fill="x")
        self._btn(qbtns, "Load to Editor", self._load_queue_item_ui, padx=8, pady=3).pack(side="left", padx=(0, 5))
        self._btn(qbtns, "📤 Send Selected", self._send_queue_item_ui, accent=True, padx=8, pady=3).pack(side="left", padx=(0, 5))
        self._btn(qbtns, "🗑 Cancel / Delete", self._delete_queue_item_ui, danger=True, padx=8, pady=3).pack(side="left", padx=(0, 5))
        self._btn(qbtns, "↻ Refresh", self._refresh_smart_messaging, padx=8, pady=3).pack(side="right")

        self._set_msg_channel("whatsapp")

    def _set_msg_channel(self, channel):
        self._msg_channel = channel
        self._style_subtabs(self._msg_channel_btns, channel)

    def _cycle_msg_tone(self):
        tones = ["professional", "friendly", "short", "urdu"]
        idx = (tones.index(self._msg_tone) + 1) % len(tones) if self._msg_tone in tones else 0
        self._msg_tone = tones[idx]
        self.msg_tone_btn.config(text=f"Tone: {self._msg_tone.title()}")

    def _set_msg_when(self, val):
        self.msg_when_ent.delete(0, tk.END)
        self.msg_when_ent.insert(0, val)

    def _pick_msg_contact_popup(self):
        fn = self.ctx.get("get_contacts")
        cons = fn() if fn else {}
        if not cons:
            messagebox.showinfo("Contacts", "No saved contacts yet. Add them under AI Core > Contacts.", parent=self.root)
            return
        menu = tk.Menu(self.root, tearoff=0)
        for name in sorted(cons.keys()):
            info = cons.get(name)
            if not isinstance(info, dict):
                continue
            tag = info.get("email") if self._msg_channel == "email" else info.get("phone")
            label = f"{name.title()} ({tag or 'no ' + self._msg_channel})"
            menu.add_command(
                label=label,
                command=lambda n=name: (self.msg_to_ent.delete(0, tk.END), self.msg_to_ent.insert(0, n)),
            )
        try:
            x = self.msg_to_ent.winfo_rootx()
            y = self.msg_to_ent.winfo_rooty() + self.msg_to_ent.winfo_height()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _refresh_smart_messaging(self):
        hub = self.ctx.get("messaging_hub")
        if not hub or not hasattr(self, "msg_queue_lb"):
            return
        items = hub.list_items()
        self._msg_queue_items = items
        self.msg_queue_lb.delete(0, tk.END)
        if not items:
            self.msg_queue_lb.insert(tk.END, "  No drafts or scheduled messages yet.")
        else:
            for it in items:
                st = (it.get("status") or "draft").upper()
                ch = "WA" if it.get("channel") == "whatsapp" else "EMAIL"
                who = it.get("recipient") or it.get("target") or "?"
                when_txt = ""
                if it.get("status") == "scheduled" and it.get("send_at"):
                    when_txt = " @ " + time.strftime("%b %d %I:%M %p", time.localtime(float(it["send_at"])))
                prev = " ".join((it.get("body") or "").split())[:52]
                self.msg_queue_lb.insert(tk.END, f"  [{st}{when_txt}] {ch} -> {who}: {prev}")

        if not self._unread_mail_items:
            self.msg_inbox_lb.delete(0, tk.END)
            self.msg_inbox_lb.insert(tk.END, "  Click 'Summarize Unread' to inspect inbox, or paste a thread below.")

    def _summarize_unread_emails_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub:
            return
        self.msg_status_lbl.config(text="Fetching unread emails (read-only)...")

        def _bg():
            res = hub.summarize_unread_emails(limit=6)

            def _ui():
                if not res["ok"]:
                    self.msg_status_lbl.config(text=res["summary"][:75])
                    self.ctx["log"]("Smart Messaging: " + res["summary"])
                    return
                self._unread_mail_items = res.get("items", [])
                self.msg_inbox_lb.delete(0, tk.END)
                if not self._unread_mail_items:
                    self.msg_inbox_lb.insert(tk.END, "  Inbox clear — 0 unread emails.")
                else:
                    for it in self._unread_mail_items:
                        self.msg_inbox_lb.insert(tk.END, f"  {it['sender']} — {it['subject'][:48]}")
                self.msg_in_txt.delete("1.0", tk.END)
                self.msg_in_txt.insert("1.0", res["summary"])
                self.msg_status_lbl.config(text=f"{res['unread_count']} unread email(s) summarized")
                self.ctx["log"]("Email Summary:\n" + res["summary"])

            try:
                self.root.after(0, _ui)
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _load_selected_unread_email(self):
        sel = self.msg_inbox_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_unread_mail_items", [])):
            return
        it = self._unread_mail_items[sel[0]]
        self._msg_selected_imap_id = it.get("id", "")
        self._msg_reply_to_id = it.get("message_id", "")
        self._set_msg_channel("email")
        self.msg_to_ent.delete(0, tk.END)
        self.msg_to_ent.insert(0, it.get("sender_email") or it.get("sender", ""))
        subj = it.get("subject", "")
        if subj and not subj.lower().startswith("re:"):
            subj = "Re: " + subj
        self.msg_subj_ent.delete(0, tk.END)
        self.msg_subj_ent.insert(0, subj)
        self.msg_in_txt.delete("1.0", tk.END)
        self.msg_in_txt.insert("1.0", f"From: {it.get('sender')} <{it.get('sender_email')}>\nSubject: {it.get('subject')}\n\n{it.get('body', '')}")
        self.msg_status_lbl.config(text=f"Loaded email from {it.get('sender')}")

    def _search_emails_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub:
            return
        q = self.msg_search_ent.get().strip() or "ALL"
        self.msg_status_lbl.config(text=f"Searching IMAP ({q})...")

        def _bg():
            res = hub.search_emails(query=q, limit=8)

            def _ui():
                if not res["ok"]:
                    self.msg_status_lbl.config(text=res.get("error", "Search failed")[:75])
                    return
                self._unread_mail_items = res.get("items", [])
                self.msg_inbox_lb.delete(0, tk.END)
                if not self._unread_mail_items:
                    self.msg_inbox_lb.insert(tk.END, f"  No emails matched '{q}'.")
                else:
                    for it in self._unread_mail_items:
                        self.msg_inbox_lb.insert(tk.END, f"  {it['sender']} — {it['subject'][:48]}")
                self.msg_status_lbl.config(text=f"Found {res['count']} matching email(s)")

            try:
                self.root.after(0, _ui)
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _mark_selected_email_read_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub or not self._msg_selected_imap_id:
            self.msg_status_lbl.config(text="Select an email in Inbox first.")
            return
        eid = self._msg_selected_imap_id
        self.msg_status_lbl.config(text=f"Marking email #{eid} as read...")

        def _bg():
            ok, msg = hub.mark_email_read(eid, read=True)
            try:
                self.root.after(0, lambda: (self.msg_status_lbl.config(text=msg[:75]), self.ctx["log"]("Email: " + msg) if ok else None))
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _pick_msg_attachment_ui(self):
        if self._msg_attachments:
            if messagebox.askyesno("Attachments", f"Clear {len(self._msg_attachments)} attached file(s)?", parent=self.root):
                self._msg_attachments = []
                self.msg_attach_btn.config(text="📎")
                self.msg_status_lbl.config(text="Cleared attachments.")
                return
        path = filedialog.askopenfilename(title="Attach File to Email", parent=self.root) or ""
        if not path:
            return
        self._msg_attachments.append(path)
        self._set_msg_channel("email")
        self.msg_attach_btn.config(text=f"📎({len(self._msg_attachments)})")
        self.msg_status_lbl.config(text=f"Attached: {os.path.basename(path)}")

    def _summarize_msg_thread_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub:
            return
        raw = self.msg_in_txt.get("1.0", tk.END).strip()
        if not raw:
            self.msg_status_lbl.config(text="Paste an email or WhatsApp thread first.")
            return
        self.msg_status_lbl.config(text="Summarizing thread...")

        def _bg():
            res = hub.summarize_thread(raw)

            def _ui():
                self.msg_draft_txt.delete("1.0", tk.END)
                self.msg_draft_txt.insert("1.0", res["summary"])
                self.msg_status_lbl.config(text="Thread summarized into preview box")
                self.ctx["log"]("Thread Summary:\n" + res["summary"])

            try:
                self.root.after(0, _ui)
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _ai_draft_reply_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub:
            return
        incoming = self.msg_in_txt.get("1.0", tk.END).strip()
        recipient = self.msg_to_ent.get().strip()
        subj_hint = self.msg_subj_ent.get().strip()
        instruction = self.msg_draft_txt.get("1.0", tk.END).strip()
        self.msg_status_lbl.config(text=f"Drafting {self._msg_channel} reply ({self._msg_tone})...")

        def _bg():
            res = hub.draft_reply(
                incoming_text=incoming, channel=self._msg_channel,
                contact_name=recipient, tone=self._msg_tone,
                instruction=instruction if not incoming else "", subject_hint=subj_hint,
            )

            def _ui():
                if not res["ok"]:
                    self.msg_status_lbl.config(text=res.get("error", "Draft failed"))
                    return
                if res.get("subject") and self._msg_channel == "email":
                    self.msg_subj_ent.delete(0, tk.END)
                    self.msg_subj_ent.insert(0, res["subject"])
                self.msg_draft_txt.delete("1.0", tk.END)
                self.msg_draft_txt.insert("1.0", res["body"])
                self.msg_status_lbl.config(text=f"Draft ready ({self._msg_channel}, {self._msg_tone}) — review before sending")

            try:
                self.root.after(0, _ui)
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _save_msg_draft_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub:
            return
        ok, res = hub.save_draft(
            self._msg_channel, self.msg_to_ent.get().strip(),
            self.msg_draft_txt.get("1.0", tk.END).strip(), subject=self.msg_subj_ent.get().strip(),
        )
        self.msg_status_lbl.config(text="Saved draft." if ok else str(res))
        self._refresh_smart_messaging()

    def _schedule_msg_ui(self):
        hub = self.ctx.get("messaging_hub")
        parse_fn = self.ctx.get("parse_schedule_time")
        if not hub or not parse_fn:
            return
        ts, err = parse_fn(self.msg_when_ent.get().strip())
        if not ts:
            self.msg_status_lbl.config(text=err)
            return
        ok, res = hub.schedule_message(
            self._msg_channel, self.msg_to_ent.get().strip(),
            self.msg_draft_txt.get("1.0", tk.END).strip(), ts, subject=self.msg_subj_ent.get().strip(),
        )
        if not ok:
            self.msg_status_lbl.config(text=str(res))
            return
        when_s = time.strftime("%b %d %I:%M %p", time.localtime(ts))
        self.msg_status_lbl.config(text=f"Scheduled for {when_s}")
        self.ctx["log"](f"Scheduler: Queued {res['channel']} to {res['recipient']} at {when_s}.")
        self._refresh_smart_messaging()

    def _send_msg_now_ui(self):
        hub = self.ctx.get("messaging_hub")
        if not hub:
            return
        who = self.msg_to_ent.get().strip()
        body = self.msg_draft_txt.get("1.0", tk.END).strip()
        subj = self.msg_subj_ent.get().strip()
        if not who or not body:
            self.msg_status_lbl.config(text="Recipient and message body are required.")
            return
        if not messagebox.askyesno("Confirm Send", f"Send {self._msg_channel.upper()} to '{who}'?\n\n{body[:240]}", parent=self.root):
            return
        self.msg_status_lbl.config(text=f"Sending {self._msg_channel}...")
        in_rep = self._msg_reply_to_id if self._msg_channel == "email" else ""
        atts = list(self._msg_attachments) if self._msg_channel == "email" else []

        def _bg():
            ok, msg = hub.send_item_now(self._msg_channel, who, body, subject=subj, in_reply_to=in_rep, attachments=atts)

            def _ui():
                self.msg_status_lbl.config(text=msg[:80])
                self.ctx["log"](f"Messaging ({self._msg_channel}): {msg}")
                if ok:
                    self._msg_attachments = []
                    self._msg_reply_to_id = ""
                    if hasattr(self, "msg_attach_btn"):
                        self.msg_attach_btn.config(text="📎")
                self._refresh_smart_messaging()

            try:
                self.root.after(0, _ui)
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _load_queue_item_ui(self):
        sel = self.msg_queue_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_msg_queue_items", [])):
            return
        it = self._msg_queue_items[sel[0]]
        self._set_msg_channel(it.get("channel", "whatsapp"))
        self.msg_to_ent.delete(0, tk.END)
        self.msg_to_ent.insert(0, it.get("recipient") or it.get("target") or "")
        self.msg_subj_ent.delete(0, tk.END)
        self.msg_subj_ent.insert(0, it.get("subject", ""))
        self.msg_draft_txt.delete("1.0", tk.END)
        self.msg_draft_txt.insert("1.0", it.get("body", ""))
        self.msg_status_lbl.config(text=f"Loaded {it.get('status', 'item')} to preview editor")

    def _send_queue_item_ui(self):
        hub = self.ctx.get("messaging_hub")
        sel = self.msg_queue_lb.curselection()
        if not hub or not sel or sel[0] >= len(getattr(self, "_msg_queue_items", [])):
            return
        it = self._msg_queue_items[sel[0]]
        if not messagebox.askyesno("Confirm Send", f"Send {it['channel'].upper()} to '{it['recipient']}' now?\n\n{it['body'][:240]}", parent=self.root):
            return
        self.msg_status_lbl.config(text="Dispatching selected message...")

        def _bg():
            ok, msg = hub.send_item_now(
                it["channel"], it.get("recipient", ""), it.get("body", ""),
                subject=it.get("subject", ""), target=it.get("target", ""), item_id=it["id"],
            )
            try:
                self.root.after(0, lambda: (self.msg_status_lbl.config(text=msg[:80]), self.ctx["log"](f"Messaging: {msg}"), self._refresh_smart_messaging()))
            except Exception:
                pass

        threading.Thread(target=_bg, daemon=True).start()

    def _delete_queue_item_ui(self):
        hub = self.ctx.get("messaging_hub")
        sel = self.msg_queue_lb.curselection()
        if not hub or not sel or sel[0] >= len(getattr(self, "_msg_queue_items", [])):
            return
        it = self._msg_queue_items[sel[0]]
        ok, msg = hub.cancel_item(it["id"])
        self.msg_status_lbl.config(text=msg)
        self._refresh_smart_messaging()

    # =========================================================================
    # PAGE 3: SETTINGS, PRODUCTIVITY & SECURITY VAULT
    # =========================================================================
    def _build_settings_page(self):
        pal = self._pal()
        page = self._reg(tk.Frame(self.host, bg=pal["panel"]), "panel")
        self.pages["Settings"] = page

        hdr = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        hdr.pack(fill="x", padx=12, pady=(10, 6))
        self._reg(tk.Label(hdr, text="SETTINGS  //  SECURITY, PRODUCTIVITY & VAULT", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 14, "bold")), "panel_cyan").pack(side="left")

        tabs = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        tabs.pack(fill="x", padx=12, pady=(0, 8))
        for sname in ("System & Security", "Jobs & Planner", "Tasks & Habits", "Schedule & Focus", "Routines", "Expenses", "Project Vault", "Security Alerts"):
            b = self._btn(tabs, sname, lambda n=sname: self._switch_settings_sub(n), padx=7, pady=4)
            b.pack(side="left", padx=(0, 4))
            self._settings_sub_btns[sname] = b

        self._reg(tk.Frame(page, bg=pal["edge"], height=1), "edge_line").pack(fill="x", padx=12, pady=(0, 8))
        body = self._reg(tk.Frame(page, bg=pal["panel"]), "panel")
        body.pack(fill="both", expand=True, padx=12, pady=(0, 10))

        self._build_sub_sys_security(body)
        self._build_sub_jobs_planner(body)
        self._build_sub_tasks_habits(body)
        self._build_sub_schedule(body)
        self._build_sub_routines(body)
        self._build_sub_expenses(body)
        self._build_sub_vault(body)
        self._build_sub_alerts(body)
        self._switch_settings_sub("System & Security", refresh=False)

    def _switch_settings_sub(self, name, refresh=True):
        self._settings_active = name
        for k, f in self._settings_sub_frames.items():
            if k == name:
                f.pack(fill="both", expand=True)
            else:
                f.pack_forget()
        self._style_subtabs(self._settings_sub_btns, name)
        if refresh:
            self._refresh_settings_page()

    def _refresh_settings_page(self):
        s = self._settings_active
        if s == "System & Security":
            self._refresh_sys_security()
        elif s == "Jobs & Planner":
            self._refresh_jobs_planner()
        elif s == "Tasks & Habits":
            self._refresh_tasks_ui()
            self._refresh_habits()
        elif s == "Schedule & Focus":
            self._refresh_schedule()
        elif s == "Routines":
            self._refresh_routines()
        elif s == "Expenses":
            self._refresh_expenses()
        elif s == "Project Vault":
            self._refresh_vault()
        elif s == "Security Alerts":
            self._refresh_alerts()

    # -- Sub: System & Security --
    def _build_sub_sys_security(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["System & Security"] = f

        c_prof = self._card(f, "APPEARANCE & COMMANDER PROFILE")
        c_prof.pack(fill="x", pady=(0, 8))
        prow = self._reg(tk.Frame(c_prof, bg=pal["card"]), "card")
        prow.pack(fill="x", padx=12, pady=(0, 10))
        self._reg(tk.Label(prow, text="Commander Name:", bg=pal["card"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "card_dim").pack(side="left", padx=(0, 6))
        self.set_cmd_ent = self._entry(prow, width=22)
        self.set_cmd_ent.pack(side="left", ipady=3, padx=(0, 6))
        self._btn(prow, "Save Name", self._save_commander_name_ui, accent=True, padx=9, pady=3).pack(side="left", padx=(0, 14))
        self.set_theme_btn = self._btn(prow, "Theme: Mark 85 Dark", self._toggle_theme_ui, padx=10, pady=3)
        self.set_theme_btn.pack(side="left")

        c_sec = self._card(f, "SECURITY GUARD, LOCK & SYSTEM BEHAVIOR")
        c_sec.pack(fill="x", pady=(0, 8))
        self.set_sec_lbl = self._reg(tk.Label(c_sec, text="", bg=pal["card"], fg=pal["text"], font=px_font(FONT_MONO, 10), justify="left", anchor="w"), "card_text")
        self.set_sec_lbl.pack(fill="x", padx=12, pady=(0, 8))
        r1 = self._reg(tk.Frame(c_sec, bg=pal["card"]), "card")
        r1.pack(fill="x", padx=12, pady=(0, 6))
        self.set_idle_btn = self._btn(r1, "Idle Lock: 5m", lambda: self._set_act("cycle_idle_lock"), padx=9, pady=4)
        self.set_idle_btn.pack(side="left", padx=(0, 6))
        self.set_walk_btn = self._btn(r1, "👁 Walk-Away: 45s", lambda: self._set_act("cycle_walkaway"), padx=9, pady=4)
        self.set_walk_btn.pack(side="left", padx=(0, 6))
        self.set_surf_btn = self._btn(r1, "🛡 Surfer Lock: OFF", lambda: self._set_act("toggle_surfer_lock"), padx=9, pady=4)
        self.set_surf_btn.pack(side="left", padx=(0, 6))
        self._btn(r1, "🔒 Lock Now", lambda: self.ctx.get("lock_jarvis", lambda: None)(), danger=True, padx=9, pady=4).pack(side="left")

        r2 = self._reg(tk.Frame(c_sec, bg=pal["card"]), "card")
        r2.pack(fill="x", padx=12, pady=(0, 6))
        self.set_tray_btn = self._btn(r2, "Tray Close: ON", lambda: self._set_act("toggle_tray_close"), padx=9, pady=4)
        self.set_tray_btn.pack(side="left", padx=(0, 6))
        self.set_start_btn = self._btn(r2, "Win Startup: OFF", lambda: self._set_act("toggle_win_startup"), padx=9, pady=4)
        self.set_start_btn.pack(side="left", padx=(0, 6))
        self.set_vguard_btn = self._btn(r2, "🔊 Voice Guard: OFF", lambda: self._set_act("cycle_voice_guard"), padx=9, pady=4)
        self.set_vguard_btn.pack(side="left")

        r2b = self._reg(tk.Frame(c_sec, bg=pal["card"]), "card")
        r2b.pack(fill="x", padx=12, pady=(0, 10))
        self.set_priv_btn = self._btn(r2b, "🛡 Privacy: CLOUD+LOCAL", lambda: self._set_act("toggle_local_only"), accent=True, padx=9, pady=4)
        self.set_priv_btn.pack(side="left", padx=(0, 6))
        self.set_perm_btn = self._btn(r2b, "Scope: workspace_write", lambda: self._set_act("cycle_permission_mode"), padx=9, pady=4)
        self.set_perm_btn.pack(side="left", padx=(0, 6))
        self._btn(r2b, "↩ Undo Last", lambda: self._set_act("undo_last"), padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(r2b, "Journal / Egress", self._open_privacy_undo_dialog, padx=9, pady=4).pack(side="left")

        c_int = self._card(f, "CONNECTED INTEGRATIONS & BRIDGES")
        c_int.pack(fill="x")
        r3 = self._reg(tk.Frame(c_int, bg=pal["card"]), "card")
        r3.pack(fill="x", padx=12, pady=(4, 10))
        self._btn(r3, "📱 Phone Companion QR", lambda: self.ctx.get("show_phone_qr", lambda: None)(), accent=True, padx=10, pady=5).pack(side="left", padx=(0, 8))
        self.set_tg_btn = self._btn(r3, "✈ Telegram Remote Bot", lambda: self.ctx.get("open_telegram", lambda: None)(), padx=10, pady=5)
        self.set_tg_btn.pack(side="left", padx=(0, 8))
        self._btn(r3, "✉ Gmail SMTP / IMAP Setup", lambda: self.ctx.get("open_gmail_setup", lambda: None)(), padx=10, pady=5).pack(side="left", padx=(0, 8))
        self._btn(r3, "🎙 Enroll Voice", lambda: self.ctx.get("open_voice_enroll", lambda: None)(), padx=10, pady=5).pack(side="left", padx=(0, 8))
        self._btn(r3, "👤 Update Face", lambda: self.ctx.get("update_face", lambda: None)(), padx=10, pady=5).pack(side="left")

    def _set_act(self, key):
        fn = self.ctx.get(key)
        if fn:
            fn()
        self._refresh_sys_security()

    def _save_commander_name_ui(self):
        name = self.set_cmd_ent.get().strip()
        if not name:
            return
        fn = self.ctx.get("set_commander_name")
        if fn:
            fn(name)
        self._refresh_sys_security()

    def _toggle_theme_ui(self):
        fn = self.ctx.get("toggle_theme")
        if fn:
            fn()
        self._refresh_sys_security()

    def _refresh_sys_security(self):
        st = self.ctx["get_state"]()
        settings = st["settings"]
        cname = settings.get("commander_name") or "Muhammad Ali"
        if not self.set_cmd_ent.get().strip():
            self.set_cmd_ent.insert(0, cname)
        pal = self._pal()
        self.set_theme_btn.config(text="Theme: Mark 85 Dark" if pal["mode"] == "dark" else "Theme: Light HUD")
        idle_m = int(settings.get("idle_lock_minutes", 5))
        self.set_idle_btn.config(text=f"Idle Lock: {'OFF' if idle_m <= 0 else str(idle_m) + 'm'}")
        pres_on = bool(settings.get("presence_guard", True))
        walk_s = int(settings.get("walkaway_seconds", 45))
        self.set_walk_btn.config(text=f"👁 Walk-Away: {walk_s}s" if pres_on else "👁 Walk-Away: OFF")
        surf_on = bool(settings.get("surfer_autolock", False))
        self.set_surf_btn.config(text=f"🛡 Surfer Lock: {'ON' if surf_on else 'OFF'}")
        tray_on = bool(settings.get("minimize_to_tray", True))
        self.set_tray_btn.config(text=f"Tray Close: {'ON' if tray_on else 'OFF'}")
        st_on = bool(st.get("win_startup", False))
        self.set_start_btn.config(text=f"Win Startup: {'ON' if st_on else 'OFF'}")
        v_samples = int(st.get("voice_samples", 0))
        v_mode = settings.get("voice_auth_mode", "sensitive" if v_samples > 0 else "off") if v_samples > 0 else "off"
        self.set_vguard_btn.config(text=f"🔊 Voice Guard: {v_mode.upper()}")
        priv = self.ctx.get("privacy_ctrl")
        perm = self.ctx.get("permission_policy")
        undo_m = self.ctx.get("undo_mgr")
        if priv and hasattr(self, "set_priv_btn"):
            ps = priv.status_summary()
            self.set_priv_btn.config(text="🛡 Privacy: LOCAL ONLY" if ps["local_only"] else f"🛡 Privacy: CLOUD+LOCAL ({ps['redactions']} red)")
        if perm and hasattr(self, "set_perm_btn"):
            self.set_perm_btn.config(text=f"Scope: {perm.mode()}")
        u_cnt = len(undo_m.list_entries(limit=50)) if undo_m else 0
        has_face = bool(st.get("face_enrolled"))
        sess = st.get("biometric_session")
        sess_st = sess.status() if sess is not None else {"unlocked": False, "remaining_ttl_s": 0.0}
        b_txt = (
            f"ONNX Ready ({int(sess_st['remaining_ttl_s'])}s TTL)"
            if (st.get("face_ready") and has_face and sess_st.get("unlocked"))
            else ("ONNX Enrolled (Locked)" if (st.get("face_ready") and has_face) else "Not Enrolled / Closed")
        )
        self.set_sec_lbl.config(
            text=f"Biometric Auth: {b_txt}  |  Liveness: Multi-Scale FAS + Challenge  |  Telegram: {'Online' if st.get('telegram_running') else 'Offline'}  |  Undo Stack: {u_cnt}"
        )

    def _open_privacy_undo_dialog(self):
        pal = self._pal()
        win = tk.Toplevel(self.root)
        win.title("JARVIS Privacy Egress & Rollback Journal")
        win.geometry("680x460")
        win.configure(bg=pal["panel"])
        win.transient(self.root)

        tk.Label(win, text="PRIVACY EGRESS & TRANSACTIONAL UNDO JOURNAL", bg=pal["panel"], fg=pal["cyan_bright"],
                 font=px_font(FONT_DISPLAY, 12, "bold")).pack(anchor="w", padx=14, pady=(12, 6))

        split = tk.Frame(win, bg=pal["panel"])
        split.pack(fill="both", expand=True, padx=14, pady=(0, 8))
        split.columnconfigure(0, weight=1)
        split.columnconfigure(1, weight=1)
        split.rowconfigure(0, weight=1)

        left = tk.Frame(split, bg=pal["panel"])
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        tk.Label(left, text="Reversible Rollback Journal:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)).pack(anchor="w")
        undo_lb = tk.Listbox(left, bg=pal["entry"], fg=pal["text"], selectbackground=pal["blue_top"],
                             relief="flat", highlightbackground=pal["edge"], highlightthickness=1, font=px_font(FONT_MONO, 9))
        undo_lb.pack(fill="both", expand=True, pady=(4, 6))

        right = tk.Frame(split, bg=pal["panel"])
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        tk.Label(right, text="Recent Egress / Route Log:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)).pack(anchor="w")
        eg_lb = tk.Listbox(right, bg=pal["entry"], fg=pal["text"], selectbackground=pal["blue_top"],
                           relief="flat", highlightbackground=pal["edge"], highlightthickness=1, font=px_font(FONT_MONO, 9))
        eg_lb.pack(fill="both", expand=True, pady=(4, 6))

        entries_ref = []

        def _populate():
            entries_ref.clear()
            undo_lb.delete(0, tk.END)
            um = self.ctx.get("undo_mgr")
            if um:
                for ent in um.list_entries(limit=30):
                    entries_ref.append(ent)
                    undo_lb.insert(tk.END, f"[{ent['iso_time'][11:]}] {ent['kind']}: {ent['label'][:36]}")
            if not entries_ref:
                undo_lb.insert(tk.END, "No pending undo snapshots.")

            eg_lb.delete(0, tk.END)
            priv = self.ctx.get("privacy_ctrl")
            if priv:
                for ev in priv.recent_events(limit=30):
                    tag = "BLOCKED" if ev["blocked"] else ev["route"].upper()
                    eg_lb.insert(tk.END, f"[{ev['time']}] {tag} {ev['provider']} ({ev['purpose']}) red={ev['redactions']}")

        def _undo_selected():
            um = self.ctx.get("undo_mgr")
            sel = undo_lb.curselection()
            if not um:
                return
            eid = entries_ref[sel[0]]["id"] if sel and sel[0] < len(entries_ref) else None
            res = um.undo_last(entry_id=eid)
            if res.get("ok") and callable(self.ctx.get("reload_state_fn")):
                self.ctx["reload_state_fn"](res.get("restored_paths") or [])
            self.ctx["log"]("Undo: " + res.get("message", ""))
            _populate()
            self._refresh_sys_security()

        bar = tk.Frame(win, bg=pal["panel"])
        bar.pack(fill="x", padx=14, pady=(0, 12))
        self._btn(bar, "↩ Rollback Selected / Latest", _undo_selected, accent=True, padx=10, pady=4).pack(side="left", padx=(0, 6))
        self._btn(bar, "↻ Refresh", _populate, padx=9, pady=4).pack(side="left")
        self._btn(bar, "Close", win.destroy, padx=10, pady=4).pack(side="right")
        _populate()

    # -- Sub: Jobs & Live Planner --
    def _build_sub_jobs_planner(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Jobs & Planner"] = f
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(0, weight=1)

        c_plan = self._card(f, "LIVE MULTI-STEP PLANNER")
        c_plan.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.plan_box = self._textbox(c_plan, height=12)
        self.plan_box.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        p_btns = self._reg(tk.Frame(c_plan, bg=pal["card"]), "card")
        p_btns.pack(fill="x", padx=10, pady=(0, 10))
        self._btn(p_btns, "↻ Refresh", self._refresh_jobs_planner, padx=8, pady=4).pack(side="left", padx=(0, 6))
        self._btn(p_btns, "Clear Plan", self._clear_live_plan_ui, padx=8, pady=4).pack(side="left")

        c_jobs = self._card(f, "BACKGROUND JOB QUEUE & LOGS")
        c_jobs.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.jobs_lb = self._listbox(c_jobs, height=7)
        self.jobs_lb.pack(fill="x", padx=10, pady=(0, 6))
        self.jobs_lb.bind("<<ListboxSelect>>", lambda e: self._show_selected_job_log())
        self.job_log_box = self._textbox(c_jobs, height=7)
        self.job_log_box.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        j_btns = self._reg(tk.Frame(c_jobs, bg=pal["card"]), "card")
        j_btns.pack(fill="x", padx=10, pady=(0, 10))
        self._btn(j_btns, "Run RAG Sync", self._run_rag_job_ui, accent=True, padx=8, pady=4).pack(side="left", padx=(0, 6))
        self._btn(j_btns, "System Scan", self._run_scan_job_ui, padx=8, pady=4).pack(side="left", padx=(0, 6))
        self._btn(j_btns, "Cancel Job", self._cancel_selected_job_ui, danger=True, padx=8, pady=4).pack(side="left")
        self._job_ids_ref = []

    def _clear_live_plan_ui(self):
        lp = self.ctx.get("live_planner")
        if lp:
            lp.clear()
        self._refresh_jobs_planner()

    def _run_rag_job_ui(self):
        fn = self.ctx.get("run_rag_sync_job")
        if callable(fn):
            fn()
        self._refresh_jobs_planner()

    def _run_scan_job_ui(self):
        fn = self.ctx.get("run_system_scan")
        if callable(fn):
            fn()
        self._refresh_jobs_planner()

    def _cancel_selected_job_ui(self):
        jr = self.ctx.get("job_runner")
        sel = self.jobs_lb.curselection() if hasattr(self, "jobs_lb") else ()
        if jr and sel and sel[0] < len(getattr(self, "_job_ids_ref", [])):
            _ok, msg = jr.cancel(self._job_ids_ref[sel[0]])
            self.ctx["log"]("Jobs: " + msg)
        self._refresh_jobs_planner()

    def _show_selected_job_log(self):
        jr = self.ctx.get("job_runner")
        sel = self.jobs_lb.curselection() if hasattr(self, "jobs_lb") else ()
        self.job_log_box.configure(state="normal")
        self.job_log_box.delete("1.0", tk.END)
        if jr and sel and sel[0] < len(getattr(self, "_job_ids_ref", [])):
            job = jr.get_job(self._job_ids_ref[sel[0]])
            if job:
                self.job_log_box.insert(tk.END, f"[{job['status'].upper()}] {job['label']}\n")
                if job.get("error"):
                    self.job_log_box.insert(tk.END, f"ERROR: {job['error']}\n")
                self.job_log_box.insert(tk.END, "\n".join(job.get("logs") or ["(no logs yet)"]))
        self.job_log_box.configure(state="disabled")

    def _refresh_jobs_planner(self):
        lp = self.ctx.get("live_planner")
        self.plan_box.configure(state="normal")
        self.plan_box.delete("1.0", tk.END)
        if lp:
            st = lp.get_state()
            if st.get("steps"):
                self.plan_box.insert(tk.END, f"Goal: {st.get('title')}\n\n")
                sym = {"pending": "[ ]", "in_progress": "[~]", "done": "[OK]", "failed": "[ERR]"}
                for s in st["steps"]:
                    note = f" — {s['note']}" if s.get("note") else ""
                    self.plan_box.insert(tk.END, f"{sym.get(s['status'], '[ ]')} {s['title']}{note}\n")
            else:
                self.plan_box.insert(tk.END, "No active multi-step execution plan.\nRun a multi-step tool query or routine to view live steps here.")
        self.plan_box.configure(state="disabled")

        jr = self.ctx.get("job_runner")
        self.jobs_lb.delete(0, tk.END)
        self._job_ids_ref = []
        if jr:
            jobs = jr.list_jobs(limit=20)
            for j in jobs:
                self._job_ids_ref.append(j["id"])
                el = f"{j['elapsed_s']}s" if j.get("elapsed_s") is not None else "--"
                self.jobs_lb.insert(tk.END, f"[{j['status'].upper()}] {j['label']} ({el})")
            if jobs:
                self.jobs_lb.selection_set(0)
                self._show_selected_job_log()
        if not self._job_ids_ref:
            self.jobs_lb.insert(tk.END, "  No background jobs recorded yet.")
            self.job_log_box.configure(state="normal")
            self.job_log_box.delete("1.0", tk.END)
            self.job_log_box.configure(state="disabled")

    # -- Sub: Tasks & Habits --
    def _build_sub_tasks_habits(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Tasks & Habits"] = f

        split = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        split.pack(fill="both", expand=True)
        split.columnconfigure(0, weight=1)
        split.columnconfigure(1, weight=1)
        split.rowconfigure(0, weight=1)

        # Left: Full Tasks Manager
        c_t = self._card(split, "TASKS MANAGER")
        c_t.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.tasks_lb = self._listbox(c_t, height=11)
        self.tasks_lb.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        t_add = self._reg(tk.Frame(c_t, bg=pal["card"]), "card")
        t_add.pack(fill="x", padx=10, pady=(0, 6))
        self.task_add_ent = self._entry(t_add)
        self.task_add_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.task_add_ent.bind("<Return>", lambda e: self._add_task_ui())
        self._btn(t_add, "+ Add Task", self._add_task_ui, accent=True, padx=9, pady=4).pack(side="left", padx=(6, 0))

        t_btns = self._reg(tk.Frame(c_t, bg=pal["card"]), "card")
        t_btns.pack(fill="x", padx=10, pady=(0, 10))
        self._btn(t_btns, "✔ Toggle Done", self._toggle_task_ui, accent=True, padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(t_btns, "🗑 Delete", self._delete_task_ui, danger=True, padx=9, pady=4).pack(side="left")

        # Right: Habits Tracker
        c_h = self._card(split, "DAILY HABITS & STREAKS")
        c_h.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.habits_lb = self._listbox(c_h, height=11)
        self.habits_lb.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        ctrl = self._reg(tk.Frame(c_h, bg=pal["card"]), "card")
        ctrl.pack(fill="x", padx=10, pady=(0, 6))
        self.habit_ent = self._entry(ctrl)
        self.habit_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.habit_ent.bind("<Return>", lambda e: self._add_habit())
        self._btn(ctrl, "+ Add Habit", self._add_habit, accent=True, padx=9, pady=4).pack(side="left", padx=(6, 0))

        btns = self._reg(tk.Frame(c_h, bg=pal["card"]), "card")
        btns.pack(fill="x", padx=10, pady=(0, 10))
        self._btn(btns, "✔ Mark Done Today", self._done_habit, accent=True, padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(btns, "🗑 Delete Habit", self._delete_habit, danger=True, padx=9, pady=4).pack(side="left")

    def _refresh_tasks_ui(self):
        tlist = self.ctx["get_state"]()["tasks"]
        self.tasks_lb.delete(0, tk.END)
        if not tlist:
            self.tasks_lb.insert(tk.END, "  No tasks yet. Add one below.")
            return
        for t in tlist:
            mark = "✔" if t.get("done") else "○"
            pri = "[HIGH] " if t.get("priority") == "high" else ""
            due = f" (due {t['due']})" if t.get("due") else ""
            self.tasks_lb.insert(tk.END, f"  {mark}  {pri}{t.get('text', '')}{due}  [{t.get('time', '')}]")

    def _add_task_ui(self):
        txt = self.task_add_ent.get().strip()
        if not txt:
            return
        fn = self.ctx.get("add_task")
        if fn:
            fn(txt)
        self.task_add_ent.delete(0, tk.END)
        self._refresh_tasks_ui()

    def _toggle_task_ui(self):
        sel = self.tasks_lb.curselection()
        tlist = self.ctx["get_state"]()["tasks"]
        if not sel or sel[0] >= len(tlist):
            return
        tlist[sel[0]]["done"] = not tlist[sel[0]].get("done", False)
        if self.ctx.get("save_tasks"):
            self.ctx["save_tasks"]()
        if self.ctx.get("refresh_tasks"):
            self.ctx["refresh_tasks"]()
        self._refresh_tasks_ui()

    def _delete_task_ui(self):
        sel = self.tasks_lb.curselection()
        tlist = self.ctx["get_state"]()["tasks"]
        if not sel or sel[0] >= len(tlist):
            return
        tlist.pop(sel[0])
        if self.ctx.get("save_tasks"):
            self.ctx["save_tasks"]()
        if self.ctx.get("refresh_tasks"):
            self.ctx["refresh_tasks"]()
        self._refresh_tasks_ui()

    def _refresh_habits(self):
        habits = self.ctx["load_json"]("habits.json", {})
        today = datetime.date.today().isoformat()
        self._habit_keys = list(habits.keys())
        self.habits_lb.delete(0, tk.END)
        if not self._habit_keys:
            self.habits_lb.insert(tk.END, "  No habits yet. Add one below (e.g., Exercise, Reading).")
            return
        for k in self._habit_keys:
            dates = habits.get(k, [])
            st = _streak(dates)
            mark = "✔ Done today" if today in dates else "○ Pending"
            self.habits_lb.insert(tk.END, f"  {mark}  |  {k}  —  {st} day streak")

    def _add_habit(self):
        name = self.habit_ent.get().strip().lower()
        if not name:
            return
        habits = self.ctx["load_json"]("habits.json", {})
        habits.setdefault(name, [])
        self.ctx["save_json"]("habits.json", habits)
        self.habit_ent.delete(0, tk.END)
        self._refresh_habits()

    def _done_habit(self):
        sel = self.habits_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_habit_keys", [])):
            return
        key = self._habit_keys[sel[0]]
        habits = self.ctx["load_json"]("habits.json", {})
        today = datetime.date.today().isoformat()
        if today not in habits.get(key, []):
            habits.setdefault(key, []).append(today)
            self.ctx["save_json"]("habits.json", habits)
        self._refresh_habits()

    def _delete_habit(self):
        sel = self.habits_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_habit_keys", [])):
            return
        key = self._habit_keys[sel[0]]
        habits = self.ctx["load_json"]("habits.json", {})
        habits.pop(key, None)
        self.ctx["save_json"]("habits.json", habits)
        self._refresh_habits()

    # -- Sub: Schedule & Focus --
    def _build_sub_schedule(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Schedule & Focus"] = f

        ftop = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        ftop.pack(fill="x", pady=(0, 6))
        self.focus_lbl = self._reg(tk.Label(ftop, text="", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 12, "bold")), "panel_cyan")
        self.focus_lbl.pack(side="left")
        self._btn(ftop, "+15m Log", lambda: self._log_focus_ui(15), padx=8, pady=3).pack(side="right", padx=(6, 0))
        self._btn(ftop, "▶ Start 25m Focus", self._start_focus_25, accent=True, padx=8, pady=3).pack(side="right")

        self.sched_lb = self._listbox(f, height=7)
        self.sched_lb.pack(fill="both", expand=True, pady=(0, 8))

        addrow = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        addrow.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(addrow, text="Block:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        self.sched_title_ent = self._entry(addrow)
        self.sched_title_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self._reg(tk.Label(addrow, text="Time:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(8, 4))
        self.sched_time_ent = self._entry(addrow, width=12)
        self.sched_time_ent.pack(side="left", ipady=4)
        self.sched_time_ent.bind("<Return>", lambda e: self._add_schedule_item())
        self._btn(addrow, "+ Schedule", self._add_schedule_item, accent=True, padx=10, pady=4).pack(side="left", padx=(6, 0))

        btns = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        btns.pack(fill="x", pady=(0, 8))
        self._btn(btns, "Remove Selected", self._remove_schedule_item, danger=True, padx=10, pady=4).pack(side="left", padx=(0, 6))
        self._btn(btns, "Clear Today", self._clear_schedule_today, danger=True, padx=10, pady=4).pack(side="left")

        c_brief = self._card(f, "SCHEDULED BRIEFINGS, QUIET HOURS & SMART BLOCKERS")
        c_brief.pack(fill="x")
        b_row1 = self._reg(tk.Frame(c_brief, bg=pal["card"]), "card")
        b_row1.pack(fill="x", padx=10, pady=(2, 6))
        self.morn_btn = self._btn(b_row1, "Morning: OFF", lambda: self._toggle_briefing_sched("morning"), padx=8, pady=4)
        self.morn_btn.pack(side="left", padx=(0, 4))
        self.morn_time_ent = self._entry(b_row1, width=7)
        self.morn_time_ent.pack(side="left", padx=(0, 8), ipady=3)
        self.eve_btn = self._btn(b_row1, "Evening: OFF", lambda: self._toggle_briefing_sched("evening"), padx=8, pady=4)
        self.eve_btn.pack(side="left", padx=(0, 4))
        self.eve_time_ent = self._entry(b_row1, width=7)
        self.eve_time_ent.pack(side="left", padx=(0, 8), ipady=3)
        self.qh_btn = self._btn(b_row1, "Quiet Hours: OFF", self._toggle_quiet_hours_ui, padx=8, pady=4)
        self.qh_btn.pack(side="left", padx=(0, 4))
        self.qh_range_ent = self._entry(b_row1, width=12)
        self.qh_range_ent.pack(side="left", ipady=3)

        b_row2 = self._reg(tk.Frame(c_brief, bg=pal["card"]), "card")
        b_row2.pack(fill="x", padx=10, pady=(0, 8))
        self._btn(b_row2, "Save Times", self._save_briefing_times_ui, accent=True, padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(b_row2, "☀ Morning Brief", lambda: self.ctx.get("run_morning_briefing", lambda: None)(), padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(b_row2, "🌙 Evening Wrap-Up", lambda: self.ctx.get("run_evening_briefing", lambda: None)(), padx=9, pady=4).pack(side="left", padx=(0, 6))
        self._btn(b_row2, "⚠ Check Blockers", self._check_blockers_ui, padx=9, pady=4).pack(side="left")
        self.blocker_lbl = self._reg(tk.Label(c_brief, text="", bg=pal["card"], fg=pal["dim"], font=px_font(FONT_MONO, 9), anchor="w", justify="left"), "card_dim")
        self.blocker_lbl.pack(fill="x", padx=10, pady=(0, 8))

    def _toggle_briefing_sched(self, kind):
        st = self.ctx["load_json"]("settings.json", {})
        bs = dict(st.get("briefing_schedule") or {})
        k = f"{kind}_enabled"
        bs[k] = not bool(bs.get(k, False))
        st["briefing_schedule"] = bs
        self.ctx["save_json"]("settings.json", st)
        self._save_briefing_times_ui()

    def _toggle_quiet_hours_ui(self):
        st = self.ctx["load_json"]("settings.json", {})
        qh = dict(st.get("quiet_hours") or {})
        qh["enabled"] = not bool(qh.get("enabled", False))
        st["quiet_hours"] = qh
        self.ctx["save_json"]("settings.json", st)
        self._save_briefing_times_ui()

    def _save_briefing_times_ui(self):
        st = self.ctx["load_json"]("settings.json", {})
        bs = dict(st.get("briefing_schedule") or {})
        if hasattr(self, "morn_time_ent") and self.morn_time_ent.get().strip():
            bs["morning_time"] = self.morn_time_ent.get().strip()
        if hasattr(self, "eve_time_ent") and self.eve_time_ent.get().strip():
            bs["evening_time"] = self.eve_time_ent.get().strip()
        st["briefing_schedule"] = bs

        qh = dict(st.get("quiet_hours") or {})
        if hasattr(self, "qh_range_ent") and "-" in self.qh_range_ent.get():
            parts = [p.strip() for p in self.qh_range_ent.get().split("-", 1)]
            if len(parts) == 2 and parts[0] and parts[1]:
                qh["start"], qh["end"] = parts[0], parts[1]
        st["quiet_hours"] = qh
        self.ctx["save_json"]("settings.json", st)
        self.ctx["log"]("Briefings & Quiet Hours settings saved.")
        self._refresh_schedule()

    def _check_blockers_ui(self):
        pro = self.ctx["get_state"]()["proactive"]
        hits = pro.evaluate_blockers(emit=False)
        if not hits:
            self.blocker_lbl.config(text="Blockers: Clear (no calendar clashes, overdue tasks, or failed jobs)")
            self.ctx["log"]("Smart Blockers: All clear.")
        else:
            self.blocker_lbl.config(text="Blockers: " + " | ".join(h["message"][:70] for h in hits[:2]))
            for h in hits[:3]:
                self.ctx["log"]("Blocker: " + h["message"])

    def _refresh_schedule(self):
        today = datetime.date.today().isoformat()
        fdata = self.ctx["load_json"]("focus_stats.json", {"sessions": []})
        mins = sum(int(s.get("minutes", 0)) for s in fdata.get("sessions", []) if s.get("date") == today)
        self.focus_lbl.config(text=f"Today's Focus: {mins} min ({mins/60.0:.2f} hrs)")

        sched = self.ctx["load_json"]("schedule.json", {})
        items = sched.get(today, [])
        self.sched_lb.delete(0, tk.END)
        if not items:
            self.sched_lb.insert(tk.END, "  No time-blocks scheduled today.")
        else:
            for it in items:
                self.sched_lb.insert(tk.END, f"  [{it.get('slot', '--')}]  {it.get('title', '')}")

        if hasattr(self, "morn_btn"):
            st = self.ctx["load_json"]("settings.json", {})
            bs = st.get("briefing_schedule") or {}
            qh = st.get("quiet_hours") or {}
            self.morn_btn.config(text=f"Morning: {'ON' if bs.get('morning_enabled') else 'OFF'}")
            self.eve_btn.config(text=f"Evening: {'ON' if bs.get('evening_enabled') else 'OFF'}")
            self.qh_btn.config(text=f"Quiet Hours: {'ON' if qh.get('enabled') else 'OFF'}")
            self.morn_time_ent.delete(0, tk.END)
            self.morn_time_ent.insert(0, bs.get("morning_time") or "08:30")
            self.eve_time_ent.delete(0, tk.END)
            self.eve_time_ent.insert(0, bs.get("evening_time") or "19:00")
            self.qh_range_ent.delete(0, tk.END)
            self.qh_range_ent.insert(0, f"{qh.get('start') or '22:00'}-{qh.get('end') or '07:00'}")
            pro = self.ctx["get_state"]()["proactive"]
            hits = pro.evaluate_blockers(emit=False)
            self.blocker_lbl.config(
                text=("Blockers: " + " | ".join(h["message"][:70] for h in hits[:2])) if hits else "Blockers: Clear"
            )

    def _log_focus_ui(self, minutes, label="Dashboard focus"):
        data = self.ctx["load_json"]("focus_stats.json", {"sessions": []})
        data.setdefault("sessions", []).append({
            "date": datetime.date.today().isoformat(),
            "minutes": int(minutes),
            "label": label,
            "time": time.strftime("%I:%M %p"),
        })
        self.ctx["save_json"]("focus_stats.json", data)
        self._refresh_schedule()

    def _start_focus_25(self):
        self.ctx["add_reminder"](time.time() + 25 * 60, "Focus timer (25 min) complete. Great work!", kind="focus")
        self._log_focus_ui(25, "25m focus timer")
        self.ctx["refresh_info"]()
        self.ctx["log"]("Jarvis: Started 25 minute focus timer.")

    def _add_schedule_item(self):
        title = self.sched_title_ent.get().strip()
        slot = self.sched_time_ent.get().strip().upper() or "ANYTIME"
        if not title:
            return
        today = datetime.date.today().isoformat()
        sched = self.ctx["load_json"]("schedule.json", {})
        sched.setdefault(today, []).append({"slot": slot, "title": title})
        self.ctx["save_json"]("schedule.json", sched)
        self.sched_title_ent.delete(0, tk.END)
        self.sched_time_ent.delete(0, tk.END)
        self._refresh_schedule()

    def _remove_schedule_item(self):
        sel = self.sched_lb.curselection()
        if not sel:
            return
        today = datetime.date.today().isoformat()
        sched = self.ctx["load_json"]("schedule.json", {})
        items = sched.get(today, [])
        if 0 <= sel[0] < len(items):
            items.pop(sel[0])
            sched[today] = items
            self.ctx["save_json"]("schedule.json", sched)
        self._refresh_schedule()

    def _clear_schedule_today(self):
        today = datetime.date.today().isoformat()
        sched = self.ctx["load_json"]("schedule.json", {})
        sched[today] = []
        self.ctx["save_json"]("schedule.json", sched)
        self._refresh_schedule()

    # -- Sub: Routines --
    def _build_sub_routines(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Routines"] = f
        self._routine_items = []

        split = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        split.pack(fill="both", expand=True)
        split.columnconfigure(0, weight=2)
        split.columnconfigure(1, weight=3)
        split.rowconfigure(0, weight=1)

        left = self._reg(tk.Frame(split, bg=pal["panel"]), "panel")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        self.routines_lb = self._listbox(left, height=11)
        self.routines_lb.pack(fill="both", expand=True, pady=(0, 6))
        self.routines_lb.bind("<<ListboxSelect>>", lambda e: self._load_selected_routine())

        lbtns = self._reg(tk.Frame(left, bg=pal["panel"]), "panel")
        lbtns.pack(fill="x")
        self._btn(lbtns, "▶ Run", self._run_selected_routine, accent=True, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(lbtns, "+ New", self._new_routine_form, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(lbtns, "🗑 Delete", self._delete_selected_routine, danger=True, padx=9, pady=4).pack(side="left")

        right = self._reg(tk.Frame(split, bg=pal["panel"]), "panel")
        right.grid(row=0, column=1, sticky="nsew")
        self._reg(tk.Label(right, text="Routine Name:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(anchor="w")
        self.rt_name_ent = self._entry(right)
        self.rt_name_ent.pack(fill="x", pady=(1, 5), ipady=3)

        self._reg(tk.Label(right, text="Voice Triggers (comma-separated):", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(anchor="w")
        self.rt_trig_ent = self._entry(right)
        self.rt_trig_ent.pack(fill="x", pady=(1, 5), ipady=3)

        self._reg(tk.Label(right, text="Steps (one Jarvis command per line):", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9)), "panel_dim").pack(anchor="w")
        self.rt_steps_txt = self._editor(right, height=6)
        self.rt_steps_txt.pack(fill="both", expand=True, pady=(1, 5))

        presets = self._reg(tk.Frame(right, bg=pal["panel"]), "panel")
        presets.pack(fill="x", pady=(0, 5))
        for lbl, cmd in (("+ VS Code", "open vs code"), ("+ Focus 25m", "start focus 25"),
                         ("+ Dim 20%", "set brightness 20"), ("+ Lock Vault", "lock all projects")):
            self._btn(presets, lbl, lambda c=cmd: self._append_routine_step(c), padx=6, pady=2).pack(side="left", padx=(0, 4))

        rbtns = self._reg(tk.Frame(right, bg=pal["panel"]), "panel")
        rbtns.pack(fill="x")
        self._btn(rbtns, "💾 Save Routine", self._save_routine_form, accent=True, padx=10, pady=4).pack(side="left")

    def _append_routine_step(self, step_cmd):
        cur = self.rt_steps_txt.get("1.0", tk.END).strip()
        self.rt_steps_txt.delete("1.0", tk.END)
        self.rt_steps_txt.insert("1.0", (cur + "\n" + step_cmd).strip() if cur else step_cmd)

    def _new_routine_form(self):
        self.rt_name_ent.delete(0, tk.END)
        self.rt_trig_ent.delete(0, tk.END)
        self.rt_steps_txt.delete("1.0", tk.END)
        self.rt_name_ent.focus_set()

    def _refresh_routines(self):
        mgr = self.ctx.get("routine_mgr")
        if not mgr:
            return
        items = mgr.list_routines()
        self._routine_items = items
        self.routines_lb.delete(0, tk.END)
        if not items:
            self.routines_lb.insert(tk.END, "  No routines saved yet.")
            return
        for r in items:
            n_steps = len(r.get("steps") or [])
            runs = int(r.get("run_count", 0))
            self.routines_lb.insert(tk.END, f"  ⚡ {r['name']}  ({n_steps} steps • {runs}x)")
        self.routines_lb.selection_set(0)
        self._load_selected_routine()

    def _load_selected_routine(self):
        sel = self.routines_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_routine_items", [])):
            return
        r = self._routine_items[sel[0]]
        self.rt_name_ent.delete(0, tk.END)
        self.rt_name_ent.insert(0, r.get("name", ""))
        self.rt_trig_ent.delete(0, tk.END)
        self.rt_trig_ent.insert(0, ", ".join(r.get("triggers") or []))
        self.rt_steps_txt.delete("1.0", tk.END)
        self.rt_steps_txt.insert("1.0", "\n".join(r.get("steps") or []))

    def _save_routine_form(self):
        mgr = self.ctx.get("routine_mgr")
        if not mgr:
            return
        ok, msg = mgr.save_routine(self.rt_name_ent.get().strip(), self.rt_trig_ent.get().strip(), self.rt_steps_txt.get("1.0", tk.END).strip())
        self.ctx["log"]("Routines: " + msg)
        if not ok:
            messagebox.showwarning("Routines", msg, parent=self.root)
            return
        self._refresh_routines()

    def _delete_selected_routine(self):
        mgr = self.ctx.get("routine_mgr")
        sel = self.routines_lb.curselection()
        if not mgr or not sel or sel[0] >= len(getattr(self, "_routine_items", [])):
            return
        name = self._routine_items[sel[0]]["name"]
        if not messagebox.askyesno("Delete Routine", f"Delete routine '{name}'?", parent=self.root):
            return
        ok, msg = mgr.delete_routine(name)
        self.ctx["log"]("Routines: " + msg)
        self._new_routine_form()
        self._refresh_routines()

    def _run_selected_routine(self):
        mgr = self.ctx.get("routine_mgr")
        run_fn = self.ctx.get("run_routine")
        sel = self.routines_lb.curselection()
        if not mgr or not run_fn or not sel or sel[0] >= len(getattr(self, "_routine_items", [])):
            return
        name = self._routine_items[sel[0]]["name"]
        threading.Thread(target=lambda: run_fn(name), daemon=True).start()

    # -- Sub: Expenses --
    def _build_sub_expenses(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Expenses"] = f

        self.exp_sum_lbl = self._reg(tk.Label(f, text="", bg=pal["panel"], fg=pal["cyan_bright"], font=px_font(FONT_DISPLAY, 12, "bold"), anchor="w"), "panel_cyan")
        self.exp_sum_lbl.pack(fill="x", pady=(0, 2))
        self.exp_cat_lbl = self._reg(tk.Label(f, text="", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 9), anchor="w"), "panel_dim")
        self.exp_cat_lbl.pack(fill="x", pady=(0, 6))

        self.exp_lb = self._listbox(f, height=10)
        self.exp_lb.pack(fill="both", expand=True, pady=(0, 8))

        r1 = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        r1.pack(fill="x", pady=(0, 6))
        self._reg(tk.Label(r1, text="Amount:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        self.exp_amt_ent = self._entry(r1, width=10)
        self.exp_amt_ent.pack(side="left", ipady=4)
        self._reg(tk.Label(r1, text="Note:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(8, 4))
        self.exp_note_ent = self._entry(r1)
        self.exp_note_ent.pack(side="left", fill="x", expand=True, ipady=4)
        self.exp_note_ent.bind("<Return>", lambda e: self._add_expense_ui())
        self._btn(r1, "+ Add Expense", self._add_expense_ui, accent=True, padx=10, pady=4).pack(side="left", padx=(6, 0))

        r2 = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        r2.pack(fill="x")
        self._reg(tk.Label(r2, text="Monthly Budget:", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10)), "panel_dim").pack(side="left", padx=(0, 4))
        self.exp_bud_ent = self._entry(r2, width=12)
        self.exp_bud_ent.pack(side="left", ipady=4)
        self._btn(r2, "Set Budget", self._set_budget_ui, padx=8, pady=4).pack(side="left", padx=(6, 0))
        self._btn(r2, "Undo Last", self._undo_expense_ui, danger=True, padx=8, pady=4).pack(side="right")

    def _refresh_expenses(self):
        data = self.ctx["load_json"]("expenses.json", {})
        items = data.get("items", [])
        budget = data.get("budget")
        today = datetime.date.today()
        ym = (today.year, today.month)
        today_iso = today.isoformat()

        today_tot, month_tot, cats = 0.0, 0.0, {}
        for it in items:
            try:
                d = datetime.date.fromisoformat(it.get("date", ""))
            except Exception:
                continue
            amt = float(it.get("amount", 0))
            if it.get("date") == today_iso:
                today_tot += amt
            if (d.year, d.month) == ym:
                month_tot += amt
                cat = it.get("category") or _category_for(it.get("note", ""))
                cats[cat] = cats.get(cat, 0.0) + amt

        if budget:
            left = float(budget) - month_tot
            btxt = f"Budget: Rs {_fmt_num(budget)} (Left: Rs {_fmt_num(left)})"
            col = self._pal()["red"] if left < 0 else (self._pal()["amber"] if month_tot > 0.8 * float(budget) else self._pal()["cyan_bright"])
        else:
            btxt = "Budget: Not set"
            col = self._pal()["cyan_bright"]

        self.exp_sum_lbl.config(text=f"Today: Rs {_fmt_num(today_tot)}  |  Month: Rs {_fmt_num(month_tot)}  |  {btxt}", fg=col)
        ctext = ", ".join(f"{k}: {_fmt_num(v)}" for k, v in sorted(cats.items(), key=lambda kv: kv[1], reverse=True))
        self.exp_cat_lbl.config(text="Categories: " + (ctext or "none this month"))

        self.exp_lb.delete(0, tk.END)
        if not items:
            self.exp_lb.insert(tk.END, "  No expenses recorded yet.")
        else:
            for it in reversed(items[-40:]):
                cat = it.get("category") or _category_for(it.get("note", ""))
                self.exp_lb.insert(tk.END, f"  {it.get('date', '')}  |  Rs {_fmt_num(it.get('amount', 0))}  [{cat}]  {it.get('note', '')}")

    def _add_expense_ui(self):
        raw = self.exp_amt_ent.get().strip().replace(",", "")
        try:
            amt = float(raw)
            if amt <= 0:
                return
        except Exception:
            return
        note = self.exp_note_ent.get().strip() or "other"
        data = self.ctx["load_json"]("expenses.json", {})
        data.setdefault("items", []).append({
            "date": datetime.date.today().isoformat(),
            "amount": amt,
            "note": note,
            "category": _category_for(note),
        })
        self.ctx["save_json"]("expenses.json", data)
        self.exp_amt_ent.delete(0, tk.END)
        self.exp_note_ent.delete(0, tk.END)
        self._refresh_expenses()

    def _set_budget_ui(self):
        raw = self.exp_bud_ent.get().strip().replace(",", "")
        try:
            b = float(raw)
            if b <= 0:
                return
        except Exception:
            return
        data = self.ctx["load_json"]("expenses.json", {})
        data["budget"] = b
        self.ctx["save_json"]("expenses.json", data)
        self.exp_bud_ent.delete(0, tk.END)
        self._refresh_expenses()

    def _undo_expense_ui(self):
        data = self.ctx["load_json"]("expenses.json", {})
        if data.get("items"):
            data["items"].pop()
            self.ctx["save_json"]("expenses.json", data)
            self._refresh_expenses()

    # -- Sub: Project Vault --
    def _build_sub_vault(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Project Vault"] = f

        self.vault_info_lbl = self._reg(tk.Label(f, text="Face-Only AES/DPAPI Encrypted Project Vault", bg=pal["panel"], fg=pal["dim"], font=px_font(FONT_MONO, 10), anchor="w"), "panel_dim")
        self.vault_info_lbl.pack(fill="x", pady=(0, 6))

        self.vault_lb = self._listbox(f, height=12)
        self.vault_lb.pack(fill="both", expand=True, pady=(0, 8))

        btns = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        btns.pack(fill="x")
        self._btn(btns, "+ Protect Folder", self._vault_protect, accent=True, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(btns, "🔓 Unlock (Face)", self._vault_unlock, accent=True, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(btns, "🔒 Lock Selected", self._vault_lock_one, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(btns, "🔒 Lock All", self._vault_lock_all, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(btns, "📂 Open", self._vault_open_folder, padx=9, pady=4).pack(side="left")

    def _refresh_vault(self):
        items = self.ctx["project_vault"].list_summary()
        self._vault_items = items
        self.vault_lb.delete(0, tk.END)
        if not items:
            self.vault_lb.insert(tk.END, "  No protected projects yet. Click '+ Protect Folder' to encrypt one.")
            return
        for it in items:
            badge = "🔒 LOCKED  " if it["locked"] else "🔓 UNLOCKED"
            self.vault_lb.insert(tk.END, f"  [{badge}]  {it['name']}   —   {it['path']}")

    def _vault_protect(self):
        folder = filedialog.askdirectory(title="Select Project Folder to Encrypt & Lock", parent=self.root) or ""
        if not folder:
            return
        vault = self.ctx["project_vault"]
        ok_safe, err = vault.is_safe_target(folder)
        if not ok_safe:
            messagebox.showwarning("Project Vault", err, parent=self.root)
            return
        if not messagebox.askyesno("Confirm Project Lock", f"Encrypt and lock '{os.path.basename(folder)}' into Project Vault?\n\nPlaintext folder will be replaced by an encrypted .jvault archive.", parent=self.root):
            return

        def _run():
            ok, msg = vault.register_and_lock(folder)
            self.ctx["log"]("Project Vault: " + msg)
            if ok and self.ctx.get("rag"):
                try:
                    self.ctx["rag"].sync()
                except Exception:
                    pass
            try:
                self.root.after(0, self._refresh_vault)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _vault_unlock(self):
        sel = self.vault_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_vault_items", [])):
            return
        item = self._vault_items[sel[0]]
        if not item["locked"]:
            self.ctx["log"](f"Project Vault: {item['name']} is already unlocked.")
            return
        self.vault_info_lbl.config(text=f"Look at camera to verify face for '{item['name']}'...")

        def _run():
            ok_face = self.ctx["verify_face"](self.ctx["speak"])
            st = self.ctx["get_state"]()
            sess = st.get("biometric_session")
            if not ok_face or (sess is not None and not sess.is_unlocked()):
                msg = self.ctx["face_diag"].get("msg") or "ONNX biometric verification failed."
                self.ctx["log"](f"Project Vault: Access denied for {item['name']} ({msg}).")
                try:
                    self.root.after(0, lambda: self.vault_info_lbl.config(text=f"Denied: {msg}"))
                except Exception:
                    pass
                return
            ok, res = self.ctx["project_vault"].unlock_project(item["name"])
            self.ctx["log"](f"Project Vault: {'Unlocked ' + item['name'] if ok else res}")
            try:
                self.root.after(0, lambda: (
                    self.vault_info_lbl.config(text=f"Unlocked {item['name']} (auto-relocks on exit)"),
                    self._refresh_vault(),
                ))
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()

    def _vault_lock_one(self):
        sel = self.vault_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_vault_items", [])):
            return
        item = self._vault_items[sel[0]]
        ok, msg = self.ctx["project_vault"].lock_project(item["name"])
        self.ctx["log"]("Project Vault: " + msg)
        self._refresh_vault()

    def _vault_lock_all(self):
        vault = self.ctx["project_vault"]
        cnt = 0
        for it in vault.list_summary():
            if not it["locked"]:
                if vault.lock_project(it["name"])[0]:
                    cnt += 1
        self.ctx["log"](f"Project Vault: Locked {cnt} project(s).")
        self._refresh_vault()

    def _vault_open_folder(self):
        sel = self.vault_lb.curselection()
        if not sel or sel[0] >= len(getattr(self, "_vault_items", [])):
            return
        item = self._vault_items[sel[0]]
        if item["locked"]:
            messagebox.showinfo("Project Vault", f"'{item['name']}' is locked. Click 'Unlock (Face)' first.", parent=self.root)
            return
        if os.path.isdir(item["path"]):
            try:
                os.startfile(item["path"])
            except Exception:
                pass

    # -- Sub: Security Audit Log (Numeric Scores Only — No Images Stored) --
    def _build_sub_alerts(self, body):
        pal = self._pal()
        f = self._reg(tk.Frame(body, bg=pal["panel"]), "panel")
        self._settings_sub_frames["Security Alerts"] = f

        split = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        split.pack(fill="both", expand=True, pady=(0, 8))
        split.columnconfigure(0, weight=1)
        split.columnconfigure(1, weight=1)
        split.rowconfigure(0, weight=1)

        self.alerts_lb = self._listbox(split, height=11)
        self.alerts_lb.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.alerts_lb.bind("<<ListboxSelect>>", lambda e: self._preview_selected_alert())

        pbox = self._reg(tk.Frame(split, bg=pal["entry"], highlightbackground=pal["edge"], highlightthickness=1), "listbox")
        pbox.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.alert_preview_lbl = self._reg(
            tk.Label(
                pbox,
                text="Select an audit event to inspect\ntimestamp, stage, reason & numeric scores.",
                bg=pal["entry"],
                fg=pal["text"],
                font=px_font(FONT_MONO, 10),
                justify="left",
                anchor="nw",
            ),
            "bg_text",
        )
        self.alert_preview_lbl.pack(fill="both", expand=True, padx=10, pady=10)

        btns = self._reg(tk.Frame(f, bg=pal["panel"]), "panel")
        btns.pack(fill="x")
        self._btn(btns, "↻ Refresh", self._refresh_alerts, padx=9, pady=4).pack(side="left", padx=(0, 5))
        self._btn(btns, "📂 Open Logs Folder", self._open_alerts_dir, padx=9, pady=4).pack(side="left")

    def _alerts_dir(self):
        return os.path.join(self.ctx["base_dir"], ".jarvis_logs")

    def _refresh_alerts(self):
        st = self.ctx["get_state"]()
        audit = st.get("biometric_audit")
        events = audit.read_recent(limit=60) if audit is not None else []
        self._alert_events = events
        self.alerts_lb.delete(0, tk.END)
        if not events:
            self.alerts_lb.insert(tk.END, "  No biometric audit events recorded yet.")
            self.alert_preview_lbl.config(image="", text="Append-only numeric audit log (no camera photos stored).")
            return
        for ev in events:
            ts = str(ev.get("ts_utc", ""))[:19].replace("T", " ")
            label = f"  [{ev.get('event', '')}] {ts} | S:{ev.get('stage', '')} | {ev.get('reason', '')}"
            self.alerts_lb.insert(tk.END, label)
        self.alerts_lb.selection_set(0)
        self._preview_selected_alert()

    def _preview_selected_alert(self):
        sel = self.alerts_lb.curselection()
        events = getattr(self, "_alert_events", [])
        if not sel or sel[0] >= len(events):
            return
        ev = events[sel[0]]
        lines = [
            f"Timestamp : {ev.get('ts_utc', '')}",
            f"Event     : {ev.get('event', '')}",
            f"Stage     : {ev.get('stage', '')}",
            f"Reason    : {ev.get('reason', '')}",
            "",
            "Numeric Scores (zero images retained):",
        ]
        for k, v in sorted((ev.get("scores") or {}).items()):
            lines.append(f"  {k}: {v}")
        self.alert_preview_lbl.config(image="", text="\n".join(lines))

    def _open_alerts_dir(self):
        adir = self._alerts_dir()
        os.makedirs(adir, exist_ok=True)
        try:
            os.startfile(adir)
        except Exception:
            pass
