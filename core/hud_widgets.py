"""Complete Mark 85 HUD Canvas layout, interactive panels, animated Holographic Core, and live audio waveform."""
import datetime
import math
import time
import tkinter as tk
from core.hud_theme import FONT_DISPLAY, FONT_MONO, FONT_UI, MARK_LABEL, THEMES, VERSION, px_font
from core.hud_render import (
    PhotoCache,
    chamfer_points,
    fit_text_px,
    render_arc_reactor,
    render_backdrop,
    render_chamfer_panel,
    render_commander_avatar,
    render_glow_button,
    render_globe_stage_bg,
    render_health_ring,
    render_sphere_aura,
    render_tab_pill,
    render_vector_icon,
)


class JarvisHudView:
    """Renders and manages the complete Mark 85 Figma Command Center HUD inside a single alpha-composited Canvas."""

    TABS = ("COMMAND CENTER", "AI CORE", "AI VOICE", "SETTINGS")
    TAB_TO_INTERNAL = {
        "COMMAND CENTER": "Command Center",
        "AI CORE": "AI Core",
        "AI VOICE": "AI Voice",
        "SETTINGS": "Settings",
    }
    INTERNAL_TO_TAB = {
        "Command Center": "COMMAND CENTER",
        "AI Core": "AI CORE",
        "Memory": "AI CORE",
        "AI Voice": "AI VOICE",
        "Conversations": "AI VOICE",
        "Settings": "SETTINGS",
        "Productivity & Vault": "SETTINGS",
    }

    def __init__(self, root, callbacks):
        self.root = root
        self.cb = callbacks
        self.mode = "dark"
        self.active_tab = "COMMAND CENTER"
        self.cache = PhotoCache()

        self.canvas = tk.Canvas(root, bg=THEMES["dark"]["bg"], bd=0, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)

        # Embedded real Tkinter interactive controls (styled cleanly into HUD slots)
        pal = THEMES[self.mode]
        self.chat_entry = tk.Entry(
            self.canvas,
            bg="#06172d",
            fg=pal["text_hi"],
            insertbackground=pal["cyan"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=px_font(FONT_UI, 11),
            justify="center",
        )
        self._chat_placeholder = "Type a message or command for JARVIS..."
        self._chat_has_placeholder = True
        self._set_placeholder()
        self.chat_entry.bind("<FocusIn>", self._on_chat_focus_in)
        self.chat_entry.bind("<FocusOut>", self._on_chat_focus_out)
        self.chat_entry.bind("<Return>", lambda e: self.cb["send_chat"](e))

        self.feed = tk.Text(
            self.canvas,
            state="disabled",
            wrap="word",
            bg="#051326",
            fg=pal["text"],
            bd=0,
            highlightthickness=0,
            font=px_font(FONT_UI, 10),
            padx=10,
            pady=8,
            spacing1=3,
            spacing3=4,
            cursor="arrow",
        )
        self.feed.tag_config("time", foreground=pal["dim"], font=px_font(FONT_MONO, 8))
        self.feed.tag_config("you", foreground=pal["cyan_bright"], font=px_font(FONT_UI, 10, "bold"))
        self.feed.tag_config("jarvis", foreground=pal["text"])
        self._feed_scroll = tk.Scrollbar(
            self.canvas,
            orient="vertical",
            command=self.feed.yview,
            bg="#06172d",
            troughcolor="#051326",
            activebackground=pal["cyan"],
            bd=0,
            highlightthickness=0,
            width=8,
        )
        self.feed.configure(yscrollcommand=self._feed_scroll.set)

        # Compatibility attributes for legacy references
        self.task_entry = tk.Entry(
            self.canvas,
            bg=pal["entry"],
            fg=pal["text"],
            insertbackground=pal["cyan"],
            relief="flat",
            font=px_font(FONT_UI, 10),
        )
        self.task_box = tk.Text(self.canvas, state="disabled", bg=pal["panel"], fg=pal["text"], bd=0)

        # Layout & interactive state
        self._size = (0, 0)
        self._rects = {}
        self._hit_boxes = []  # list of (x0, y0, x1, y1, tag, callback)
        self._hover_tag = None
        self._resize_job = None
        self._cmd_filter = "Today"
        self._last_snapshot = {}
        self._last_dynamic_ts = 0.0
        self._dashboard_win_id = None
        self._feed_win_id = None
        self._chat_win_id = None
        self._globe_rect = None
        self._wave_rect = None
        self._pipe_rects = {}
        self._pipeline_phase = "idle"
        self._status_bar_text = "Stopped"

        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Leave>", self._on_leave)

    # ---------------- placeholder helpers for chat_entry ----------------
    def _set_placeholder(self):
        self.chat_entry.delete(0, tk.END)
        self.chat_entry.insert(0, self._chat_placeholder)
        self.chat_entry.configure(fg=THEMES[self.mode]["dim"], justify="center")
        self._chat_has_placeholder = True

    def _on_chat_focus_in(self, _ev=None):
        if self._chat_has_placeholder:
            self.chat_entry.delete(0, tk.END)
            self.chat_entry.configure(fg=THEMES[self.mode]["text_hi"], justify="left")
            self._chat_has_placeholder = False

    def _on_chat_focus_out(self, _ev=None):
        if not self.chat_entry.get().strip():
            self._set_placeholder()

    def get_chat_text(self):
        if self._chat_has_placeholder:
            return ""
        return self.chat_entry.get().strip()

    def clear_chat_input(self):
        self.chat_entry.delete(0, tk.END)
        if self.root.focus_get() != self.chat_entry:
            self._set_placeholder()
        else:
            self._chat_has_placeholder = False
            self.chat_entry.configure(fg=THEMES[self.mode]["text_hi"])

    def focus_chat_input(self, prefill=None):
        self._on_chat_focus_in()
        if prefill is not None:
            self.chat_entry.delete(0, tk.END)
            self.chat_entry.insert(0, prefill)
        self.chat_entry.focus_set()

    # ---------------- theme & tab API ----------------
    def apply_theme(self, mode="dark"):
        self.mode = "light" if mode == "light" else "dark"
        pal = THEMES[self.mode]
        self.canvas.configure(bg=pal["bg"])
        entry_bg = "#e4eef8" if self.mode == "light" else "#06172d"
        feed_bg = "#edf4fb" if self.mode == "light" else "#051326"
        self.chat_entry.configure(
            bg=entry_bg,
            fg=pal["dim"] if self._chat_has_placeholder else pal["text_hi"],
            insertbackground=pal["cyan"],
        )
        self.feed.configure(bg=feed_bg, fg=pal["text"])
        self.feed.tag_config("time", foreground=pal["dim"])
        self.feed.tag_config("you", foreground=pal["cyan_bright"] if self.mode == "dark" else pal["cyan"])
        self.feed.tag_config("jarvis", foreground=pal["text"])
        self.redraw_full()

    def set_active_tab(self, tab_or_internal):
        mapped = self.INTERNAL_TO_TAB.get(tab_or_internal, tab_or_internal)
        if mapped not in self.TABS:
            mapped = "COMMAND CENTER"
        self.active_tab = mapped
        self.redraw_full()

    def set_status_text(self, text):
        self._status_bar_text = text or "Standby"
        low = self._status_bar_text.lower()
        if "listen" in low:
            self._pipeline_phase = "listening"
        elif "think" in low:
            self._pipeline_phase = "thinking"
        elif "plan" in low:
            self._pipeline_phase = "planning"
        elif "speak" in low or "execut" in low:
            self._pipeline_phase = "executing"
        else:
            self._pipeline_phase = "idle"

    # ---------------- layout & resize ----------------
    def _on_configure(self, event):
        w, h = max(800, event.width), max(540, event.height)
        if (w, h) == self._size:
            return
        self._size = (w, h)
        if self._resize_job:
            try:
                self.root.after_cancel(self._resize_job)
            except Exception:
                pass
        self._resize_job = self.root.after(25, self.redraw_full)

    def _compute_layout(self, w, h):
        micro_h = 22
        hdr_h = 54
        foot_h = 44
        pad_x = max(8, int(w * 0.008))
        gap = max(6, int(w * 0.0055))
        body_y = micro_h + hdr_h + 6
        body_h = max(320, h - body_y - foot_h - 6)
        usable_w = w - pad_x * 2 - gap * 3

        col1_w = int(usable_w * 0.195)
        col2_w = int(usable_w * 0.390)
        col3_w = int(usable_w * 0.215)
        col4_w = usable_w - col1_w - col2_w - col3_w

        x1 = pad_x
        x2 = x1 + col1_w + gap
        x3 = x2 + col2_w + gap
        x4 = x3 + col3_w + gap

        # Column 1 vertical split (4 cards)
        c1_h1 = int(body_h * 0.21)
        c1_h2 = int(body_h * 0.28)
        c1_h3 = int(body_h * 0.25)
        c1_h4 = body_h - c1_h1 - c1_h2 - c1_h3 - gap * 3

        # Column 2 vertical split (2 cards: Mark 85 + Voice Deck)
        c2_h1 = int(body_h * 0.65)
        c2_h2 = body_h - c2_h1 - gap

        # Column 3 vertical split (4 cards)
        c3_h1 = int(body_h * 0.29)
        c3_h2 = int(body_h * 0.19)
        c3_h3 = int(body_h * 0.17)
        c3_h4 = body_h - c3_h1 - c3_h2 - c3_h3 - gap * 3

        # Column 4 vertical split (4 cards)
        c4_h1 = int(body_h * 0.22)
        c4_h2 = int(body_h * 0.29)
        c4_h3 = int(body_h * 0.27)
        c4_h4 = body_h - c4_h1 - c4_h2 - c4_h3 - gap * 3

        return {
            "w": w, "h": h, "gap": gap, "pad_x": pad_x,
            "micro": (0, 0, w, micro_h),
            "header": (pad_x, micro_h, w - pad_x * 2, hdr_h),
            "footer": (pad_x, h - foot_h, w - pad_x * 2, foot_h),
            "body_center": (x2, body_y, col2_w + gap + col3_w, body_h),
            "sys_overview": (x1, body_y, col1_w, c1_h1),
            "connected": (x1, body_y + c1_h1 + gap, col1_w, c1_h2),
            "schedule": (x1, body_y + c1_h1 + c1_h2 + gap * 2, col1_w, c1_h3),
            "alerts": (x1, body_y + c1_h1 + c1_h2 + c1_h3 + gap * 3, col1_w, c1_h4),
            "mark85": (x2, body_y, col2_w, c2_h1),
            "voice_core": (x2, body_y + c2_h1 + gap, col2_w, c2_h2),
            "active_tasks": (x3, body_y, col3_w, c3_h1),
            "current_ops": (x3, body_y + c3_h1 + gap, col3_w, c3_h2),
            "needs_you": (x3, body_y + c3_h1 + c3_h2 + gap * 2, col3_w, c3_h3),
            "right_now": (x3, body_y + c3_h1 + c3_h2 + c3_h3 + gap * 3, col3_w, c3_h4),
            "quick_actions": (x4, body_y, col4_w, c4_h1),
            "llm_status": (x4, body_y + c4_h1 + gap, col4_w, c4_h2),
            "voice_cmds": (x4, body_y + c4_h1 + c4_h2 + gap * 2, col4_w, c4_h3),
            "emergency": (x4, body_y + c4_h1 + c4_h2 + c4_h3 + gap * 3, col4_w, c4_h4),
            "chat_panel": (x3, body_y, col3_w + gap + col4_w, body_h),
        }

    # ---------------- event handling ----------------
    def _reg_hit(self, x0, y0, x1, y1, tag, callback):
        self._hit_boxes.append((x0, y0, x1, y1, tag, callback))

    def _find_hit(self, x, y):
        for x0, y0, x1, y1, tag, cb in reversed(self._hit_boxes):
            if x0 <= x <= x1 and y0 <= y <= y1:
                return tag, cb
        return None, None

    def _on_motion(self, event):
        tag, _ = self._find_hit(event.x, event.y)
        if tag != self._hover_tag:
            self._hover_tag = tag
            self.canvas.configure(cursor="hand2" if tag else "")

    def _on_leave(self, _event):
        self._hover_tag = None
        self.canvas.configure(cursor="")

    def _on_click(self, event):
        tag, cb = self._find_hit(event.x, event.y)
        if cb:
            cb()

    # ---------------- main full render ----------------
    def redraw_full(self):
        self._resize_job = None
        w, h = self.canvas.winfo_width(), self.canvas.winfo_height()
        if w < 100 or h < 100:
            w, h = self._size if self._size[0] >= 100 else (1440, 820)
        self._size = (w, h)
        self._rects = self._compute_layout(w, h)
        snap = self.cb["get_snapshot"]()
        self._last_snapshot = snap

        c = self.canvas
        c.delete("all")
        self._hit_boxes.clear()
        self._dashboard_win_id = None
        self._feed_win_id = None
        self._feed_scroll_win_id = None
        self._chat_win_id = None
        self._pipe_rects.clear()

        pal = THEMES[self.mode]

        # 1. Atmospheric backdrop
        bg_img = self.cache.get(("bg", w, h, self.mode), lambda: render_backdrop(w, h, self.mode))
        c.create_image(0, 0, anchor="nw", image=bg_img, tags=("layer_bg",))

        # 2. Top micro chrome & Header bar
        self._draw_micro_bar(snap, pal)
        self._draw_header(snap, pal)

        # 3. Left Sidebar (always visible)
        self._draw_system_overview(snap, pal)
        self._draw_connected_devices(snap, pal)
        self._draw_upcoming_schedule(snap, pal)
        self._draw_important_alerts(snap, pal)

        # 4. Center + Right region: Command Center shows Mark 85 + Voice Core + full JARVIS Chat Box
        #    (all backend tasks, operations, approvals, LLM status, voice commands & emergency stop remain active via voice)
        if self.active_tab == "COMMAND CENTER":
            self._draw_mark85_stage(snap, pal)
            self._draw_voice_core(snap, pal)
            self._draw_chat_panel(snap, pal)
        else:
            self._draw_quick_actions(snap, pal)
            self._draw_llm_status(snap, pal)
            self._draw_voice_commands(snap, pal)
            self._draw_emergency(snap, pal)
            bx, by, bw, bh = self._rects["body_center"]
            dash_frame = self.cb["get_dashboard_frame"](self.TAB_TO_INTERNAL[self.active_tab])
            if dash_frame is not None:
                self._dashboard_win_id = c.create_window(bx, by, width=bw, height=bh, anchor="nw", window=dash_frame)

        # 5. Bottom Footer Bar
        self._draw_footer(snap, pal)

        # Raise embedded widgets if Command Center active
        if self.active_tab == "COMMAND CENTER":
            self.cb["hide_dashboard"]()
            self.animate_frame(force=True)
        else:
            # Keep chat/feed hidden off canvas cleanly when subpage occupies center
            pass

    def refresh_dynamic(self):
        """Lightweight refresh when state changes (metrics, tasks, devices, feed, clock)."""
        if self._size[0] < 100:
            return
        self.redraw_full()

    # ---------------- panel drawing helpers ----------------
    def _draw_panel_bg(self, key, title=None, right_text=None, right_color=None, right_cb=None, danger=False, header_h=27):
        x, y, w, h = self._rects[key]
        img = self.cache.get(
            ("panel", w, h, self.mode, danger, header_h),
            lambda: render_chamfer_panel(w, h, mode=self.mode, chamfer=9, danger=danger, header_h=header_h),
        )
        self.canvas.create_image(x, y, anchor="nw", image=img)
        pal = THEMES[self.mode]
        if title:
            t_col = pal["red"] if danger else pal["cyan_bright"]
            self.canvas.create_text(
                x + 12, y + 15, text=title, anchor="w",
                fill=t_col, font=px_font(FONT_DISPLAY, 11, "bold"),
            )
        if right_text:
            r_col = right_color or pal["cyan"]
            tx = self.canvas.create_text(
                x + w - 12, y + 15, text=right_text, anchor="e",
                fill=r_col, font=px_font(FONT_DISPLAY, 9, "bold"),
            )
            if right_cb:
                bb = self.canvas.bbox(tx)
                if bb:
                    self._reg_hit(bb[0] - 6, y + 4, x + w - 4, y + 26, f"hdr_{key}", right_cb)
        return x, y, w, h

    def _icon(self, kind, size, color, badge_bg=None):
        return self.cache.get(
            ("ico", kind, size, color, badge_bg),
            lambda: render_vector_icon(kind, size=size, color=color, badge_bg=badge_bg),
        )

    # ---------------- Top micro strip & Header ----------------
    def _draw_micro_bar(self, snap, pal):
        x, y, w, h = self._rects["micro"]
        c = self.canvas
        c.create_rectangle(0, 0, w, h, fill="#020914" if self.mode == "dark" else "#d6e5f3", outline="")
        c.create_line(0, h - 1, w, h - 1, fill=pal["divider"])

        ico = self.cache.get(("arc", 14, False, self.mode), lambda: render_arc_reactor(14, False, self.mode))
        c.create_image(14, h // 2, image=ico)
        c.create_text(26, h // 2, anchor="w", text=f"J.A.R.V.I.S.  {VERSION}", fill=pal["text"], font=px_font(FONT_DISPLAY, 10, "bold"))

        # Right side micro controls
        rx = w - 14
        for label, tag, action in (
            ("Tray", "micro_tray", self.cb["hide_tray"]),
            ("Ctrl+K", "micro_cmd", self.cb["cmd_palette"]),
            ("Help ▾", "micro_help", self.cb["open_help"]),
        ):
            tid = c.create_text(rx, h // 2, anchor="e", text=label, fill=pal["dim"], font=px_font(FONT_UI, 10))
            bb = c.bbox(tid)
            if bb:
                self._reg_hit(bb[0] - 5, 1, bb[2] + 5, h - 1, tag, action)
                rx = bb[0] - 14

    def _draw_header(self, snap, pal):
        x, y, w, h = self._rects["header"]
        c = self.canvas
        # Subtle glass bar background + glowing cyan bottom divider
        c.create_line(x, y + h - 1, x + w, y + h - 1, fill=pal["edge"])
        c.create_line(x + int(w * 0.28), y + h - 1, x + int(w * 0.72), y + h - 1, fill=pal["cyan"], width=2)

        # Left Brand Arc + J.A.R.V.I.S. / COMMAND CENTER
        arc = self.cache.get(("arc", 38, snap["running"], self.mode), lambda: render_arc_reactor(38, snap["running"], self.mode))
        c.create_image(x + 22, y + h // 2, image=arc)
        c.create_text(x + 48, y + 18, anchor="w", text="J.A.R.V.I.S.", fill=pal["text_hi"], font=px_font(FONT_DISPLAY, 19, "bold"))
        c.create_text(x + 49, y + 37, anchor="w", text="COMMAND CENTER", fill=pal["cyan"], font=px_font(FONT_DISPLAY, 9, "bold"))

        # Vertical separator
        div_x = x + 174
        c.create_line(div_x, y + 10, div_x, y + h - 10, fill=pal["divider"])

        # Date & live Clock
        now = datetime.datetime.now()
        c.create_text(div_x + 14, y + 16, anchor="w", text=now.strftime("%A, %B %d, %Y").upper(), fill=pal["dim"], font=px_font(FONT_DISPLAY, 9))
        self.clock_item = c.create_text(div_x + 14, y + 35, anchor="w", text=now.strftime("%I:%M:%S %p"), fill=pal["text_hi"], font=px_font(FONT_DISPLAY, 17, "bold"))
        self.date_item = None

        # Center 4 Chamfered Tabs
        tab_w = min(132, max(98, int(w * 0.092)))
        tab_h = 31
        tab_gap = 7
        total_tw = len(self.TABS) * tab_w + (len(self.TABS) - 1) * tab_gap
        tx_start = x + max(348, int((w - total_tw) * 0.44))
        ty = y + (h - tab_h) // 2
        for idx, tname in enumerate(self.TABS):
            tx = tx_start + idx * (tab_w + tab_gap)
            is_act = (tname == self.active_tab)
            t_img = self.cache.get(
                ("tab", tab_w, tab_h, tname, is_act, self.mode),
                lambda tn=tname, act=is_act: render_tab_pill(tab_w, tab_h, tn, active=act, mode=self.mode),
            )
            c.create_image(tx, ty, anchor="nw", image=t_img)
            self._reg_hit(tx, ty, tx + tab_w, ty + tab_h, f"tab_{tname}", lambda n=tname: self.cb["select_tab"](n))

        # Right Commander + Utility Icons + System Status Pill
        cx_right = x + w - 4
        # Commander badge
        av = self.cache.get(("avatar", 34, self.mode), lambda: render_commander_avatar(34, self.mode))
        c.create_image(cx_right - 18, y + h // 2, image=av)
        c.create_text(cx_right - 42, y + 17, anchor="e", text="COMMANDER", fill=pal["dim"], font=px_font(FONT_DISPLAY, 8))
        c.create_text(cx_right - 42, y + 34, anchor="e", text=snap["commander_name"], fill=pal["text_hi"], font=px_font(FONT_UI, 12, "bold"))
        self._reg_hit(cx_right - 135, y + 6, cx_right, y + h - 6, "commander_profile", lambda: self.cb["select_tab"]("SETTINGS"))

        # 4 Utility icon buttons
        ux = cx_right - 154
        c.create_line(ux + 12, y + 11, ux + 12, y + h - 11, fill=pal["divider"])
        util_defs = [
            ("power_btn", "util_lock", pal["text"], self.cb["lock_jarvis"], 0),
            ("gear", "util_settings", pal["text"], lambda: self.cb["select_tab"]("SETTINGS"), 0),
            ("user", "util_phone", pal["text"], self.cb["show_phone_qr"], 0),
            ("bell", "util_alerts", pal["text"], self.cb["open_alerts"], snap["alert_count"]),
        ]
        for kind, tag, col, action, badge in util_defs:
            ico = self._icon(kind, 18, col)
            c.create_image(ux - 10, y + h // 2, image=ico)
            if badge > 0:
                bx, by = ux - 3, y + h // 2 - 8
                c.create_oval(bx - 7, by - 7, bx + 7, by + 7, fill=pal["red"], outline="")
                c.create_text(bx, by, text=str(min(99, badge)), fill="white", font=px_font(FONT_MONO, 8, "bold"))
            self._reg_hit(ux - 22, y + 8, ux + 4, y + h - 8, tag, action)
            ux -= 30

        # System Status Pill
        pill_w = min(194, max(154, int(w * 0.135)))
        pill_h = 34
        px = ux - pill_w - 6
        py = y + (h - pill_h) // 2
        # Privacy Cloud / Local Indicator Pill
        priv = snap.get("privacy") or {}
        local_only = bool(priv.get("local_only", False))
        last_route = priv.get("last_route", "local" if local_only else "standby")
        priv_w = 132
        priv_h = 34
        prx = px - priv_w - 6
        if prx > tx_start + total_tw + 8:
            p_col = pal["green"] if (local_only or last_route == "local") else pal["cyan"]
            p_bg = "#062524" if local_only else "#071a30"
            p_pts = chamfer_points(prx, py, prx + priv_w, py + priv_h, 6)
            c.create_polygon(p_pts, fill=p_bg, outline=p_col, width=1)
            p_ico = self._icon("shield", 15, p_col)
            c.create_image(prx + 15, py + priv_h // 2, image=p_ico)
            c.create_text(prx + 28, py + 10, anchor="w", text="PRIVACY ROUTE", fill=pal["dim"], font=px_font(FONT_DISPLAY, 8))
            p_txt = "LOCAL ONLY" if local_only else (f"CLOUD ({priv.get('redactions', 0)} RED)" if priv.get("redactions") else "CLOUD + LOCAL")
            c.create_text(prx + 28, py + 23, anchor="w", text=p_txt, fill=p_col, font=px_font(FONT_DISPLAY, 9, "bold"))
            if self.cb.get("toggle_local_only"):
                self._reg_hit(prx, py, prx + priv_w, py + priv_h, "priv_route_pill", self.cb["toggle_local_only"])

        if px > tx_start + total_tw + 8:
            locked = snap["locked"]
            st_col = pal["red"] if locked else (pal["amber"] if snap["asleep"] else pal["green"])
            st_bg = "#2a0e18" if locked else ("#261c0c" if snap["asleep"] else "#062524")
            pts = chamfer_points(px, py, px + pill_w, py + pill_h, 6)
            c.create_polygon(pts, fill=st_bg, outline=st_col, width=1)
            chk = self._icon("warn" if locked else "check", 16, st_col)
            c.create_image(px + 16, py + pill_h // 2, image=chk)
            c.create_text(px + 30, py + 10, anchor="w", text="SYSTEM STATUS", fill=pal["dim"], font=px_font(FONT_DISPLAY, 8))
            st_txt = "SECURITY LOCKED" if locked else ("SLEEP STANDBY" if snap["asleep"] else "ALL SYSTEMS OPERATIONAL")
            c.create_text(px + 30, py + 23, anchor="w", text=st_txt, fill=st_col, font=px_font(FONT_DISPLAY, 9, "bold"))
            self._reg_hit(px, py, px + pill_w, py + pill_h, "sys_status_pill", lambda: self.cb["select_tab"]("AI CORE"))

    # ---------------- Column 1: Left Sidebar ----------------
    def _draw_system_overview(self, snap, pal):
        x, y, w, h = self._draw_panel_bg("sys_overview", "SYSTEM OVERVIEW")
        c = self.canvas
        m = snap["metrics"]
        rows = [
            ("cpu", "CPU Usage", f"{m['cpu']}%" if m["cpu"] is not None else "--"),
            ("ram", "Memory", f"{m['ram']}%" if m["ram"] is not None else "--"),
            ("disk", "Disk Usage", f"{m['disk']}%" if m["disk"] is not None else "--"),
            ("net", "Network", m["net_speed"]),
            ("power", "Power Status", m["power"]),
            ("clock", "Uptime", m["uptime"]),
        ]
        # Left stats column
        top_y = y + 34
        row_h = max(16, (h - 42) // 6)
        list_w = int(w * 0.56)
        for i, (ico_k, lbl, val) in enumerate(rows):
            ry = top_y + i * row_h + row_h // 2
            ico = self._icon(ico_k, 12, pal["cyan"])
            c.create_image(x + 18, ry, image=ico)
            c.create_text(x + 30, ry, anchor="w", text=lbl, fill=pal["text"], font=px_font(FONT_UI, 10))
            c.create_text(x + list_w, ry, anchor="e", text=val, fill=pal["cyan_bright"], font=px_font(FONT_MONO, 10, "bold"))

        # Right Health Ring
        ring_area_w = w - list_w - 14
        ring_sz = max(62, min(96, min(ring_area_w, h - 48)))
        rcx = x + list_w + 8 + ring_area_w // 2
        rcy = y + 30 + (h - 44) // 2 - 4
        health = m["health"]
        ring_img = self.cache.get(
            ("ring", ring_sz, health, self.mode),
            lambda: render_health_ring(ring_sz, health, mode=self.mode, label="OVERALL"),
        )
        c.create_image(rcx, rcy, image=ring_img)
        c.create_text(rcx, rcy + ring_sz // 2 + 6, text="SYSTEM HEALTH", fill=pal["dim"], font=px_font(FONT_DISPLAY, 8, "bold"))

    def _draw_connected_devices(self, snap, pal):
        devs = snap["devices"]
        online_n = sum(1 for d in devs if d["online"])
        x, y, w, h = self._draw_panel_bg("connected", "CONNECTED DEVICES", f"{online_n} ONLINE", pal["green"])
        c = self.canvas
        top_y = y + 32
        row_h = max(20, (h - 38) // max(1, len(devs)))
        for i, dev in enumerate(devs[:7]):
            ry = top_y + i * row_h
            cy = ry + row_h // 2
            if i > 0:
                c.create_line(x + 12, ry, x + w - 12, ry, fill=pal["divider"])
            ico = self._icon(dev["icon"], 14, dev["color"])
            c.create_image(x + 20, cy, image=ico)
            c.create_text(x + 34, cy, anchor="w", text=dev["name"], fill=pal["text"], font=px_font(FONT_UI, 10))
            st_col = pal["green"] if dev["online"] else pal["dim"]
            c.create_text(x + w - 24, cy, anchor="e", text=dev["status"], fill=st_col, font=px_font(FONT_UI, 9))
            c.create_oval(x + w - 18, cy - 3, x + w - 12, cy + 3, fill=st_col, outline="")
            if dev.get("action"):
                self._reg_hit(x + 8, ry + 1, x + w - 8, ry + row_h - 1, f"dev_{i}", dev["action"])

    def _draw_upcoming_schedule(self, snap, pal):
        x, y, w, h = self._draw_panel_bg(
            "schedule", "UPCOMING SCHEDULE", "VIEW CALENDAR", pal["cyan"],
            right_cb=lambda: self.cb["open_schedule"](),
        )
        c = self.canvas
        events = snap["schedule"][:4]
        top_y = y + 33
        row_h = max(26, (h - 40) // 4)
        for i in range(4):
            ry = top_y + i * row_h
            if i > 0:
                c.create_line(x + 12, ry, x + w - 12, ry, fill=pal["divider"])
            if i < len(events):
                ev = events[i]
                cy = ry + row_h // 2
                ico = self._icon(ev.get("icon", "calendar"), 18, pal["cyan_bright"], badge_bg="#0c2d4e")
                c.create_image(x + 22, cy, image=ico)
                c.create_text(x + 36, cy, anchor="w", text=ev["time"], fill=pal["cyan_bright"], font=px_font(FONT_MONO, 10, "bold"))
                tx = x + 84
                max_tw = max(40, (x + w - 12) - tx)
                title = fit_text_px(ev["title"], "ui_semi", 10, max_tw)
                sub = fit_text_px(ev.get("sub", ""), "ui", 8, max_tw)
                c.create_text(tx, cy - 5, anchor="w", text=title, fill=pal["text_hi"], font=px_font(FONT_UI, 10, "bold"))
                if sub:
                    c.create_text(tx, cy + 7, anchor="w", text=sub, fill=pal["dim"], font=px_font(FONT_UI, 8))
            elif i == 0:
                c.create_text(x + 14, ry + row_h // 2, anchor="w", text="No events scheduled today", fill=pal["dim"], font=px_font(FONT_UI, 10))

    def _draw_important_alerts(self, snap, pal):
        x, y, w, h = self._draw_panel_bg(
            "alerts", "IMPORTANT ALERTS", "VIEW ALL", pal["cyan"],
            right_cb=lambda: self.cb["open_alerts"](),
        )
        c = self.canvas
        alerts = snap["alerts"][:3]
        top_y = y + 33
        gap = 5
        card_h = max(30, (h - 40 - gap * 2) // 3)
        for i, al in enumerate(alerts):
            ay = top_y + i * (card_h + gap)
            pts = chamfer_points(x + 10, ay, x + w - 10, ay + card_h, 5)
            c.create_polygon(pts, fill=pal["card"], outline=pal["edge_dim"], width=1)
            cy = ay + card_h // 2
            ico = self._icon(al.get("icon", "warn"), 18, pal["amber"], badge_bg="#2b2110")
            c.create_image(x + 25, cy, image=ico)
            bw, bh = 38, min(20, card_h - 8)
            bx, by = x + w - 14 - bw, cy - bh // 2
            max_aw = max(40, bx - (x + 42) - 4)
            c.create_text(x + 40, cy - 5, anchor="w", text=fit_text_px(al["title"], "ui_semi", 9, max_aw), fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))
            c.create_text(x + 40, cy + 7, anchor="w", text=fit_text_px(al["sub"], "ui", 8, max_aw), fill=pal["dim"], font=px_font(FONT_UI, 8))
            btn_style = "amber" if al["btn"] == "Run" else "dark"
            b_img = self.cache.get(("btn", bw, bh, btn_style, self.mode), lambda s=btn_style: render_glow_button(bw, bh, s, 4, self.mode))
            c.create_image(bx, by, anchor="nw", image=b_img)
            c.create_text(bx + bw // 2, by + bh // 2, text=al["btn"], fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))
            self._reg_hit(bx, by, bx + bw, by + bh, f"alert_btn_{i}", al["action"])

    # ---------------- Column 2: Mark 85 Holographic Core + Voice Deck ----------------
    def _draw_mark85_stage(self, snap, pal):
        x, y, w, h = self._rects["mark85"]
        c = self.canvas
        bg = self.cache.get(("globe_bg", w, h, self.mode), lambda: render_globe_stage_bg(w, h, self.mode))
        c.create_image(x, y, anchor="nw", image=bg)
        # Chamfered frame border with glowing cyan corner accents
        pts = chamfer_points(x + 3, y + 3, x + w - 4, y + h - 4, 10)
        c.create_polygon(pts, fill="", outline=pal["edge"], width=1)
        c.create_line(x + 13, y + 3, x + w - 14, y + 3, fill=pal["cyan"], width=1)
        for cx0, cy0, cx1, cy1, cx2, cy2 in (
            (x + 3, y + 22, x + 3, y + 13, x + 13, y + 3),
            (x + w - 14, y + 3, x + w - 4, y + 13, x + w - 4, y + 22),
            (x + 3, y + h - 23, x + 3, y + h - 14, x + 13, y + h - 4),
            (x + w - 14, y + h - 4, x + w - 4, y + h - 14, x + w - 4, y + h - 23),
        ):
            c.create_line(cx0, cy0, cx1, cy1, cx2, cy2, fill=pal["cyan_bright"], width=2)

        self._globe_rect = (x + int(w * 0.34), y + 10, int(w * 0.65), h - 20)

        # Top-left Mark 85 header
        c.create_text(x + 18, y + 24, anchor="w", text=MARK_LABEL, fill=pal["text_hi"], font=px_font(FONT_DISPLAY, 22))
        c.create_text(x + 19, y + 43, anchor="w", text="SYSTEM DIAGNOSTICS", fill=pal["cyan"], font=px_font(FONT_DISPLAY, 9, "bold"))

        # Left vertical 7 diagnostic metric cards
        diag_rows = snap["diagnostics"]
        card_w = min(204, max(168, int(w * 0.36)))
        top_y = y + 62
        avail_h = h - 98
        gap = 5
        card_h = max(24, min(34, (avail_h - gap * 6) // 7))
        for i, dr in enumerate(diag_rows[:7]):
            dy = top_y + i * (card_h + gap)
            pts = chamfer_points(x + 16, dy, x + 16 + card_w, dy + card_h, 5)
            c.create_polygon(pts, fill="#061932" if self.mode == "dark" else "#e8f2fb", outline=pal["edge_dim"], width=1)
            cy = dy + card_h // 2
            ico = self._icon(dr["icon"], 16, pal["cyan_bright"], badge_bg="#0b2d4d")
            c.create_image(x + 30, cy, image=ico)
            c.create_text(x + 44, cy - 5, anchor="w", text=dr["label"], fill=pal["text_hi"], font=px_font(FONT_DISPLAY, 9, "bold"))
            c.create_text(x + 44, cy + 6, anchor="w", text=dr["sub"], fill=pal["dim"], font=px_font(FONT_UI, 8))
            c.create_text(x + 10 + card_w, cy, anchor="e", text=dr["value"], fill=pal["cyan_bright"], font=px_font(FONT_MONO, 9, "bold"))

        # Bottom-left STATUS badge
        st_lbl = "LOCKED" if snap["locked"] else ("LISTENING" if snap["running"] else "ONLINE")
        st_col = pal["red"] if snap["locked"] else (pal["cyan_bright"] if snap["running"] else pal["green"])
        c.create_text(x + 18, y + h - 18, anchor="w", text="STATUS", fill=pal["dim"], font=px_font(FONT_DISPLAY, 9, "bold"))
        c.create_text(x + 64, y + h - 18, anchor="w", text=st_lbl, fill=st_col, font=px_font(FONT_DISPLAY, 9, "bold"))

    def _draw_voice_core(self, snap, pal):
        x, y, w, h = self._draw_panel_bg("voice_core", header_h=0)
        c = self.canvas
        # Centered Header: J.A.R.V.I.S. AI CORE + status
        c.create_text(x + w // 2, y + 20, text="J.A.R.V.I.S. AI CORE", fill=pal["text_hi"], font=px_font(FONT_DISPLAY, 14, "bold"))
        st_txt = (self._status_bar_text or ("LISTENING" if snap["running"] else "STANDBY")).upper()
        if len(st_txt) > 26:
            st_txt = st_txt[:26]
        st_col = pal["green"] if snap["running"] else pal["cyan"]
        self.voice_status_item = c.create_text(x + w // 2, y + 36, text=st_txt, fill=st_col, font=px_font(FONT_DISPLAY, 9, "bold"))

        # Left Arc Reactor clickable button
        arc_sz = max(64, min(88, int(h * 0.44)))
        ax = x + 22 + arc_sz // 2
        ay = y + h // 2 + 6
        arc_img = self.cache.get(
            ("arc", arc_sz, snap["running"], self.mode),
            lambda: render_arc_reactor(arc_sz, snap["running"], self.mode),
        )
        c.create_image(ax, ay, image=arc_img)
        self._reg_hit(ax - arc_sz // 2, ay - arc_sz // 2, ax + arc_sz // 2, ay + arc_sz // 2, "arc_mic_toggle", self.cb["toggle_mic"])

        # Right 4 Pipeline Pills (LISTENING, THINKING, PLANNING, EXECUTING)
        pill_w = min(114, max(92, int(w * 0.21)))
        px = x + w - pill_w - 14
        top_py = y + 34
        avail_ph = h - 46
        pgap = 5
        pill_h = max(22, min(28, (avail_ph - pgap * 3) // 4))
        phases = (
            ("LISTENING", "listening", "speaker"),
            ("THINKING", "thinking", "gear"),
            ("PLANNING", "planning", "list"),
            ("EXECUTING", "executing", "pulse"),
        )
        for idx, (label, pkey, ico_k) in enumerate(phases):
            py = top_py + idx * (pill_h + pgap)
            self._pipe_rects[pkey] = (px, py, pill_w, pill_h, label, ico_k)
            self._draw_single_pipe_pill(pkey, pal)

        # Center Audio Waveform area (chat input lives in dedicated JARVIS CHAT panel on the right)
        wx0 = ax + arc_sz // 2 + 10
        wx1 = px - 12
        wy0 = y + 48
        wy1 = y + h - 22
        self._wave_rect = (wx0, wy0, max(60, wx1 - wx0), max(40, wy1 - wy0))

    def _draw_single_pipe_pill(self, pkey, pal):
        px, py, pw, ph, label, ico_k = self._pipe_rects[pkey]
        c = self.canvas
        tag = f"pipe_{pkey}"
        c.delete(tag)
        is_act = (self._pipeline_phase == pkey) or (pkey == "listening" and self._last_snapshot.get("running") and self._pipeline_phase == "idle")
        fill = "#0c355e" if is_act else ("#06172c" if self.mode == "dark" else "#e6f0fa")
        outline = pal["cyan"] if is_act else pal["edge_dim"]
        pts = chamfer_points(px, py, px + pw, py + ph, 5)
        c.create_polygon(pts, fill=fill, outline=outline, width=1, tags=(tag,))
        ico = self._icon(ico_k, 14, pal["cyan_bright"] if is_act else pal["dim"])
        c.create_image(px + 14, py + ph // 2, image=ico, tags=(tag,))
        c.create_text(px + 26, py + ph // 2, anchor="w", text=label, fill=pal["text_hi"] if is_act else pal["dim"], font=px_font(FONT_DISPLAY, 9, "bold"), tags=(tag,))

    # ---------------- Full-Height Right Chat Panel (replaces Columns 3 & 4 visually; backends stay active on voice) ----------------
    def _clear_chat_view(self):
        try:
            self.feed.configure(state="normal")
            self.feed.delete("1.0", tk.END)
            self.feed.configure(state="disabled")
        except Exception as exc:
            print(f"chat clear warning: {exc}")

    def _draw_chat_panel(self, snap, pal):
        x, y, w, h = self._draw_panel_bg(
            "chat_panel",
            "JARVIS CHAT",
            "Clear",
            pal["cyan"],
            right_cb=self._clear_chat_view,
            header_h=30,
        )
        c = self.canvas
        status_label = "VOICE + TEXT ACTIVE" if snap.get("running") else "TEXT READY • MIC STANDBY"
        status_col = pal["green"] if snap.get("running") else pal["dim"]
        c.create_text(
            x + 128, y + 15, text=status_label, anchor="w",
            fill=status_col, font=px_font(FONT_MONO, 8, "bold"),
        )

        pad = 12
        input_h = 38
        input_y = y + h - input_h - pad
        feed_y = y + 38
        feed_h = max(80, input_y - feed_y - 10)
        scroll_w = 10

        # Chat transcript surface with subtle chamfered border
        feed_bg = "#051326" if self.mode == "dark" else "#edf4fb"
        c.create_polygon(
            chamfer_points(x + pad, feed_y, x + w - pad, feed_y + feed_h, 7),
            fill=feed_bg,
            outline=pal["edge_dim"],
            width=1,
        )
        self._feed_win_id = c.create_window(
            x + pad + 4, feed_y + 4,
            width=max(80, w - pad * 2 - scroll_w - 8),
            height=max(40, feed_h - 8),
            anchor="nw",
            window=self.feed,
        )
        self._feed_scroll_win_id = c.create_window(
            x + w - pad - scroll_w - 2, feed_y + 4,
            width=scroll_w,
            height=max(40, feed_h - 8),
            anchor="nw",
            window=self._feed_scroll,
        )

        # Bottom message input bar + SEND button
        send_w = 78
        in_w = max(120, w - pad * 2 - send_w - 8)
        in_bg = "#06172d" if self.mode == "dark" else "#e4eef8"
        c.create_polygon(
            chamfer_points(x + pad, input_y, x + pad + in_w, input_y + input_h, 6),
            fill=in_bg,
            outline=pal["edge"],
            width=1,
        )
        self._chat_win_id = c.create_window(
            x + pad + 10, input_y + 6,
            width=max(80, in_w - 20),
            height=input_h - 12,
            anchor="nw",
            window=self.chat_entry,
        )

        sx = x + pad + in_w + 8
        btn_img = self.cache.get(
            ("btn", send_w, input_h, "cyan", self.mode),
            lambda: render_glow_button(send_w, input_h, "cyan", 6, self.mode),
        )
        c.create_image(sx, input_y, anchor="nw", image=btn_img)
        c.create_text(
            sx + send_w // 2, input_y + input_h // 2,
            text="SEND",
            fill="#ffffff",
            font=px_font(FONT_DISPLAY, 10, "bold"),
        )
        self._reg_hit(sx, input_y, sx + send_w, input_y + input_h, "chat_send_btn", lambda: self.cb["send_chat"](None))

    # ---------------- Column 3: Tasks, Ops, Needs You, Right Now + Live Feed ----------------
    def _draw_active_tasks(self, snap, pal):
        tasks_list = snap["tasks"]
        pending = [t for t in tasks_list if not t.get("done")]
        shown = pending[:4] if pending else tasks_list[-4:]
        x, y, w, h = self._draw_panel_bg("active_tasks", "ACTIVE TASKS")
        c = self.canvas

        # + NEW pill button & View All [N] >
        nw, nh = 48, 18
        nx = x + w - 92 - nw
        ny = y + 6
        n_img = self.cache.get(("btn", nw, nh, "cyan", self.mode), lambda: render_glow_button(nw, nh, "cyan", 4, self.mode))
        c.create_image(nx, ny, anchor="nw", image=n_img)
        c.create_text(nx + nw // 2, ny + nh // 2, text="+ NEW", fill="white", font=px_font(FONT_DISPLAY, 8, "bold"))
        self._reg_hit(nx, ny, nx + nw, ny + nh, "tasks_new_btn", self.cb["prompt_new_task"])

        va = c.create_text(x + w - 10, y + 15, anchor="e", text=f"View All [{len(pending)}] >", fill=pal["cyan"], font=px_font(FONT_UI, 9, "bold"))
        bb = c.bbox(va)
        if bb:
            self._reg_hit(bb[0] - 4, y + 4, x + w - 4, y + 26, "tasks_view_all", lambda: self.cb["select_tab"]("SETTINGS"))

        top_y = y + 32
        row_h = max(32, (h - 38) // 4)
        for i in range(4):
            ry = top_y + i * row_h
            if i > 0:
                c.create_line(x + 12, ry, x + w - 12, ry, fill=pal["divider"])
            if i < len(shown):
                t = shown[i]
                cy = ry + row_h // 2
                ico = self._icon("list", 16, pal["cyan_bright"], badge_bg="#0c2d4e")
                c.create_image(x + 21, cy - 2, image=ico)
                max_tw = max(40, (x + w - 48) - (x + 35))
                title = fit_text_px(t.get("text", ""), "ui_semi", 9, max_tw)
                sub = fit_text_px(t.get("due") or (f"Added {t.get('time', '')}" if t.get("time") else "Active task"), "ui", 8, max_tw)
                pct = 100 if t.get("done") else (75 if t.get("priority") == "high" else (48 if i % 2 else 65))
                c.create_text(x + 35, cy - 7, anchor="w", text=title, fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))
                c.create_text(x + 35, cy + 4, anchor="w", text=sub, fill=pal["dim"], font=px_font(FONT_UI, 8))
                c.create_text(x + w - 14, cy - 5, anchor="e", text=f"{pct}%", fill=pal["cyan_bright"], font=px_font(FONT_MONO, 9, "bold"))
                # Progress bar
                bx0, bx1, by = x + 35, x + w - 42, cy + 12
                c.create_rectangle(bx0, by, bx1, by + 3, fill="#0c2745", outline="")
                fill_w = max(4, int((bx1 - bx0) * pct / 100.0))
                c.create_rectangle(bx0, by, bx0 + fill_w, by + 3, fill=pal["green"] if t.get("done") else pal["cyan"], outline="")
                self._reg_hit(x + 8, ry + 1, x + w - 8, ry + row_h - 1, f"task_row_{i}", lambda item=t: self.cb["toggle_task"](item))
            elif i == 0:
                c.create_text(x + 14, ry + row_h // 2, anchor="w", text="No active tasks. Click + NEW to add.", fill=pal["dim"], font=px_font(FONT_UI, 9))

    def _draw_current_ops(self, snap, pal):
        ops = snap["operations"][:2]
        x, y, w, h = self._draw_panel_bg("current_ops", "CURRENT OPERATIONS", f"{len(ops)} ACTIVE", pal["cyan"])
        c = self.canvas
        top_y = y + 32
        gap = 6
        card_h = max(36, (h - 38 - gap) // 2)
        for i, op in enumerate(ops):
            oy = top_y + i * (card_h + gap)
            pts = chamfer_points(x + 10, oy, x + w - 10, oy + card_h, 5)
            c.create_polygon(pts, fill=pal["card"], outline=pal["edge_dim"], width=1)
            cy = oy + card_h // 2
            ico = self._icon("pulse", 18, pal["cyan_bright"], badge_bg="#0c2d4e")
            c.create_image(x + 25, cy, image=ico)
            max_ow = max(40, (x + w - 58) - (x + 40))
            c.create_text(x + 40, cy - 8, anchor="w", text=fit_text_px(op["title"], "ui_semi", 9, max_ow), fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))
            c.create_text(x + 40, cy + 4, anchor="w", text=fit_text_px(op["sub"], "ui", 8, max_ow), fill=pal["dim"], font=px_font(FONT_UI, 8))
            pct = max(0, min(100, int(op.get("pct", 0))))
            r_lbl = str(op.get("right_label") or f"{pct}%")
            st_kind = str(op.get("state") or "")
            r_col = pal["red"] if st_kind == "failed" else (pal["green"] if st_kind == "done" else pal["cyan_bright"])
            b_col = pal["red"] if st_kind == "failed" else (pal["green"] if st_kind == "done" else pal["cyan"])
            c.create_text(x + w - 16, cy + 4, anchor="e", text=r_lbl, fill=r_col, font=px_font(FONT_MONO, 8, "bold"))
            bx0, bx1, by = x + 40, x + w - 58, cy + 12
            c.create_rectangle(bx0, by, bx1, by + 3, fill="#0c2745", outline="")
            fill_w = max(4, int((bx1 - bx0) * pct / 100.0)) if pct > 0 else 0
            if fill_w > 0:
                c.create_rectangle(bx0, by, bx0 + fill_w, by + 3, fill=b_col, outline="")

    def _draw_needs_you(self, snap, pal):
        ny = snap["needs_you"]
        x, y, w, h = self._draw_panel_bg("needs_you", "NEEDS YOU")
        c = self.canvas
        cnt = ny["count"]
        if cnt > 0:
            c.create_oval(x + w - 26, y + 7, x + w - 10, y + 23, fill=pal["red"], outline="")
            c.create_text(x + w - 18, y + 15, text=str(min(9, cnt)), fill="white", font=px_font(FONT_MONO, 9, "bold"))

        cy_top = y + 34
        ch = max(56, h - 42)
        pts = chamfer_points(x + 10, cy_top, x + w - 10, cy_top + ch, 6)
        c.create_polygon(pts, fill="#19101c" if self.mode == "dark" else "#fdeef0", outline="#7a2433" if cnt > 0 else pal["edge_dim"], width=1)

        ico = self._icon("mail" if ny.get("kind") == "mail" else "warn", 20, pal["red"], badge_bg="#361420")
        c.create_image(x + 28, cy_top + 22, image=ico)
        max_nw = max(50, (x + w - 18) - (x + 44))
        c.create_text(x + 44, cy_top + 15, anchor="w", text=fit_text_px(ny["title"], "ui_semi", 10, max_nw), fill=pal["text_hi"], font=px_font(FONT_UI, 10, "bold"))
        c.create_text(x + 44, cy_top + 29, anchor="w", text=fit_text_px(ny["sub"], "ui", 8, max_nw), fill=pal["dim"], font=px_font(FONT_UI, 8))

        # Approve & Decline buttons
        bw, bh = 58, 22
        by = cy_top + ch - bh - 7
        dx = x + w - 16 - bw
        ax = dx - bw - 6
        app_img = self.cache.get(("btn", bw, bh, "blue", self.mode), lambda: render_glow_button(bw, bh, "blue", 4, self.mode))
        dec_img = self.cache.get(("btn", bw, bh, "dark", self.mode), lambda: render_glow_button(bw, bh, "dark", 4, self.mode))
        c.create_image(ax, by, anchor="nw", image=app_img)
        c.create_text(ax + bw // 2, by + bh // 2, text=ny.get("approve_lbl", "Approve"), fill="white", font=px_font(FONT_UI, 9, "bold"))
        c.create_image(dx, by, anchor="nw", image=dec_img)
        c.create_text(dx + bw // 2, by + bh // 2, text=ny.get("decline_lbl", "Decline"), fill=pal["text"], font=px_font(FONT_UI, 9))
        self._reg_hit(ax, by, ax + bw, by + bh, "needs_approve", ny["on_approve"])
        self._reg_hit(dx, by, dx + bw, by + bh, "needs_decline", ny["on_decline"])

    def _draw_right_now(self, snap, pal):
        x, y, w, h = self._draw_panel_bg(
            "right_now", "RIGHT NOW", "+Folder", pal["cyan"],
            right_cb=self.cb["add_folder"],
        )
        c = self.canvas
        cards = snap["right_now"][:3]
        top_y = y + 32
        card_h = 34
        gap = 4
        for i, item in enumerate(cards):
            cy0 = top_y + i * (card_h + gap)
            is_best = (i == 0)
            pts = chamfer_points(x + 10, cy0, x + w - 10, cy0 + card_h, 5)
            c.create_polygon(
                pts,
                fill=pal["green_bg"] if is_best else pal["card"],
                outline=pal["green"] if is_best else pal["edge_dim"],
                width=1,
            )
            mid_y = cy0 + card_h // 2
            ico = self._icon(item["icon"], 16, pal["green"] if is_best else pal["cyan"], badge_bg="#0a2d2d" if is_best else "#0a2744")
            c.create_image(x + 25, mid_y, image=ico)
            max_rw = max(50, (x + w - 34) - (x + 40))
            c.create_text(x + 40, mid_y - 5, anchor="w", text=fit_text_px(item["title"], "ui_semi", 9, max_rw), fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))
            c.create_text(x + 40, mid_y + 7, anchor="w", text=fit_text_px(item["sub"], "ui", 8, max_rw), fill=pal["dim"], font=px_font(FONT_UI, 8))
            if is_best:
                b_ico = self._icon("calendar", 14, pal["green"])
                c.create_image(x + w - 22, mid_y, image=b_ico)
            else:
                c.create_text(x + w - 18, mid_y, text=">", fill=pal["dim"], font=px_font(FONT_MONO, 10, "bold"))
            if item.get("action"):
                self._reg_hit(x + 10, cy0, x + w - 10, cy0 + card_h, f"rn_{i}", item["action"])

        # Lower circuit-textured Live Intelligence Feed console
        feed_y = top_y + len(cards) * (card_h + gap) + 4
        feed_h = (y + h) - feed_y - 8
        if feed_h >= 42:
            pts = chamfer_points(x + 10, feed_y, x + w - 10, feed_y + feed_h, 5)
            c.create_polygon(pts, fill="#051326" if self.mode == "dark" else "#edf4fb", outline=pal["divider"], width=1)
            self._feed_win_id = c.create_window(x + 13, feed_y + 3, width=w - 26, height=feed_h - 6, anchor="nw", window=self.feed)

    # ---------------- Column 4: Quick Actions, LLM Status, Voice Commands, Emergency ----------------
    def _draw_quick_actions(self, snap, pal):
        x, y, w, h = self._draw_panel_bg("quick_actions", "QUICK ACTIONS", ">>", pal["cyan"], right_cb=self.cb["cmd_palette"])
        c = self.canvas
        actions = [
            ("mic", "VOICE COMMAND", self.cb["toggle_mic"]),
            ("calendar", "OPEN CALENDAR", self.cb["open_schedule"]),
            ("scan", "SYSTEM SCAN", self.cb["run_system_scan"]),
        ]
        top_y = y + 34
        gap = 6
        bh = max(26, (h - 42 - gap * 2) // 3)
        bw = w - 20
        for i, (ico_k, lbl, fn) in enumerate(actions):
            by = top_y + i * (bh + gap)
            b_img = self.cache.get(("btn", bw, bh, "dark", self.mode), lambda: render_glow_button(bw, bh, "dark", 5, self.mode))
            c.create_image(x + 10, by, anchor="nw", image=b_img)
            ico = self._icon(ico_k, 16, pal["cyan_bright"])
            c.create_image(x + 28, by + bh // 2, image=ico)
            c.create_text(x + 44, by + bh // 2, anchor="w", text=lbl, fill=pal["text_hi"], font=px_font(FONT_DISPLAY, 10, "bold"))
            self._reg_hit(x + 10, by, x + 10 + bw, by + bh, f"qa_{i}", fn)

    def _draw_llm_status(self, snap, pal):
        providers = snap["providers"]
        conn_n = sum(1 for p in providers if p["online"])
        x, y, w, h = self._draw_panel_bg("llm_status", "LLM STATUS", f"{conn_n} CONNECTED", pal["green"])
        c = self.canvas
        top_y = y + 31
        foot_link_h = 20
        row_h = max(22, (h - 36 - foot_link_h) // max(1, len(providers)))
        for i, p in enumerate(providers[:5]):
            ry = top_y + i * row_h
            cy = ry + row_h // 2
            if i > 0:
                c.create_line(x + 12, ry, x + w - 12, ry, fill=pal["divider"])
            ico = self._icon(p["icon"], 18, p["color"], badge_bg="#0c2642")
            c.create_image(x + 23, cy, image=ico)
            c.create_text(x + 38, cy - 5, anchor="w", text=p["name"], fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))
            st_col = pal["green"] if p["online"] else (pal["amber"] if p.get("standby") else pal["red"])
            c.create_text(x + 38, cy + 6, anchor="w", text=p["status"], fill=st_col, font=px_font(FONT_UI, 8))
            c.create_oval(x + w - 18, cy - 3, x + w - 12, cy + 3, fill=st_col, outline="")
            self._reg_hit(x + 8, ry, x + w - 8, ry + row_h, f"llm_row_{i}", self.cb["test_llm"])

        c.create_line(x + 12, y + h - foot_link_h - 2, x + w - 12, y + h - foot_link_h - 2, fill=pal["divider"])
        mp = c.create_text(x + w // 2, y + h - 11, text="Manage Providers >", fill=pal["cyan"], font=px_font(FONT_UI, 9, "bold"))
        bb = c.bbox(mp)
        if bb:
            self._reg_hit(x + 10, y + h - 22, x + w - 10, y + h - 2, "manage_providers", lambda: self.cb["select_tab"]("AI CORE"))

    def _draw_voice_commands(self, snap, pal):
        def _cycle_filter():
            opts = ("Today", "Frequent", "System")
            self._cmd_filter = opts[(opts.index(self._cmd_filter) + 1) % len(opts)]
            self.redraw_full()

        x, y, w, h = self._draw_panel_bg("voice_cmds", "VOICE COMMANDS", f"{self._cmd_filter} ▾", pal["dim"], right_cb=_cycle_filter)
        c = self.canvas
        cmds = snap["voice_cmds"].get(self._cmd_filter, snap["voice_cmds"]["Today"])[:4]
        top_y = y + 32
        foot_h = 22
        row_h = max(22, (h - 38 - foot_h) // 4)
        for i, (label, raw_cmd) in enumerate(cmds):
            ry = top_y + i * row_h
            cy = ry + row_h // 2
            if i > 0:
                c.create_line(x + 12, ry, x + w - 12, ry, fill=pal["divider"])
            c.create_oval(x + 15, cy - 5, x + 25, cy + 5, outline=pal["cyan"], width=1)
            c.create_text(x + 32, cy, anchor="w", text=label[:26], fill=pal["text"], font=px_font(FONT_UI, 10))
            self._reg_hit(x + 10, ry + 1, x + w - 10, ry + row_h - 1, f"vcmd_{i}", lambda cmd=raw_cmd: self.cb["run_command"](cmd))

        c.create_line(x + 12, y + h - foot_h - 2, x + w - 12, y + h - foot_h - 2, fill=pal["divider"])
        c.create_text(x + w // 2, y + h - 12, text="View All Commands >", fill=pal["cyan"], font=px_font(FONT_UI, 9, "bold"))
        self._reg_hit(x + 10, y + h - 22, x + w - 10, y + h - 2, "view_all_cmds", self.cb["cmd_palette"])

    def _draw_emergency(self, snap, pal):
        x, y, w, h = self._draw_panel_bg("emergency", "EMERGENCY", danger=True)
        c = self.canvas
        tgt = self._icon("target", 16, pal["red"])
        c.create_image(x + w - 18, y + 15, image=tgt)

        top_y = y + 35
        gap = 7
        bw = w - 20
        bh = max(28, (h - 45 - gap) // 2)

        # EMERGENCY STOP button
        red_img = self.cache.get(("btn", bw, bh, "red", self.mode), lambda: render_glow_button(bw, bh, "red", 6, self.mode))
        c.create_image(x + 10, top_y, anchor="nw", image=red_img)
        p_ico = self._icon("power_btn", 16, "#ffffff")
        c.create_image(x + 30, top_y + bh // 2, image=p_ico)
        c.create_text(x + 48, top_y + bh // 2, anchor="w", text="EMERGENCY STOP", fill="#ffffff", font=px_font(FONT_DISPLAY, 11, "bold"))
        self._reg_hit(x + 10, top_y, x + 10 + bw, top_y + bh, "emergency_stop", self.cb["emergency_stop"])

        # TAKE CONTROL button
        by2 = top_y + bh + gap
        blue_img = self.cache.get(("btn", bw, bh, "blue", self.mode), lambda: render_glow_button(bw, bh, "blue", 6, self.mode))
        c.create_image(x + 10, by2, anchor="nw", image=blue_img)
        s_ico = self._icon("shield", 16, "#ffffff")
        c.create_image(x + 30, by2 + bh // 2, image=s_ico)
        c.create_text(x + 48, by2 + bh // 2, anchor="w", text="TAKE CONTROL", fill="#ffffff", font=px_font(FONT_DISPLAY, 11, "bold"))
        self._reg_hit(x + 10, by2, x + 10 + bw, by2 + bh, "take_control", self.cb["take_control"])

    # ---------------- Bottom Footer Bar ----------------
    def _draw_footer(self, snap, pal):
        x, y, w, h = self._rects["footer"]
        c = self.canvas
        c.create_line(x, y + 1, x + w, y + 1, fill=pal["edge"])
        c.create_line(x + int(w * 0.15), y + h - 2, x + int(w * 0.85), y + h - 2, fill=pal["green"], width=2)

        # Left stats: JARVIS OS, WEATHER, NETWORK
        arc = self.cache.get(("arc", 24, False, self.mode), lambda: render_arc_reactor(24, False, self.mode))
        c.create_image(x + 20, y + h // 2, image=arc)
        c.create_text(x + 38, y + 14, anchor="w", text="JARVIS OS", fill=pal["dim"], font=px_font(FONT_DISPLAY, 9, "bold"))
        c.create_text(x + 38, y + 28, anchor="w", text=VERSION, fill=pal["text_hi"], font=px_font(FONT_MONO, 10, "bold"))

        wx_x = x + 114
        c.create_line(wx_x - 10, y + 8, wx_x - 10, y + h - 8, fill=pal["divider"])
        w_ico = self._icon("weather", 20, pal["amber"])
        c.create_image(wx_x + 8, y + h // 2, image=w_ico)
        c.create_text(wx_x + 24, y + 14, anchor="w", text="WEATHER", fill=pal["dim"], font=px_font(FONT_DISPLAY, 9, "bold"))
        c.create_text(wx_x + 24, y + 28, anchor="w", text=snap["weather"][:22], fill=pal["text_hi"], font=px_font(FONT_UI, 9, "bold"))

        nx_x = wx_x + 152
        c.create_line(nx_x - 10, y + 8, nx_x - 10, y + h - 8, fill=pal["divider"])
        n_ok = snap["net_online"]
        n_ico = self._icon("net", 16, pal["green"] if n_ok else pal["red"])
        c.create_image(nx_x + 6, y + h // 2, image=n_ico)
        c.create_text(nx_x + 20, y + 14, anchor="w", text="NETWORK", fill=pal["dim"], font=px_font(FONT_DISPLAY, 9, "bold"))
        c.create_text(nx_x + 20, y + 28, anchor="w", text="Excellent" if n_ok else "Offline", fill=pal["green"] if n_ok else pal["red"], font=px_font(FONT_UI, 9, "bold"))

        # Center TALK TO JARVIS glowing pill + decorative flanking wave flares
        bw, bh = min(210, max(164, int(w * 0.145))), 30
        bx = x + w // 2 - bw // 2
        by = y + (h - bh) // 2
        # Flanking wave glow lines (shrink cleanly on narrower windows)
        wave_bars = 12 if w >= 1340 else (7 if w >= 1180 else 3)
        for side in (-1, 1):
            base_x = bx - 8 if side == -1 else bx + bw + 8
            for k in range(wave_bars):
                fx = base_x + side * k * 5
                amp = int(9 * math.exp(-k * 0.18) * (0.4 + 0.6 * ((k + 1) % 2)))
                c.create_line(fx, y + h // 2 - amp, fx, y + h // 2 + amp, fill=pal["cyan"], width=2)

        btn_style = "cyan"
        b_img = self.cache.get(("btn", bw, bh, btn_style, self.mode), lambda: render_glow_button(bw, bh, btn_style, 8, self.mode))
        c.create_image(bx, by, anchor="nw", image=b_img)
        m_ico = self._icon("mic", 14, "#2de89d" if snap["running"] else "#ffffff")
        c.create_image(bx + 24, by + bh // 2, image=m_ico)
        b_txt = "LISTENING • TAP TO STOP" if snap["running"] else "TALK TO JARVIS"
        c.create_text(bx + bw // 2 + 8, by + bh // 2, text=b_txt, fill="#ffffff", font=px_font(FONT_DISPLAY, 10 if snap["running"] else 11, "bold"))
        self._reg_hit(bx, by, bx + bw, by + bh, "footer_talk_btn", self.cb["toggle_mic"])

        # Right Toggles cluster (left-to-right starting after center pill)
        rx = x + w - 10
        # 4. Connect Jarvis App
        ph_on = snap["phone_connected"]
        ph_col = pal["green"] if ph_on else pal["text"]
        t4 = c.create_text(rx, y + h // 2, anchor="e", text="Connect Jarvis App", fill=ph_col, font=px_font(FONT_UI, 9, "bold" if ph_on else "normal"))
        bb = c.bbox(t4)
        if bb:
            p_ico = self._icon("phone", 14, pal["green"] if ph_on else pal["dim"])
            c.create_image(bb[0] - 10, y + h // 2, image=p_ico)
            self._reg_hit(bb[0] - 22, y + 4, rx + 4, y + h - 4, "footer_phone", self.cb["show_phone_qr"])
            rx = bb[0] - 32

        # 3. Free Hand
        h_on = snap["hand_on"]
        h_col = pal["green"] if h_on else pal["text"]
        t3 = c.create_text(rx, y + h // 2, anchor="e", text="Free Hand", fill=h_col, font=px_font(FONT_UI, 9, "bold" if h_on else "normal"))
        bb = c.bbox(t3)
        if bb:
            h_ico = self._icon("hand", 14, pal["green"] if h_on else pal["dim"])
            c.create_image(bb[0] - 10, y + h // 2, image=h_ico)
            self._reg_hit(bb[0] - 22, y + 4, rx + 4, y + h - 4, "footer_hand", self.cb["toggle_hand"])
            rx = bb[0] - 32

        # 2. Speak responses
        sp_on = not snap["tts_muted"]
        sp_col = pal["text"] if sp_on else pal["dim"]
        t2 = c.create_text(rx, y + h // 2, anchor="e", text="Speak responses", fill=sp_col, font=px_font(FONT_UI, 9))
        bb = c.bbox(t2)
        if bb:
            s_ico = self._icon("speaker", 14, pal["cyan"] if sp_on else pal["red"])
            c.create_image(bb[0] - 10, y + h // 2, image=s_ico)
            self._reg_hit(bb[0] - 22, y + 4, rx + 4, y + h - 4, "footer_speak", self.cb["toggle_speak"])
            rx = bb[0] - 32

        # 1. Auto-approve pill toggle
        aa_on = snap["auto_approve"]
        pw, ph_s = 32, 16
        px_t = rx - pw
        py_t = y + h // 2 - ph_s // 2
        c.create_polygon(chamfer_points(px_t, py_t, px_t + pw, py_t + ph_s, 6), fill=pal["green_bg"] if aa_on else "#0b2038", outline=pal["green"] if aa_on else pal["edge"], width=1)
        c.create_text(px_t + pw // 2, y + h // 2, text="ON" if aa_on else "OFF", fill=pal["green"] if aa_on else pal["text"], font=px_font(FONT_MONO, 8, "bold"))
        t1 = c.create_text(px_t - 6, y + h // 2, anchor="e", text="Auto-approve", fill=pal["text"], font=px_font(FONT_UI, 9))
        bb = c.bbox(t1)
        if bb:
            self._reg_hit(bb[0] - 6, y + 4, rx + 4, y + h - 4, "footer_auto_approve", self.cb["toggle_auto_approve"])

    # ---------------- 25fps Animation: Mark 85 Globe + Live Waveform ----------------
    def animate_frame(self, force=False):
        if self.active_tab != "COMMAND CENTER":
            return
        c = self.canvas
        pal = THEMES[self.mode]
        t = time.time()

        # Update clock text cleanly without full redraw
        if hasattr(self, "clock_item") and self.clock_item:
            try:
                c.itemconfig(self.clock_item, text=datetime.datetime.now().strftime("%I:%M:%S %p"))
            except Exception:
                pass

        # 1. Animate Mark 85 Holographic Globe & Orbital Rings
        if self._globe_rect:
            c.delete("anim_globe")
            gx, gy, gw, gh = self._globe_rect
            cx = gx + gw * 0.50
            cy = gy + gh * 0.45
            am = self.cb["get_audio_meter"]()
            listening = self._last_snapshot.get("running", False)
            speaking = am.get("speaking", False)
            R = min(gw, gh) * 0.31 * (1.0 + 0.03 * math.sin(t * (5.5 if (listening or speaking) else 2.2)))

            # Outer glowing aura rings
            for k in range(3):
                r = R * (1.16 + 0.13 * k)
                c.create_oval(cx - r, cy - r, cx + r, cy + r, outline="#0e4f8a" if k else "#1a7dc9", dash=(3, 7), tags=("anim_globe",))

            # Soft radial Pillow sphere aura + wireframe shell
            aura_sz = max(80, int(R * 2.55))
            aura_img = self.cache.get(("sphere_aura", aura_sz, self.mode), lambda: render_sphere_aura(aura_sz, self.mode))
            c.create_oval(cx - R, cy - R, cx + R, cy + R, fill="#062247" if self.mode == "dark" else "#d9ecfb", outline=pal["cyan_bright"], width=2, tags=("anim_globe",))
            c.create_oval(cx - R * 0.92, cy - R * 0.92, cx + R * 0.92, cy + R * 0.92, outline="#1b74bd", width=1, tags=("anim_globe",))

            # Rotating meridians
            for i in range(6):
                ang = t * 0.55 + i * math.pi / 6
                wd = max(2, R * abs(math.cos(ang)))
                col = "#2498e0" if (i % 2 == 0) else "#1563a8"
                c.create_oval(cx - wd, cy - R, cx + wd, cy + R, outline=col, tags=("anim_globe",))

            # Latitudes
            for lat in (-0.65, -0.35, 0.0, 0.35, 0.65):
                half = R * math.sqrt(max(0.0, 1.0 - lat * lat))
                yy = cy + R * lat
                c.create_oval(cx - half, yy - half * 0.19, cx + half, yy + half * 0.19, outline="#1c7cc7", tags=("anim_globe",))

            # Glowing constellation nodes & polygonal network lines on globe surface
            vis_nodes = []
            for i in range(16):
                a = t * 0.65 + i * (2 * math.pi / 16)
                lat = math.sin(i * 1.7 + t * 0.4) * 0.72
                rx = R * math.sqrt(max(0.0, 1.0 - lat * lat))
                nx = cx + rx * math.cos(a)
                ny = cy + R * lat
                if math.sin(a) > -0.25:
                    vis_nodes.append((nx, ny))
                    c.create_oval(nx - 2, ny - 2, nx + 2, ny + 2, fill=pal["cyan_bright"], outline="", tags=("anim_globe",))
            for idx_n in range(len(vis_nodes) - 1):
                p1, p2 = vis_nodes[idx_n], vis_nodes[idx_n + 1]
                if (p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2 < (R * 0.85) ** 2:
                    c.create_line(p1[0], p1[1], p2[0], p2[1], fill="#1b86d6", width=1, tags=("anim_globe",))

            # Composite smooth Gaussian sphere aura + core contrast scrim
            c.create_image(cx, cy, image=aura_img, tags=("anim_globe",))

            # Tilted Orbital Ring 1 (Electric Cyan)
            pts_c = []
            rx1, ry1, tilt1 = R * 1.48, R * 0.34, -0.28
            for k in range(49):
                th = k * (2 * math.pi / 48)
                px0, py0 = rx1 * math.cos(th), ry1 * math.sin(th)
                pxr = px0 * math.cos(tilt1) - py0 * math.sin(tilt1)
                pyr = px0 * math.sin(tilt1) + py0 * math.cos(tilt1)
                pts_c.extend([cx + pxr, cy + pyr])
            c.create_line(*pts_c, fill=pal["cyan"], width=2, smooth=True, tags=("anim_globe",))

            # Orbiting cyan beacon
            th_c = t * 1.2
            bx0, by0 = rx1 * math.cos(th_c), ry1 * math.sin(th_c)
            bx = cx + bx0 * math.cos(tilt1) - by0 * math.sin(tilt1)
            by = cy + bx0 * math.sin(tilt1) + by0 * math.cos(tilt1)
            c.create_oval(bx - 4, by - 4, bx + 4, by + 4, fill="#ffffff", outline=pal["cyan"], width=2, tags=("anim_globe",))

            # Tilted Orbital Ring 2 (Warm Amber Gold)
            pts_a = []
            rx2, ry2, tilt2 = R * 1.42, R * 0.42, 0.58
            for k in range(49):
                th = k * (2 * math.pi / 48)
                px0, py0 = rx2 * math.cos(th), ry2 * math.sin(th)
                pxr = px0 * math.cos(tilt2) - py0 * math.sin(tilt2)
                pyr = px0 * math.sin(tilt2) + py0 * math.cos(tilt2)
                pts_a.extend([cx + pxr, cy + pyr])
            c.create_line(*pts_a, fill=pal["amber"], width=2, smooth=True, tags=("anim_globe",))

            # Orbiting gold beacon
            th_a = -t * 0.95 + 1.2
            ax0, ay0 = rx2 * math.cos(th_a), ry2 * math.sin(th_a)
            ax = cx + ax0 * math.cos(tilt2) - ay0 * math.sin(tilt2)
            ay = cy + ax0 * math.sin(tilt2) + ay0 * math.cos(tilt2)
            c.create_oval(ax - 4, ay - 4, ax + 4, ay + 4, fill="#fff4d2", outline=pal["amber"], width=2, tags=("anim_globe",))

            # Center Typography: JARVIS / AI CORE / v1.0.68
            c.create_text(cx + 1, cy - 11, text="JARVIS", fill="#08305c", font=px_font(FONT_DISPLAY, max(20, int(R * 0.42)), "bold"), tags=("anim_globe",))
            c.create_text(cx, cy - 13, text="JARVIS", fill="#ffffff" if self.mode == "dark" else pal["text_hi"], font=px_font(FONT_DISPLAY, max(20, int(R * 0.42)), "bold"), tags=("anim_globe",))
            c.create_text(cx, cy + int(R * 0.21), text="A I   C O R E", fill=pal["cyan_bright"], font=px_font(FONT_DISPLAY, max(10, int(R * 0.16)), "bold"), tags=("anim_globe",))
            c.create_text(cx + 1, cy + int(R * 0.41) + 1, text=VERSION, fill="#04152c", font=px_font(FONT_MONO, max(9, int(R * 0.13)), "bold"), tags=("anim_globe",))
            c.create_text(cx, cy + int(R * 0.41), text=VERSION, fill="#eaf7ff" if self.mode == "dark" else pal["text"], font=px_font(FONT_MONO, max(9, int(R * 0.13)), "bold"), tags=("anim_globe",))

        # 2. Animate Symmetrical Glowing Audio Waveform
        if self._wave_rect:
            c.delete("anim_wave")
            wx, wy, ww, wh = self._wave_rect
            mid_y = wy + wh / 2.0
            am = self.cb["get_audio_meter"]()
            lvl = am.get("level", 0.0) if (t - am.get("ts", 0.0) < 0.6) else 0.0
            norm_lvl = min(1.0, max(0.0, lvl / 2400.0))
            if am.get("speaking"):
                energy = 0.65 + 0.30 * abs(math.sin(t * 9.0))
            elif self._last_snapshot.get("running"):
                energy = max(0.28, norm_lvl)
            else:
                energy = 0.16

            # Center horizontal baseline laser
            c.create_line(wx, mid_y, wx + ww, mid_y, fill=pal["cyan"], width=1, tags=("anim_wave",))
            n_bars = max(24, min(48, int(ww // 6)))
            step = ww / n_bars
            for i in range(n_bars):
                bx = wx + (i + 0.5) * step
                # Gaussian envelope peaking at center + dual harmonic ripple
                pos = (i / max(1, n_bars - 1)) * 2.0 - 1.0
                env = math.exp(-2.8 * pos * pos)
                osc = 0.45 + 0.55 * abs(math.sin(t * (7.5 if energy > 0.25 else 2.6) + i * 0.48) * math.cos(t * 3.1 - i * 0.22))
                bar_h = max(3, (wh * 0.46) * env * osc * (0.45 + 0.9 * energy))
                # Outer glow bar + bright core bar
                c.create_line(bx, mid_y - bar_h, bx, mid_y + bar_h, fill="#1078c8", width=4, tags=("anim_wave",))
                c.create_line(bx, mid_y - bar_h * 0.72, bx, mid_y + bar_h * 0.72, fill=pal["cyan_bright"], width=2, tags=("anim_wave",))
                if bar_h > 8:
                    c.create_line(bx, mid_y - bar_h * 0.35, bx, mid_y + bar_h * 0.35, fill="#eefaff", width=1, tags=("anim_wave",))

        # 3. Refresh pipeline pills if phase changed
        phase = self._pipeline_phase
        am_ph = self.cb["get_audio_meter"]().get("phase", "idle")
        if am_ph != "idle":
            phase = am_ph
        if phase != getattr(self, "_rendered_phase", None):
            self._rendered_phase = phase
            self._pipeline_phase = phase
            for pk in self._pipe_rects:
                self._draw_single_pipe_pill(pk, pal)
            if hasattr(self, "voice_status_item"):
                try:
                    st_txt = (self._status_bar_text or "STANDBY").upper()[:26]
                    c.itemconfig(self.voice_status_item, text=st_txt)
                except Exception:
                    pass
