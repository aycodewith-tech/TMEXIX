#!/usr/bin/env python3
"""
TMEX Buddy — compact chat widget
=====================================
A tiny popup-style chat window that shares the EXACT SAME configuration,
memory, providers, API keys, agents, MCP servers, plugins, and logic as
app.py. Nothing about the core engine is duplicated — every class and
data file is imported directly from app.py.

Features:
  • Chat-bubble UI with right-aligned user bubbles and left-aligned agent
    bubbles, loaded from the shared memory on open
  • Vision indicator (👁) next to the agent name when the active model
    supports images (gpt-4o, claude-sonnet-4-5, gemini-1.5-pro, …)
  • Long-term mode toggle in settings (persisted, applied per task)
  • Full settings dialog: agent picker, API key editor with delete,
    numeric settings (max_rounds, long_term_max_rounds, watchdogs,
    retries), and behavior toggles
  • Collapsible live monitor panel showing running + recent tasks
  • Same confirmation broker, task monitor, and cancel semantics as app.py

Run:
    python3 buddyapp.py
"""

import os
import sys
import time
import queue
import threading
import tkinter as tk
from tkinter import ttk, messagebox

# ---------------------------------------------------------------------------
# Reuse everything from app.py
# ---------------------------------------------------------------------------
import app as core
from app import (
    VERSION,
    THEME,
    PROVIDER_META,
    AgentManager,
    TaskMonitor,
    ConfirmationBroker,
    PerfMonitor,
    PluginManager,
    MCPManager,
    BrowserSession,
    apply_theme,
    UI_FONT,
    UI_FONT_SMALL,
    UI_FONT_BOLD,
    UI_FONT_LARGE,
    UI_FONT_TITLE,
    MONO_FONT,
    _model_supports_vision,
    _fit_window,
    install_click_focus_fix,
    present_modal,
    wire_modal_close,
    ensure_front,
)


# ---------------------------------------------------------------------------
# Buddy window
# ---------------------------------------------------------------------------
class BuddyApp:
    def __init__(self, root):
        self.root = root
        root.title("TMEX Buddy")
        apply_theme(root)
        _fit_window(root, 440, 660, min_w=340, min_h=460)
        install_click_focus_fix(root)

        # ---- Shared engine -------------------------------------------
        self.monitor = TaskMonitor()
        self.monitor.on_change = self._schedule_refresh_monitor
        self.confirm = ConfirmationBroker(root)
        self.perf = PerfMonitor()
        self.plugin_mgr = PluginManager()
        self.mcp_mgr = MCPManager()
        self.manager = AgentManager(
            self.monitor, self.confirm,
            ui_cb=self._on_agent_event,
            perf=self.perf,
            plugin_mgr=self.plugin_mgr,
            mcp_mgr=self.mcp_mgr,
        )
        self.confirm.auto_yes = bool(
            self.manager.settings.get("auto_confirm", False))

        # ---- State ----------------------------------------------------
        self.current_agent = None
        self.output_queue = queue.Queue()
        self.ui_events = queue.Queue()
        self._monitor_pending = False
        self._is_running = False
        self._task_started = 0.0
        self._task_long_term = False
        self._watchdog_seconds = int(
            self.manager.settings.get("watchdog_seconds", 600))
        self._monitor_visible = False
        self._run_start_mark = "run_start"
        self._long_term_default = bool(
            self.manager.settings.get("buddy_long_term_default", False))

        # ---- Build ----------------------------------------------------
        self._build()
        self._load_last_agent()

        root.after(100, self._poll_output)
        root.after(120, self._poll_ui)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------
    # Build
    # ------------------------------------------------------------------
    def _build(self):
        # ---- Header: agent selector + icons ----
        header = ttk.Frame(self.root)
        header.pack(fill=tk.X, padx=8, pady=(8, 4))

        self.agent_var = tk.StringVar()
        self.agent_combo = ttk.Combobox(
            header, textvariable=self.agent_var,
            state="readonly", width=18, font=UI_FONT)
        self.agent_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.agent_combo.bind("<<ComboboxSelected>>", self._on_agent_change)

        # Vision badge — shows 👁 when active model supports images
        self.vision_badge = tk.Label(
            header, text="", font=UI_FONT_SMALL,
            bg=THEME["bg"], fg=THEME["success"])
        self.vision_badge.pack(side=tk.LEFT, padx=(4, 0))

        ttk.Button(header, text="🗑", width=3, style="Ghost.TButton",
                   command=self._clear_chat).pack(side=tk.RIGHT, padx=(4, 0))
        ttk.Button(header, text="⚙", width=3, style="Ghost.TButton",
                   command=self._open_settings).pack(side=tk.RIGHT, padx=(4, 0))

        # ---- Session bar ----
        sbar = ttk.Frame(self.root)
        sbar.pack(fill=tk.X, padx=8, pady=(0, 4))
        ttk.Label(sbar, text="Session:", style="Sub.TLabel"
                  ).pack(side=tk.LEFT)
        self.session_var = tk.StringVar()
        self.session_combo = ttk.Combobox(
            sbar, textvariable=self.session_var,
            state="readonly", width=20, font=UI_FONT_SMALL)
        self.session_combo.pack(side=tk.LEFT, padx=(4, 4), fill=tk.X,
                                expand=True)
        self.session_combo.bind("<<ComboboxSelected>>",
                                self._on_session_selected)
        ttk.Button(sbar, text="+", width=3, style="Ghost.TButton",
                   command=self._new_session).pack(side=tk.LEFT)
        ttk.Button(sbar, text="✎", width=3, style="Ghost.TButton",
                   command=self._rename_session).pack(side=tk.LEFT)
        ttk.Button(sbar, text="✕", width=3, style="Ghost.TButton",
                   command=self._delete_session).pack(side=tk.LEFT)

        self._refresh_sessions()
        ttk.Button(header, text="📊", width=3, style="Ghost.TButton",
                   command=self._toggle_monitor).pack(side=tk.RIGHT, padx=(4, 0))

        # ---- Chat area ----
        self.chat_frame = ttk.Frame(self.root)
        self.chat_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(4, 4))

        self.chat_text = tk.Text(
            self.chat_frame, wrap=tk.WORD, height=18,
            bg=THEME["panel"], fg=THEME["text"],
            insertbackground=THEME["text"],
            selectbackground=THEME["accent"],
            selectforeground="#0b1220",
            relief="flat", highlightthickness=1,
            highlightbackground=THEME["border"],
            highlightcolor=THEME["accent"],
            padx=8, pady=8, font=UI_FONT, state=tk.DISABLED)
        chat_sb = tk.Scrollbar(
            self.chat_frame, command=self.chat_text.yview,
            bg=THEME["panel_alt"], troughcolor=THEME["panel"],
            relief="flat", width=8)
        self.chat_text.configure(yscrollcommand=chat_sb.set)
        self.chat_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        chat_sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._setup_chat_tags()

        # ---- Live monitor (hidden by default) ----
        self.monitor_frame = ttk.Frame(self.root, style="Card.TFrame")

        mh = ttk.Frame(self.monitor_frame, style="Card.TFrame")
        mh.pack(fill=tk.X, padx=6, pady=(4, 2))
        ttk.Label(mh, text="Live tasks", style="CardDim.TLabel"
                  ).pack(side=tk.LEFT)
        self.mon_count = ttk.Label(mh, text="", style="CardDim.TLabel")
        self.mon_count.pack(side=tk.RIGHT)

        tw = tk.Frame(self.monitor_frame, bg=THEME["panel"])
        tw.pack(fill=tk.X, padx=6, pady=(0, 6))
        self.task_tree = ttk.Treeview(
            tw, columns=("status", "agent", "duration"),
            show="headings", height=3)
        self.task_tree.heading("status", text="")
        self.task_tree.heading("agent", text="Agent")
        self.task_tree.heading("duration", text="Time")
        self.task_tree.column("status", width=24, anchor="center",
                              stretch=False)
        self.task_tree.column("agent", width=200, anchor="w")
        self.task_tree.column("duration", width=60, anchor="e", stretch=False)
        self.task_tree.pack(fill=tk.X, expand=True)
        for tag, col in [("running", THEME["warning"]),
                         ("done", THEME["success"])]:
            self.task_tree.tag_configure(tag, foreground=col)
        self.task_tree.bind("<<TreeviewSelect>>", self._on_task_select)

        self.mon_log = tk.Text(
            self.monitor_frame, height=3, wrap=tk.WORD,
            bg=THEME["panel_alt"], fg=THEME["text_dim"],
            relief="flat", highlightthickness=0, padx=6, pady=4,
            font=MONO_FONT, state=tk.DISABLED)
        self.mon_log.pack(fill=tk.X, padx=6, pady=(0, 6))

        # ---- Composer ----
        self.composer = ttk.Frame(self.root, style="Card.TFrame")
        self.composer.pack(fill=tk.X, padx=8, pady=(0, 8))

        self.input_text = tk.Text(
            self.composer, height=2, wrap=tk.WORD,
            bg=THEME["panel_alt"], fg=THEME["text"],
            insertbackground=THEME["text"],
            selectbackground=THEME["accent"],
            selectforeground="#0b1220",
            relief="flat", highlightthickness=1,
            highlightbackground=THEME["border"],
            highlightcolor=THEME["accent"],
            padx=8, pady=6, font=UI_FONT)
        self.input_text.pack(fill=tk.X, padx=6, pady=(6, 4))
        self.input_text.bind("<Return>", self._on_enter)
        self.input_text.bind("<Shift-Return>", lambda e: None)
        self.input_text.bind("<Control-Return>",
                             lambda e: (self._run(), "break")[1])

        bar = ttk.Frame(self.composer, style="Card.TFrame")
        bar.pack(fill=tk.X, padx=6, pady=(0, 6))

        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(bar, textvariable=self.status_var,
                  style="CardDim.TLabel").pack(side=tk.LEFT)

        self.send_btn = ttk.Button(bar, text="Send ➤",
                                   style="Accent.TButton",
                                   command=self._run)
        self.send_btn.pack(side=tk.RIGHT)
        self.stop_btn = ttk.Button(bar, text="■", width=3,
                                   style="Stop.TButton",
                                   command=self._stop, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.RIGHT, padx=(0, 4))

        self.root.bind("<Escape>",
                       lambda e: self._stop() if self._is_running else None)

    def _setup_chat_tags(self):
        t = self.chat_text
        t.tag_config("user_badge", foreground=THEME["accent_hi"],
                     font=UI_FONT_BOLD, justify=tk.RIGHT,
                     lmargin1=60, rmargin=4, spacing1=8, spacing3=2)
        t.tag_config("user_msg", foreground=THEME["text"],
                     justify=tk.RIGHT, lmargin1=60, rmargin=4, spacing3=6)
        t.tag_config("agent_badge", foreground=THEME["success"],
                     font=UI_FONT_BOLD, justify=tk.LEFT,
                     lmargin1=4, rmargin=60, spacing1=8, spacing3=2)
        t.tag_config("agent_msg", foreground=THEME["text"],
                     justify=tk.LEFT, lmargin1=4, rmargin=60, spacing3=6)
        t.tag_config("tool_dim", foreground=THEME["text_dim"],
                     font=UI_FONT_SMALL, justify=tk.LEFT,
                     lmargin1=8, rmargin=40, spacing1=2)
        t.tag_config("sys_dim", foreground=THEME["text_dim"],
                     font=UI_FONT_SMALL, justify=tk.CENTER,
                     spacing1=4, spacing3=4)
        t.tag_config("error", foreground=THEME["danger"],
                     font=UI_FONT, justify=tk.LEFT, lmargin1=4)

    # ------------------------------------------------------------------
    # Agent selection
    # ------------------------------------------------------------------
    def _refresh_agent_combo(self):
        names = self.manager.get_agent_names()
        self.agent_combo.configure(values=names)
        if self.current_agent and self.current_agent in names:
            self.agent_var.set(self.current_agent)

    def _load_last_agent(self):
        names = self.manager.get_agent_names()
        if not names:
            return
        last = self.manager.settings.get("buddy_last_agent")
        if last and last in names:
            self.current_agent = last
        else:
            for pref in ("Web Researcher (Agentic)", "Auto-Pilot (Agentic)"):
                if pref in names:
                    self.current_agent = pref
                    break
            else:
                self.current_agent = names[0]
        self._refresh_agent_combo()
        self._update_vision_badge()
        self._load_history_to_chat()

    def _on_agent_change(self, *_):
        name = self.agent_var.get()
        if not name or name == self.current_agent:
            return
        if self._is_running:
            messagebox.showinfo(
                "Busy",
                "A task is running. Stop it before switching agents.",
                parent=self.root)
            self.agent_var.set(self.current_agent or "")
            return
        self.current_agent = name
        self.manager.settings["buddy_last_agent"] = name
        self.manager.save_settings()
        self._update_vision_badge()
        self._load_history_to_chat()

    def _update_vision_badge(self):
        if not self.current_agent:
            self.vision_badge.config(text="")
            return
        agent = self.manager.get_agent(self.current_agent)
        if _model_supports_vision(agent.get("provider"),
                                  agent.get("model")):
            self.vision_badge.config(text="👁", fg=THEME["success"])
        else:
            self.vision_badge.config(text="")

    # ------------------------------------------------------------------
    # Chat rendering
    # ------------------------------------------------------------------
    def _append_chat(self, text, tag):
        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.insert(tk.END, text, tag)
        self.chat_text.config(state=tk.DISABLED)
        self.chat_text.see(tk.END)

    def _load_history_to_chat(self):
        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.delete("1.0", tk.END)
        self.chat_text.config(state=tk.DISABLED)

        if not self.current_agent:
            self._append_chat(
                "No agents available.\nCreate one in app.py or edit "
                "settings.\n", "sys_dim")
            return

        mem = self.manager.get_memory(self.current_agent)
        msgs = mem.get_messages() if mem else []

        if not msgs:
            self._append_chat(
                f"👋 Hi! I'm your buddy.\n"
                f"Agent: {self.current_agent}\n"
                f"Type a message below to start.\n", "sys_dim")
            return

        for m in msgs[-12:]:
            role = m.get("role", "")
            content = (m.get("content") or "").strip()
            if not content:
                continue
            if role == "user":
                self._append_chat("You\n", "user_badge")
                self._append_chat(content + "\n", "user_msg")
            elif role == "assistant":
                self._append_chat(f"{self.current_agent}\n", "agent_badge")
                self._append_chat(content + "\n", "agent_msg")

        self._append_chat("─── new session ───\n", "sys_dim")

    def _clear_chat(self):
        if not self.current_agent:
            return
        if not messagebox.askyesno(
                "Clear chat",
                f"Clear conversation memory for "
                f"'{self.current_agent}'?",
                parent=self.root):
            return
        self.manager.clear_memory(self.current_agent)
        self._load_history_to_chat()
        self.status_var.set("Chat cleared")

    # ------------------------------------------------------------------
    # Run / stop
    # ------------------------------------------------------------------
    def _on_enter(self, e):
        if e.state & 0x1:
            return None
        self._run()
        return "break"

    def _run(self):
        if self._is_running:
            return
        if not self.current_agent:
            messagebox.showwarning(
                "No agent",
                "Open ⚙ settings to pick an agent first.",
                parent=self.root)
            return

        inp = self.input_text.get("1.0", tk.END).strip()
        agent = self.manager.get_agent(self.current_agent)
        if agent.get("type") in ("llm", "agentic") and not inp:
            return

        self._append_chat("You\n", "user_badge")
        self._append_chat((inp or "(no input)") + "\n", "user_msg")

        self.chat_text.config(state=tk.NORMAL)
        self.chat_text.mark_set(self._run_start_mark, tk.END)
        self.chat_text.mark_gravity(self._run_start_mark, tk.LEFT)
        self.chat_text.config(state=tk.DISABLED)

        lt_tag = " ⏳long" if self._long_term_default else ""
        self._append_chat(f"{self.current_agent}{lt_tag}\n", "agent_badge")
        self._append_chat("⏳ working…\n", "tool_dim")

        self.send_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self._is_running = True
        self._task_started = time.time()
        self._task_long_term = self._long_term_default
        self.status_var.set("Running…"
                            + (" (long-term)" if self._task_long_term else ""))

        def cb(out):
            self.output_queue.put(out)

        self.manager.run_agent(self.current_agent, inp, cb,
                               long_term=self._task_long_term)
        self.input_text.delete("1.0", tk.END)

    def _stop(self):
        if not self._is_running:
            return
        self.manager.cancel_current()
        self.status_var.set("Stopping…")
        self.stop_btn.config(state=tk.DISABLED)

    def _reset_run_state(self):
        self._is_running = False
        try:
            self.send_btn.config(state=tk.NORMAL)
            self.stop_btn.config(state=tk.DISABLED)
            self.status_var.set("Ready")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Polling
    # ------------------------------------------------------------------
    def _poll_output(self):
        try:
            while True:
                out = self.output_queue.get_nowait()
                self._render_result(out)
                self._reset_run_state()
        except queue.Empty:
            pass

        wd = (int(self.manager.settings.get("long_term_watchdog_seconds",
                                            3600))
              if self._task_long_term else self._watchdog_seconds)
        if self._is_running and \
                time.time() - self._task_started > wd:
            self.manager.cancel_current()
            self._append_chat("⏰ Watchdog: forced stop.\n", "error")
            self._reset_run_state()

        self.root.after(100, self._poll_output)

    def _render_result(self, out):
        try:
            self.chat_text.config(state=tk.NORMAL)
            try:
                self.chat_text.delete(self._run_start_mark, tk.END)
            except tk.TclError:
                pass
            self.chat_text.config(state=tk.DISABLED)
        except Exception:
            pass

        self._append_chat(f"{self.current_agent}\n", "agent_badge")
        body = (out or "").rstrip()
        if not body:
            body = "(no response)"
        self._append_chat(body + "\n", "agent_msg")

    def _on_agent_event(self, kind, payload):
        self.ui_events.put((kind, payload))

    def _poll_ui(self):
        try:
            while True:
                kind, payload = self.ui_events.get_nowait()
                if kind == "phase":
                    self.status_var.set(str(payload)[:50])
                elif kind == "step":
                    i, total, desc, state = payload
                    mark = {"running": "▶", "ok": "✓",
                            "fail": "✕"}.get(state, "•")
                    label = (f"[{i}/{total}] {mark} {desc}"
                             if i else f"{mark} {desc}")
                    self.status_var.set(label[:60])
        except queue.Empty:
            pass
        self.root.after(120, self._poll_ui)

    # ------------------------------------------------------------------
    # Live monitor
    # ------------------------------------------------------------------
    def _toggle_monitor(self):
        if self._monitor_visible:
            self.monitor_frame.pack_forget()
            self._monitor_visible = False
        else:
            self.monitor_frame.pack(fill=tk.X, padx=8, pady=(0, 4),
                                    before=self.composer)
            self._monitor_visible = True
            self._refresh_monitor()

    def _schedule_refresh_monitor(self):
        if self._monitor_pending:
            return
        self._monitor_pending = True
        try:
            self.root.after(0, self._refresh_monitor)
        except Exception:
            self._monitor_pending = False

    def _refresh_monitor(self):
        self._monitor_pending = False
        try:
            for iid in self.task_tree.get_children():
                self.task_tree.delete(iid)
            tasks = self.monitor.get_tasks()
            running = 0
            for t in tasks[-15:]:
                status = t["status"]
                if status == "running":
                    running += 1
                dur = t.get("duration")
                dur_s = f"{dur:.1f}s" if dur else "…"
                tag = "running" if status == "running" else "done"
                mark = "▶" if status == "running" else "✓"
                self.task_tree.insert("", tk.END, iid=t["id"],
                                      values=(mark, t["agent"], dur_s),
                                      tags=(tag,))
            self.mon_count.config(
                text=f"{running} running · {len(tasks)} total")
        except Exception:
            pass

    def _on_task_select(self, *_):
        sel = self.task_tree.selection()
        if not sel:
            return
        t = self.monitor.get(sel[0])
        if not t:
            return
        dur = (f"{t.get('duration', 0):.1f}s"
               if t.get("duration") else "running")
        self.mon_log.config(state=tk.NORMAL)
        self.mon_log.delete("1.0", tk.END)
        self.mon_log.insert(
            "1.0",
            f"{t['agent']} · {t['status']} · {dur}\n"
            f"In: {t['input'][:120]}\n"
            f"Out: {(t.get('output') or '(none)')[:240]}")
        self.mon_log.config(state=tk.DISABLED)

    # ------------------------------------------------------------------
    # Settings dialog
    # ------------------------------------------------------------------
    def _open_settings(self):
        win = tk.Toplevel(self.root)
        win.title("TMEX Buddy Settings")
        # 740px is taller than the usable area on a 900px-tall display; clamp
        # so the footer buttons stay reachable instead of clipping offscreen.
        try:
            _sh = win.winfo_screenheight()
            _h = min(740, max(460, int(_sh * 0.86)))
            _w = min(480, max(340, int(win.winfo_screenwidth() * 0.9)))
        except Exception:
            _w, _h = 480, 740
        win.geometry(f"{_w}x{_h}")
        win.minsize(340, 420)
        win.configure(bg=THEME["bg"])
        wire_modal_close(win)
        present_modal(win, self.root)

        head = ttk.Frame(win)
        head.pack(fill=tk.X, padx=12, pady=(12, 4))
        ttk.Label(head, text="Settings", style="Header.TLabel"
                  ).pack(anchor=tk.W)
        ttk.Label(head,
                  text="Saved to the same settings file used by app.py.",
                  style="Sub.TLabel").pack(anchor=tk.W)

        # ---- Scrollable body ----
        body_canvas = tk.Canvas(win, bg=THEME["bg"], highlightthickness=0)
        body_sb = tk.Scrollbar(win, orient=tk.VERTICAL,
                               command=body_canvas.yview,
                               bg=THEME["panel_alt"],
                               troughcolor=THEME["bg"],
                               relief="flat", width=10)
        body_canvas.configure(yscrollcommand=body_sb.set)
        body_sb.pack(side=tk.RIGHT, fill=tk.Y)
        body_canvas.pack(fill=tk.BOTH, expand=True, padx=12, pady=4)

        body = ttk.Frame(body_canvas, style="Card.TFrame")
        body_win = body_canvas.create_window((0, 0), window=body,
                                             anchor="nw", tags="inner")
        body.bind("<Configure>",
                  lambda e: body_canvas.configure(
                      scrollregion=body_canvas.bbox("all")))
        body_canvas.bind("<Configure>",
                         lambda e: body_canvas.itemconfigure(
                             "inner", width=e.width))

        # ---- Agent selector ----
        ttk.Label(body, text="Agent", style="CardDim.TLabel"
                  ).pack(anchor=tk.W, padx=12, pady=(10, 2))
        agent_var = tk.StringVar(value=self.current_agent or "")
        agent_cb = ttk.Combobox(body, textvariable=agent_var,
                                values=self.manager.get_agent_names(),
                                state="readonly", font=UI_FONT)
        agent_cb.pack(fill=tk.X, padx=12, pady=(0, 6))

        # ---- API keys ----
        ttk.Label(body, text="API keys (leave blank to keep existing)",
                  style="CardDim.TLabel"
                  ).pack(anchor=tk.W, padx=12, pady=(10, 2))

        key_vars = {}
        status_labels = {}

        for provider, meta in PROVIDER_META.items():
            row = ttk.Frame(body, style="Card.TFrame")
            row.pack(fill=tk.X, padx=12, pady=2)

            ttk.Label(row, text=meta["label"], style="CardDim.TLabel",
                      width=11).pack(side=tk.LEFT)

            existing = self.manager.settings.get("keys", {}).get(provider, "")
            kv = tk.StringVar(value=existing)
            entry = ttk.Entry(row, textvariable=kv, show="•", font=UI_FONT)
            entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

            def make_toggle(e):
                return lambda: e.configure(
                    show="" if e.cget("show") else "•")
            ttk.Button(row, text="👁", width=2, style="Ghost.TButton",
                       command=make_toggle(entry)
                       ).pack(side=tk.LEFT, padx=(0, 2))

            status_lbl = tk.Label(
                row, text="✓" if existing else "⚠", width=2,
                bg=THEME["panel"],
                fg=THEME["success"] if existing else THEME["text_dim"],
                font=UI_FONT_SMALL)
            status_lbl.pack(side=tk.LEFT)
            status_labels[provider] = status_lbl

            def make_delete(p, var, lbl):
                def do():
                    self.manager.settings.setdefault("keys", {}).pop(p, None)
                    self.manager.save_settings()
                    var.set("")
                    lbl.config(text="⚠", fg=THEME["text_dim"])
                return do
            ttk.Button(row, text="✕", width=2, style="Ghost.TButton",
                       command=make_delete(provider, kv, status_lbl)
                       ).pack(side=tk.LEFT)

            key_vars[provider] = (kv, status_lbl)

        # ---- Numeric settings ----
        ttk.Label(body, text="Execution limits", style="CardDim.TLabel"
                  ).pack(anchor=tk.W, padx=12, pady=(12, 2))

        numeric_vars = {}

        def add_numeric(label, key, lo, hi, default):
            row = ttk.Frame(body, style="Card.TFrame")
            row.pack(fill=tk.X, padx=12, pady=2)
            ttk.Label(row, text=label, style="CardDim.TLabel",
                      width=28).pack(side=tk.LEFT)
            try:
                cur = int(self.manager.settings.get(key, default))
            except Exception:
                cur = default
            v = tk.IntVar(value=cur)
            ttk.Spinbox(row, from_=lo, to=hi, textvariable=v,
                        width=8).pack(side=tk.LEFT, padx=(6, 0))
            numeric_vars[key] = v

        add_numeric("Max agentic rounds", "max_rounds", 5, 500, 40)
        add_numeric("Long-term max rounds", "long_term_max_rounds",
                    20, 2000, 200)
        add_numeric("Long-term watchdog (s)", "long_term_watchdog_seconds",
                    60, 86400, 3600)
        add_numeric("Default watchdog (s)", "watchdog_seconds",
                    30, 86400, 600)
        add_numeric("Max retries per step", "max_retries", 0, 10, 2)

        # ---- Behavior toggles ----
        ttk.Label(body, text="Behavior", style="CardDim.TLabel"
                  ).pack(anchor=tk.W, padx=12, pady=(12, 2))

        strict_var = tk.BooleanVar(
            value=self.manager.settings.get("strict_mode", True))
        dry_var = tk.BooleanVar(
            value=self.manager.settings.get("dry_run", False))
        sup_var = tk.BooleanVar(
            value=self.manager.settings.get("supervisor_enabled", True))
        auto_conf_var = tk.BooleanVar(
            value=self.manager.settings.get("auto_confirm", False))
        mem_var = tk.BooleanVar(
            value=self.manager.settings.get("memory_enabled", True))
        long_term_var = tk.BooleanVar(
            value=self._long_term_default)

        for txt, var in [
            ("Strict mode (no Skip on failure)", strict_var),
            ("Dry-run (plan only, no execution)", dry_var),
            ("Supervisor (verify before complete)", sup_var),
            ("Auto-confirm tools (not recommended)", auto_conf_var),
            ("Enable conversation memory", mem_var),
            ("Long-term mode by default", long_term_var),
        ]:
            ttk.Checkbutton(body, text=txt, variable=var).pack(
                anchor=tk.W, padx=18, pady=2)

        ttk.Label(body, text="", style="CardDim.TLabel").pack(pady=6)

        # ---- Footer ----
        foot = ttk.Frame(win)
        foot.pack(fill=tk.X, padx=12, pady=10)

        def save():
            a = agent_var.get()
            if a:
                self.current_agent = a
                self.manager.settings["buddy_last_agent"] = a
                self._refresh_agent_combo()

            for p, (kv, _lbl) in key_vars.items():
                val = kv.get().strip()
                if val:
                    self.manager.settings.setdefault("keys", {})[p] = val

            # Numeric settings
            for key, var in numeric_vars.items():
                try:
                    self.manager.settings[key] = max(0, int(var.get()))
                except Exception:
                    pass

            self.manager.settings["strict_mode"] = strict_var.get()
            self.manager.settings["dry_run"] = dry_var.get()
            self.manager.settings["supervisor_enabled"] = sup_var.get()
            self.manager.settings["auto_confirm"] = auto_conf_var.get()
            self.manager.settings["memory_enabled"] = mem_var.get()
            self.manager.settings["buddy_long_term_default"] = \
                long_term_var.get()
            self._long_term_default = long_term_var.get()

            self.manager.save_settings()
            self.confirm.auto_yes = bool(auto_conf_var.get())

            self._update_vision_badge()
            self._load_history_to_chat()
            self.status_var.set("Settings saved")
            win.destroy()

        ttk.Button(foot, text="Save", style="Accent.TButton",
                   command=save).pack(side=tk.RIGHT)
        ttk.Button(foot, text="Cancel",
                   command=win.destroy).pack(side=tk.RIGHT, padx=6)

        def reload_agents():
            agent_cb.configure(values=self.manager.get_agent_names())
        ttk.Button(foot, text="↻ Agents",
                   command=reload_agents).pack(side=tk.LEFT)

    # ------------------------------------------------------------------
    # Close
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------
    def _refresh_sessions(self):
        try:
            sessions = self.manager.session_list()
            self._session_ids = [x.id for x in sessions]
            self.session_combo.configure(
                values=[x.display() for x in sessions])
            cur = self.manager.current_session()
            if cur:
                self.session_var.set(cur.display())
            elif sessions:
                self.session_var.set(sessions[0].display())
        except Exception:
            pass

    def _selected_session_id(self):
        try:
            i = self.session_combo.current()
            if 0 <= i < len(getattr(self, "_session_ids", [])):
                return self._session_ids[i]
        except Exception:
            pass
        cur = self.manager.current_session()
        return cur.id if cur else ""

    def _on_session_selected(self, _evt=None):
        sid = self._selected_session_id()
        if sid:
            self.manager.switch_session(sid)
            self._refresh_sessions()
            self._reload_chat_from_session()

    def _new_session(self):
        from tkinter import simpledialog
        t = simpledialog.askstring("New session",
                                   "Session name (blank = auto):",
                                   parent=self.root)
        if t is None:
            return
        self.manager.new_session(title=(t or "").strip())
        self._refresh_sessions()
        self._reload_chat_from_session()

    def _rename_session(self):
        from tkinter import simpledialog
        sid = self._selected_session_id()
        ses = self.manager.sessions.get(sid)
        if not ses:
            return
        t = simpledialog.askstring("Rename session", "New name:",
                                   initialvalue=ses.title, parent=self.root)
        if t is None:
            return
        self.manager.rename_session(sid, t)
        self._refresh_sessions()

    def _delete_session(self):
        sid = self._selected_session_id()
        ses = self.manager.sessions.get(sid)
        if not ses:
            return
        if not messagebox.askyesno(
                "Delete session",
                f'Delete "{ses.title}" and its {len(ses.messages)} messages?',
                parent=self.root):
            return
        self.manager.delete_session(sid)
        self._refresh_sessions()
        self._reload_chat_from_session()

    def _reload_chat_from_session(self):
        """Redraw the bubble transcript for the active session (no prompts)."""
        try:
            self.chat_text.config(state=tk.NORMAL)
            self.chat_text.delete("1.0", tk.END)
            self.chat_text.config(state=tk.DISABLED)
        except Exception:
            return
        ses = self.manager.current_session()
        if not ses:
            return
        if not ses.messages:
            try:
                self._append_chat("(new session — say something)\n",
                                  "tool_dim")
            except Exception:
                pass
            return
        for m in ses.messages:
            role = m.get("role")
            text = (m.get("content") or "").rstrip()
            try:
                if role == "user":
                    self._append_chat("You\n", "user_badge")
                    self._append_chat(text + "\n", "user_msg")
                else:
                    self._append_chat(
                        f"{m.get('agent') or self.current_agent or 'Agent'}\n",
                        "agent_badge")
                    self._append_chat(text + "\n", "agent_msg")
            except Exception:
                break

    def _on_close(self):
        try:
            self.manager.cancel_current()
        except Exception:
            pass
        try:
            self.mcp_mgr.close()
        except Exception:
            pass
        try:
            BrowserSession.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    root = tk.Tk()
    try:
        BuddyApp(root)
    except Exception as e:
        import traceback
        traceback.print_exc()
        try:
            messagebox.showerror("TMEX Buddy startup failed", str(e))
        except Exception:
            pass
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())