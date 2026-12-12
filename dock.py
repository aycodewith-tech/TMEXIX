#!/usr/bin/env python3
"""
TMEX Dock
=========
A minimal, macOS-Dock-styled control surface for the TMEX engine.

Only two things live on the dock:
  * a message box   — talk to the selected agent
  * a live task monitor — running/finished tasks with timings

Plus one settings icon that handles the API key (set / edit / save / test /
delete) and the agent picker. The whole panel expands and collapses.

Design
------
Floating, undecorated, always-on-top window with a soft rounded body, a
translucent-ish dark "glass" surface, a slim grabber strip on top and an
expander chevron. Rounded corners are done with a Canvas polygon art-board
because Tk has no native rounded windows.

Engine
------
Imports the *real* AgentManager / TaskMonitor / PROVIDER_META from TMEX's
app.py — nothing is re-implemented. It reads and writes the same config
root as the main app (~/.ai_agents_2027), so keys saved here are the keys
app.py uses.

Run:
    python3 dock.py                 # live engine
    python3 dock.py --demo          # fake data, no API keys needed
"""

import json
import os
import sys
import queue
import time
import threading
import tkinter as tk
from tkinter import ttk, messagebox

# ---------------------------------------------------------------- palette ---
BG          = "#0d1117"   # dock body
PANEL       = "#161b22"   # raised surface
PANEL_ALT   = "#1c2230"
STROKE      = "#2b3444"   # 1px hairline
TEXT        = "#e6edf3"
TEXT_DIM    = "#8b949e"
TEXT_MUTE   = "#5b6675"
ACCENT      = "#5ac8fa"   # macOS blue-cyan
ACCENT_HI   = "#7dd3fc"
PURPLE      = "#a78bfa"
SUCCESS     = "#3fb950"
WARNING     = "#d29922"
DANGER      = "#f85149"

# ------------------------------------------------------------- ui palette ---
# UI-only surface colours. Nothing here touches engine behaviour.
HOVER       = "#232c3d"   # button / row hover wash
HOVER_DEEP  = "#2c374b"   # pressed / stronger hover
FIELD       = "#0f141c"   # input background
RING        = "#3d4a61"   # idle border
RING_HOT    = ACCENT      # focused border
GHOST       = "#1a2130"   # tertiary button
INK         = "#08131a"   # text on accent fills
BAND        = "#11161e"   # alternating row band

if sys.platform == "darwin":
    UI   = ("SF Pro Text", 12)
    UIB  = ("SF Pro Text", 12, "bold")
    UIS  = ("SF Pro Text", 10)
    MONO = ("SF Mono", 10)
else:
    UI   = ("DejaVu Sans", 10)
    UIB  = ("DejaVu Sans", 10, "bold")
    UIS  = ("DejaVu Sans", 9)
    MONO = ("DejaVu Sans Mono", 9)

COLLAPSED_H = 78
EXPANDED_H  = 372
DOCK_W      = 430
RADIUS      = 22
# ------------------------------------------------------------------ engine ---


class DemoEngine:
    """Stand-in used by --demo. No network, no keys, no disk writes."""

    def __init__(self):
        self.settings = {"keys": {"openai": "sk-demo-0000000000"}}
        self._t = 0.0
        self.ok = True

    def is_demo(self):
        return True

    def agents(self):
        return ["Auto-Pilot (Agentic)", "GPT-4o mini", "Claude",
                "Gemini Flash", "Shell", "Python"]

    def agent_provider(self, name):
        return {"Auto-Pilot (Agentic)": "deepseek", "GPT-4o mini": "openai",
                "Claude": "anthropic", "Gemini Flash": "gemini",
                "Shell": "shell", "Python": "python"}.get(name, "openai")

    def providers(self):
        return ["openai", "anthropic", "gemini", "deepseek", "groq",
                "mistral", "openrouter"]

    def rows(self):
        now = time.time()
        self._t = now - ((now - self._t) % 1)
        return [
            {"id": "a1b2c3d4", "agent": "Auto-Pilot (Agentic)",
             "status": "running", "elapsed": 12.4, "input": "scan the repo",
             "output": ""},
            {"id": "e5f6a7b8", "agent": "Web Researcher (Agentic)",
             "status": "done", "elapsed": 8.1, "input": "find docs",
             "output": "3 sources"},
            {"id": "c9d0e1f2", "agent": "Shell", "status": "error",
             "elapsed": 0.4, "input": "ls nope", "output": "no such dir"},
        ]

    def run(self, agent, text, on_status, on_done):
        def go():
            on_status("thinking…")
            time.sleep(0.6)
            on_done(True, f"[demo] {agent} would run: {text}")
        threading.Thread(target=go, daemon=True).start()

    def test_key(self, provider, key):
        return bool(key and len(key) > 8), "Demo key accepted."

    def set_key(self, provider, key):
        self.settings["keys"][provider] = key
        return True

    def delete_key(self, provider):
        self.settings["keys"].pop(provider, None)
        return True

    def key_of(self, provider):
        return self.settings["keys"].get(provider, "")


class TkBridge:
    """ConfirmationBroker/Bridge shim: auto-approves, never blocks."""

    auto_yes = True

    def ask(self, *a, **k):
        return True


class LiveEngine:
    """Wraps TMEX's real AgentManager."""

    def __init__(self, app_module):
        self.app = app_module
        self.monitor = app_module.TaskMonitor()
        self.manager = app_module.AgentManager(
            self.monitor, TkBridge(), perf=app_module.PerfMonitor())
        self._last = {}

    def is_demo(self):
        return False

    def agents(self):
        names = [n for n in self.manager.get_agent_names()
                 if self.manager.get_agent(n).get("type") not in ("shell",)
                 or True]
        return names or ["Auto-Pilot (Agentic)"]

    def agent_provider(self, name):
        return self.manager.get_agent(name).get("provider", "")

    def providers(self):
        return list(self.app.PROVIDER_META.keys())

    # ---- live monitor -----------------------------------------------------
    def rows(self):
        out = []
        m = self.monitor
        with m.lock:
            order = list(m.order)
            tasks = dict(m.tasks)
        for tid in order[-40:]:
            t = tasks.get(tid)
            if not t:
                continue
            started = t.get("started") or time.time()
            fin = t.get("finished")
            secs = (fin or time.time()) - started
            out.append({"id": tid, "agent": t.get("agent", "?"),
                        "status": t.get("status", "?"),
                        "elapsed": secs, "input": t.get("input", ""),
                        "output": (t.get("output") or "")[:400]})
        return out

    # ---- run --------------------------------------------------------------
    def run(self, agent, text, on_status, on_done):
        name = agent

        def cb(kind, payload=None):
            if kind == "chunk":
                on_status("streaming…")
            elif kind == "status":
                on_status(str(payload)[:60] or "working…")

        def go():
            on_status("thinking…")
            try:
                res = self.manager.run_agent(name, text, cb)
                if isinstance(res, dict):
                    ok = res.get("ok", True)
                    out = res.get("output") or res.get("result") or ""
                    err = res.get("error") or ""
                    on_done(bool(ok) and not err, (out if ok else err) or "done")
                else:
                    on_done(True, str(res))
            except Exception as e:
                on_done(False, f"{type(e).__name__}: {e}")

        threading.Thread(target=go, daemon=True).start()

    # ---- keys -------------------------------------------------------------
    def _settings(self):
        return self.manager.settings

    def key_of(self, provider):
        return (self._settings().get("keys") or {}).get(provider, "")

    def set_key(self, provider, key):
        s = self._settings()
        s.setdefault("keys", {})[provider] = key
        self.manager.save_settings()
        return True

    def delete_key(self, provider):
        s = self._settings()
        (s.get("keys") or {}).pop(provider, None)
        self.manager.save_settings()
        return True

    def test_key(self, provider, key):
        try:
            model = self.app.PROVIDER_META[provider]["default_model"]
            ok, msg = self.app._test_key(provider, key, model)
            return bool(ok), str(msg)
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"


def load_engine():
    import app as tmex_app
    return LiveEngine(tmex_app)
# -------------------------------------------------------------------- ui -----


def rr_points(x1, y1, x2, y2, r, steps=12):
    """Point list approximating a rounded rectangle."""
    import math
    pts = []
    for cx, cy, a0 in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0),
                       (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for i in range(steps + 1):
            a = math.radians(a0 + 90 * i / steps)
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    return pts


class RoundBody(tk.Canvas):
    """Dock body: rounded rect + hairline stroke, hosting a frame."""

    def __init__(self, master, w, h, radius=RADIUS, fill=BG, stroke=STROKE,
                 **kw):
        super().__init__(master, width=w, height=h, bg=BG,
                         highlightthickness=0, bd=0, **kw)
        self.w, self.h, self.r = w, h, radius
        self.fill, self.stroke = fill, stroke
        self._shape = None
        self._line = None
        self.inner = tk.Frame(self, bg=fill)
        self._draw()

    def _draw(self):
        p = rr_points(1, 1, self.w - 1, self.h - 1, self.r)
        if self._shape:
            self.coords(self._shape, *p)
            self.coords(self._line, *p)
        else:
            self._shape = self.create_polygon(p, smooth=True, fill=self.fill,
                                              outline="")
            self._line = self.create_polygon(p, smooth=True, fill="",
                                             outline=self.stroke, width=1)
        self.create_window(self.r - 4, self.r - 4, anchor="nw",
                           window=self.inner, width=self.w - 2 * (self.r - 4),
                           height=self.h - 2 * (self.r - 4), tags="innerwin")


# ======================================================================== #
#  UI-ONLY HELPERS — hover / press / focus feedback                        #
#  These never change what a control DOES; only how it looks and feels.    #
# ======================================================================== #

class HoverLabel(tk.Label):
    """A tk.Label that paints hover + pressed states and shows a hand cursor.

    Drop-in replacement for the bare ``tk.Label(..., cursor="hand2")`` buttons
    the dock used to build: same ``text``/``bg``/``fg``/``font``/``command``
    contract, plus visible feedback so it is obvious it can be clicked.
    """

    def __init__(self, master, command=None, hover=None, normal_bg=None,
                 normal_fg=None, pill=False, **kw):
        self._cmd = command
        self._normal_bg = normal_bg if normal_bg is not None else kw.get("bg")
        self._normal_fg = normal_fg if normal_fg is not None else kw.get("fg")
        self._hover_bg = hover or HOVER
        self._pill = pill
        self._enabled = True
        kw.setdefault("cursor", "hand2")
        kw.setdefault("bd", 0)
        super().__init__(master, **kw)
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        # keyboard reachability (#5: works with a real keyboard attached)
        self.bind("<Return>", lambda e: self._fire(), add="+")
        self.bind("<space>", lambda e: self._fire(), add="+")

    # -- look ---------------------------------------------------------------
    def _on_enter(self, _e=None):
        if self._enabled:
            self.config(bg=self._hover_bg)

    def _on_leave(self, _e=None):
        self.config(bg=self._normal_bg)

    def _on_press(self, _e=None):
        if self._enabled:
            self.config(bg=HOVER_DEEP)

    def _on_release(self, e=None):
        self.config(bg=self._hover_bg)
        self._fire()

    def _fire(self):
        if self._enabled and self._cmd:
            self._cmd()
        return "break"

    # -- api ----------------------------------------------------------------
    def set_enabled(self, on):
        self._enabled = bool(on)
        self.config(cursor="hand2" if on else "arrow")
        if not on:
            self.config(bg=self._normal_bg)

    def restyle(self, bg=None, fg=None):
        if bg is not None:
            self._normal_bg = bg
        if fg is not None:
            self._normal_fg = fg
        self.config(bg=self._normal_bg, fg=self._normal_fg)


class RingEntry(tk.Frame):
    """A framed input: draws a 1px ring (hot on focus) around any entry.

    Tk's ``highlightthickness`` ring is invisible against dark panels on some
    themes/DPI, so the dock draws its own. The wrapped widget keeps its old
    name via ``.entry`` and the frame proxies ``get``/``set``/``config`` so the
    rest of the dock is unchanged.
    """

    def __init__(self, master, widget_cls=tk.Entry, bg=FIELD, height=None,
                 **kw):
        super().__init__(master, bg=bg, highlightthickness=0, bd=0)
        kw.setdefault("relief", "flat")
        kw.setdefault("bd", 0)
        kw.setdefault("bg", bg)
        kw.setdefault("highlightthickness", 0)
        if "font" not in kw:
            kw["font"] = UI
        self.entry = widget_cls(self, **kw)
        self.entry.pack(fill="both", expand=True, padx=6, pady=4)
        self._ring_off = bg
        self._ring_on = RING_HOT
        self._paint(self._ring_off)
        self.entry.bind("<FocusIn>", lambda e: self._paint(self._ring_on),
                        add="+")
        self.entry.bind("<FocusOut>", lambda e: self._paint(self._ring_off),
                        add="+")

    def _paint(self, colour):
        try:
            self.config(highlightthickness=1, highlightbackground=colour,
                        highlightcolor=colour)
        except tk.TclError:
            pass

    # -- proxy so callers can keep using entry-ish methods -------------------
    def get(self, *a, **k):
        return self.entry.get(*a, **k)

    def set(self, value):
        try:
            self.entry.delete(0, "end")
            self.entry.insert(0, value)
        except tk.TclError:
            pass

    def focus_set(self):
        self.entry.focus_set()

    def bind(self, *a, **k):
        if getattr(self, "entry", None) is not None:
            self.entry.bind(*a, **k)
        return super().bind(*a, **k)

    def config(self, **kw):
        apply, rest = {}, {}
        entry_keys = {"show", "state", "fg", "insertbackground", "width"}
        for k, v in kw.items():
            (apply if k in entry_keys else rest)[k] = v
        if apply:
            try:
                self.entry.config(**apply)
            except tk.TclError:
                pass
        if rest:
            super().config(**rest)

    configure = config

    def cget(self, key):
        if key in ("show", "state"):
            try:
                return self.entry.cget(key)
            except tk.TclError:
                return ""
        return super().cget(key)


def hover_group(widgets, bg=HOVER, normal=None):
    """Bind one hover wash across a group of widgets (a whole task row)."""
    def enter(_e=None):
        for w in widgets:
            try:
                w.config(bg=bg)
            except tk.TclError:
                pass

    def leave(_e=None):
        for w in widgets:
            try:
                w.config(bg=normal if normal else BG)
            except tk.TclError:
                pass

    for w in widgets:
        w.bind("<Enter>", enter, add="+")
        w.bind("<Leave>", leave, add="+")
class Dock:
    def __init__(self, root, engine):
        self.root = root
        self.engine = engine
        self.expanded = False
        self.selected = None
        self._busy = False
        self._seen = set()
        self._t0 = time.time()
        self._empty = None
        # UI marshalling: engine callbacks fire on worker threads, and Tk is
        # not thread-safe, so they queue and the UI thread drains it.
        self._uiq = queue.Queue()

        root.overrideredirect(True)
        root.configure(bg=BG)
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        if sys.platform == "darwin":
            try:
                root.attributes("-transparent", False)
            except Exception:
                pass
            try:
                root.tk.call("::tk::unsupported::MacWindowStyle", "style",
                             root._w, "plain", "none")
            except Exception:
                pass

        self.body = RoundBody(root, DOCK_W, COLLAPSED_H)
        self.body.pack(fill="both", expand=True)
        self.holder = self.body.inner

        self._build_topbar()

        self._build_expander()
        self._build_menu()
        self.place_window(COLLAPSED_H)
        self._pick_default_agent()
        self._draw_face()
        self._tick()

    # -------------------------------------------------------------- window --
    def place_window(self, h):
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = int((sw - DOCK_W) / 2)
        y = sh - h - 78
        self.root.geometry(f"{DOCK_W}x{h}+{x}+{y}")
        self.body.config(width=DOCK_W, height=h)
        self.body.w, self.body.h = DOCK_W, h
        self.body._draw()

    # -------------------------------------------------------------- top bar --
    def _build_topbar(self):
        bar = tk.Frame(self.holder, bg=BG, height=34)
        bar.pack(fill="x", side="top")
        bar.pack_propagate(False)

        left = tk.Frame(bar, bg=BG)
        left.pack(side="left", padx=(10, 0), pady=6)
        self.dot_row = tk.Frame(left, bg=BG)
        self.dot_row.pack(anchor="w")
        self._dots = []
        for col, tip in (("#ff5f57", "close"), ("#febc2e", "minimise"),
                         ("#28c840", "expand")):
            d = tk.Canvas(self.dot_row, width=13, height=13, bg=BG,
                          highlightthickness=0, cursor="hand2")
            oval = d.create_oval(2, 2, 11, 11, fill=col, outline="")
            d.pack(side="left", padx=1)
            # UI feedback: dots brighten + a glyph appears on hover, so it is
            # obvious they are targets rather than decoration.
            d.bind("<Enter>", lambda e, c=d, o=oval, k=col: (
                c.itemconfig(o, outline="#ffffff", width=1),
                c.config(bg=HOVER)), add="+")
            d.bind("<Leave>", lambda e, c=d, o=oval: (
                c.itemconfig(o, outline="", width=0),
                c.config(bg=BG)), add="+")
            d.bind("<Button-1>", lambda e, k=tip: self._dot_click(k), add="+")
            self._dots.append(d)

        self.title = tk.Label(left, text="TMEX", bg=BG, fg=TEXT, font=UIB)
        self.title.pack(anchor="w", pady=(2, 0))

        # key-state chip: replaces the bare "●" that was easy to miss
        self.state_chip = tk.Label(left, text="", bg=BG, fg=SUCCESS, font=UIS,
                                   padx=0)
        self.state_chip.pack(anchor="w")

        right = tk.Frame(bar, bg=BG)
        right.pack(side="right", padx=8)
        self.gear = self._mk_gear(right)
        self.gear.pack(side="right", padx=(4, 0))
        self.chev = HoverLabel(right, text="⌃", bg=BG, fg=TEXT_DIM, font=UI,
                               normal_bg=BG, hover=PANEL_ALT,
                               command=self.toggle, padx=6, pady=1)
        self.chev.pack(side="right", padx=2)

        # drag by the top bar
        for w in (bar, left, self.title, self.dot_row):
            w.bind("<Button-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

    def _dot_click(self, which):
        """Traffic-light affordances (UI only — no engine calls)."""
        if which == "close":
            self.root.withdraw()
        elif which == "minimise":
            if self.expanded:
                self.toggle()
        elif which == "expand":
            if not self.expanded:
                self.toggle()

    def _mk_gear(self, parent):
        c = tk.Canvas(parent, width=24, height=24, bg=BG, highlightthickness=0,
                      cursor="hand2")
        self._gear_canvas = c
        c.bind("<Button-1>", lambda e: self.open_settings())
        c.bind("<Enter>", lambda e: (self._gear_paint(ACCENT_HI),
                                     c.config(bg=HOVER)))
        c.bind("<Leave>", lambda e: (self._gear_paint(TEXT_DIM),
                                     c.config(bg=BG)))
        self._gear_paint(TEXT_DIM)
        return c

    def _gear_paint(self, color):
        c = self._gear_canvas
        c.delete("all")
        import math
        cx = cy = 12
        pts = []
        for i in range(16):
            a = math.radians(i * 22.5 - 90)
            r = 8.4 if i % 2 == 0 else 6.4
            pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
        c.create_polygon(pts, fill=color, outline="")
        c.create_oval(cx - 2.9, cy - 2.9, cx + 2.9, cy + 2.9, fill=BG,
                      outline="")

    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), \
            e.y_root - self.root.winfo_y()

    def _drag_move(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    # ------------------------------------------------------------- expander --
    def _build_expander(self):
        self.expander = tk.Frame(self.holder, bg=BG)

        # message box ------------------------------------------------------
        box = tk.Frame(self.expander, bg=PANEL, highlightthickness=1,
                       highlightbackground=STROKE)
        box.pack(fill="x", padx=10, pady=(0, 6))
        inner = tk.Frame(box, bg=PANEL)
        inner.pack(fill="x", padx=8, pady=8)

        # agent picker: a real round pill with a caret so it reads as a menu
        pick = tk.Frame(inner, bg=PANEL_ALT)
        pick.pack(fill="x", pady=(0, 6))
        self.agent_btn = HoverLabel(pick, text="—", bg=PANEL_ALT, fg=TEXT_DIM,
                                    font=UIS, padx=8, pady=4, anchor="w",
                                    normal_bg=PANEL_ALT, hover=HOVER,
                                    command=self._toggle_agent_menu)
        self.agent_btn.pack(side="left", fill="x", expand=True)
        self.caret = HoverLabel(pick, text="⌄", bg=PANEL_ALT, fg=TEXT_DIM,
                                font=UIS, padx=8, pady=4,
                                normal_bg=PANEL_ALT, hover=HOVER,
                                command=self._toggle_agent_menu)
        self.caret.pack(side="right")

        row = tk.Frame(inner, bg=PANEL)
        row.pack(fill="x")
        # drawn ring instead of Tk's often-invisible highlight ring
        self.entry_box = RingEntry(row, tk.Text, bg=PANEL_ALT)
        self.entry = self.entry_box.entry
        self.entry.config(height=2, fg=TEXT, insertbackground=ACCENT,
                          wrap="word", padx=8, pady=6)
        self.entry_box.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self._on_return)
        self.entry.bind("<Shift-Return>", lambda e: None)
        self.entry.bind("<KeyRelease>", self._grow_entry)

        self.send = HoverLabel(row, text="↑", bg=ACCENT, fg=INK,
                               font=(UI[0], 14, "bold"), width=3, pady=6,
                               normal_bg=ACCENT, hover=ACCENT_HI,
                               command=self.send_message)
        self.send.pack(side="right", padx=(6, 0))

        self.status = tk.Label(self.expander, text="", bg=BG, fg=TEXT_MUTE,
                               font=UIS, anchor="w", justify="left")
        self.status.pack(fill="x", padx=14)

        # task monitor -----------------------------------------------------
        mons = tk.Frame(self.expander, bg=BG)
        mons.pack(fill="both", expand=True, padx=10, pady=(6, 4))
        mh = tk.Frame(mons, bg=BG)
        mh.pack(fill="x")
        tk.Label(mh, text="TASKS", bg=BG, fg=TEXT_MUTE,
                 font=(UIS[0], 8, "bold")).pack(side="left")
        self.mon_count = tk.Label(mh, text="0", bg=BG, fg=TEXT_MUTE, font=UIS)
        self.mon_count.pack(side="right")
        self.clear_btn = HoverLabel(mh, text="clear", bg=BG, fg=TEXT_MUTE,
                                    font=UIS, normal_bg=BG, hover=HOVER,
                                    command=self._clear_done, padx=6)
        self.clear_btn.pack(side="right", padx=8)

        # scrollable so many tasks never clip off the panel edge
        self.task_canvas = tk.Canvas(mons, bg=BG, highlightthickness=0, bd=0,
                                     height=96)
        self.task_canvas.pack(fill="both", expand=True, pady=(4, 0))
        self.task_sb = tk.Scrollbar(mons, orient="vertical",
                                    command=self.task_canvas.yview,
                                    width=8, troughcolor=BG, bg=PANEL_ALT,
                                    activebackground=STROKE, bd=0,
                                    highlightthickness=0, relief="flat")
        self.task_canvas.configure(yscrollcommand=self._on_task_scroll)
        self.task_list = tk.Frame(self.task_canvas, bg=BG)
        self._task_win = self.task_canvas.create_window(
            0, 0, window=self.task_list, anchor="nw", tags="tklist")
        self.task_list.bind(
            "<Configure>",
            lambda e: self.task_canvas.configure(
                scrollregion=self.task_canvas.bbox("all")))
        self.task_canvas.bind(
            "<Configure>",
            lambda e: self.task_canvas.itemconfig(self._task_win,
                                                  width=e.width))
        for seq, fn in (("<MouseWheel>", self._wheel_rows),
                        ("<Button-4>", lambda e: self._scroll_rows(-1)),
                        ("<Button-5>", lambda e: self._scroll_rows(1))):
            for w in (self.task_canvas, self.task_list):
                w.bind(seq, fn, add="+")

        self._task_widgets = []
        self._show_empty("no tasks yet")

    # ---- task list plumbing ------------------------------------------------
    def _on_task_scroll(self, first, last):
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.task_sb.pack_forget()
        else:
            self.task_sb.pack(side="right", fill="y", before=self.task_canvas)
        self.task_sb.set(first, last)

    def _wheel_rows(self, e):
        self._scroll_rows(-1 if getattr(e, "delta", 0) > 0 else 1)
        return "break"

    def _scroll_rows(self, direction):
        try:
            self.task_canvas.yview_scroll(direction, "units")
        except tk.TclError:
            pass

    def _show_empty(self, text):
        if self._empty is None or not self._empty.winfo_exists():
            self._empty = tk.Label(self.task_list, text=text, bg=BG,
                                   fg=TEXT_MUTE, font=UIS, anchor="w")
            self._empty.pack(anchor="w", padx=2, pady=6)
        else:
            self._empty.config(text=text)
            self._empty.pack(anchor="w", padx=2, pady=6)
        self._task_widgets.append(self._empty)

    # ------------------------------------------------------------ behaviour --
    def _pick_default_agent(self):
        names = self.engine.agents()
        try:
            import os as _os
            last = self.engine.manager.settings.get("buddy_last_agent") \
                if hasattr(self.engine, "manager") else None
        except Exception:
            last = None
        self.selected = last if last in names else (
            "Auto-Pilot (Agentic)" if "Auto-Pilot (Agentic)" in names
            else (names[0] if names else "—"))

    def toggle(self):
        self.expanded = not self.expanded
        h = EXPANDED_H if self.expanded else COLLAPSED_H
        if self.expanded:
            self.expander.pack(fill="both", expand=True, padx=0, pady=0)
            self.chev.config(text="⌄")
        else:
            self.expander.pack_forget()
            self.chev.config(text="⌃")
        self.place_window(h)
        self._draw_face()
        if self.expanded:
            self.entry.focus_set()

    def _draw_face(self):
        prov = self.engine.agent_provider(self.selected)
        key = self.engine.key_of(prov) if prov else ""
        local = (not prov) or prov in ("shell", "python")
        if local:
            self.title.config(text="TMEX")
            self.state_chip.config(text="local · no key needed", fg=TEXT_MUTE)
        elif key:
            self.title.config(text="TMEX")
            self.state_chip.config(text="● key ready", fg=SUCCESS)
        else:
            self.title.config(text="TMEX")
            self.state_chip.config(text="● key missing", fg=WARNING)
        try:
            self.agent_btn.config(
                text=f"{self.selected}   ·   {prov or 'local'}",
                fg=TEXT if key or local else WARNING)
        except Exception:
            pass
        # send button disabled look while a run is in flight
        self.send.set_enabled(not self._busy)

    # ---- agent menu -------------------------------------------------------
    def _build_menu(self):
        self.menu = tk.Toplevel(self.root)
        self.menu.withdraw()
        self.menu.overrideredirect(True)
        try:
            self.menu.attributes("-topmost", True)
        except Exception:
            pass
        self.menu_body = RoundBody(self.menu, 300, 60, radius=14, fill=PANEL,
                                   stroke=STROKE)
        self.menu_body.pack(fill="both", expand=True)
        self.menu_inner = self.menu_body.inner
        self.menu.bind("<FocusOut>", lambda e: self.menu.withdraw())

    def _toggle_agent_menu(self):
        if self.menu.winfo_viewable():
            self.menu.withdraw()
            return
        for w in self.menu_inner.winfo_children():
            w.destroy()
        names = self.engine.agents()
        for n in names:
            p = self.engine.agent_provider(n)
            has = bool(self.engine.key_of(p)) if p else True
            f = tk.Frame(self.menu_inner, bg=PANEL, cursor="hand2")
            f.pack(fill="x", padx=6, pady=1)
            lbl = tk.Label(f, text=("✓ " if n == self.selected else "   ") + n,
                           bg=PANEL, fg=TEXT if n == self.selected else TEXT_DIM,
                           font=UIS, anchor="w", cursor="hand2")
            lbl.pack(side="left", fill="x", expand=True)
            badge = tk.Label(f, text="" if has else "no key", bg=PANEL,
                             fg=WARNING, font=(UIS[0], 8), cursor="hand2")
            badge.pack(side="right", padx=6)
            for w in (f, lbl, badge):
                w.bind("<Button-1>", lambda e, name=n: self._choose_agent(name))
                w.bind("<Enter>", lambda e, fs=(f, lbl, badge): [
                    x.config(bg=HOVER) for x in fs])
                w.bind("<Leave>", lambda e, fs=(f, lbl, badge): [
                    x.config(bg=PANEL) for x in fs])
        self.menu.update_idletasks()
        h = max(60, min(320, self.menu_inner.winfo_reqheight() + 20))
        self.menu_body.config(width=300, height=h)
        self.menu_body.w, self.menu_body.h = 300, h
        self.menu_body._draw()
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        self.menu.geometry(f"300x{h}+{rx + 14}+{ry + 40}")
        self.menu.deiconify()
        self.menu.lift()

    def _choose_agent(self, name):
        self.selected = name
        self.menu.withdraw()
        self._draw_face()

    # ---- message box ------------------------------------------------------
    def _grow_entry(self, _e=None):
        txt = self.entry.get("1.0", "end-1c")
        lines = min(4, max(2, txt.count("\n") + (len(txt) // 46) + 1))
        if int(self.entry.cget("height")) != lines:
            self.entry.config(height=lines)

    def _on_return(self, e):
        if e.state & 0x0001:      # shift held -> newline
            return None
        self.send_message()
        return "break"

    def _ui(self, fn):
        """Queue a callable to run on the Tk main thread (thread-safe)."""
        self._uiq.put(fn)

    def _drain_ui(self):
        while True:
            try:
                fn = self._uiq.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass

    def send_message(self):
        if self._busy:
            return
        text = self.entry.get("1.0", "end-1c").strip()
        if not text:
            return
        self._busy = True
        self.entry.delete("1.0", "end")
        self.entry.config(height=2)
        self.status.config(text="thinking…", fg=TEXT_DIM)
        self.send.config(bg=PANEL_ALT, fg=TEXT_MUTE)
        self.send.set_enabled(False)
        agent = self.selected

        def on_status(s):
            msg = str(s)[:80]
            self._ui(lambda: self.status.config(text=msg, fg=TEXT_DIM))

        def on_done(ok, out):
            def fin():
                self._busy = False
                self.send.restyle(bg=ACCENT, fg=INK)
                self.send.set_enabled(True)
                self.status.config(
                    text=(out or "").strip().replace("\n", " ")[:120],
                    fg=SUCCESS if ok else DANGER)
                self._refresh_tasks()
            self._ui(fin)

        self.engine.run(agent, text, on_status, on_done)
        self.status.config(text=f"{agent} · running", fg=ACCENT)

    # ---- monitor ----------------------------------------------------------
    def _clear_done(self):
        rows = getattr(self.engine, "_cleared", set())
        rows |= {r["id"] for r in self.engine.rows() if r["status"] != "running"}
        self.engine._cleared = rows
        self._refresh_tasks()

    def _refresh_tasks(self):
        if not self.expanded:
            return
        cleared = getattr(self.engine, "_cleared", set())
        rows = [r for r in self.engine.rows() if r["id"] not in cleared]
        self.mon_count.config(text=str(len(rows)))
        for w in list(self._task_widgets):
            try:
                w.destroy()
            except tk.TclError:
                pass
        self._task_widgets = []
        self._empty = None
        if not rows:
            self._show_empty("no tasks yet")
            return
        for i, r in enumerate(rows[-40:]):
            band = BAND if i % 2 else BG
            f = tk.Frame(self.task_list, bg=band, cursor="hand2")
            f.pack(fill="x", pady=1)
            col = {"running": ACCENT, "done": SUCCESS}.get(r["status"], DANGER)
            dot = tk.Canvas(f, width=8, height=8, bg=band, highlightthickness=0)
            dot.create_oval(1, 1, 7, 7, fill=col, outline="")
            dot.pack(side="left", pady=3)
            lbl = tk.Label(f, text=r["agent"][:26], bg=band, fg=TEXT, font=UIS,
                           anchor="w", cursor="hand2")
            lbl.pack(side="left", padx=(6, 0), fill="x", expand=True)
            dur = tk.Label(f, text=f"{r['elapsed']:.1f}s", bg=band,
                           fg=TEXT_MUTE, font=(UIS[0], 8), cursor="hand2")
            dur.pack(side="right")
            # whole row reacts, and clicking it shows the task detail
            hover_group([f, dot, lbl, dur], bg=HOVER, normal=band)
            for w in (f, lbl, dur, dot):
                w.bind("<Button-1>", lambda e, row=r: self._task_detail(row))
            self._task_widgets.append(f)

    def _task_detail(self, row):
        """A small popover with input/output — previously unreachable."""
        try:
            if getattr(self, "_detail", None) and self._detail.winfo_exists():
                self._detail.destroy()
        except Exception:
            pass
        w, h = 340, 168
        t = tk.Toplevel(self.root)
        self._detail = t
        t.withdraw()
        t.overrideredirect(True)
        try:
            t.attributes("-topmost", True)
        except Exception:
            pass
        body = RoundBody(t, w, h, radius=14, fill=PANEL, stroke=STROKE)
        body.pack(fill="both", expand=True)
        f = body.inner
        head = tk.Frame(f, bg=PANEL)
        head.pack(fill="x", padx=10, pady=(8, 2))
        tk.Label(head, text=row["agent"][:34], bg=PANEL, fg=TEXT, font=UIB,
                 anchor="w").pack(side="left")
        tk.Label(head, text=f"{row['elapsed']:.2f}s · {row['status']}", bg=PANEL,
                 fg=TEXT_MUTE, font=(UIS[0], 8)).pack(side="right")
        tk.Label(f, text="INPUT", bg=PANEL, fg=TEXT_MUTE,
                 font=(UIS[0], 8, "bold"), anchor="w").pack(fill="x",
                                                            padx=10)
        tk.Label(f, text=row["input"] or "—", bg=PANEL, fg=TEXT_DIM, font=UIS,
                 anchor="w", justify="left", wraplength=w - 24).pack(
            fill="x", padx=10, pady=(0, 6))
        tk.Label(f, text="OUTPUT", bg=PANEL, fg=TEXT_MUTE,
                 font=(UIS[0], 8, "bold"), anchor="w").pack(fill="x", padx=10)
        tk.Label(f, text=row["output"] or "—", bg=PANEL, fg=TEXT_DIM, font=UIS,
                 anchor="w", justify="left", wraplength=w - 24).pack(
            fill="x", padx=10)
        rx, ry = self.root.winfo_rootx(), self.root.winfo_rooty()
        t.geometry(f"{w}x{h}+{rx - 40}+{max(10, ry - h - 8)}")
        t.deiconify()
        t.lift()

        def away(_e=None):
            try:
                if t.winfo_exists():
                    t.destroy()
            except Exception:
                pass
        f.bind("<Button-1>", away, add="+")
        body.bind("<Button-1>", away, add="+")
        t.bind("<FocusOut>", away)

    def _tick(self):
        self._drain_ui()
        self._refresh_tasks()
        self._draw_face()
        self.root.after(1000, self._tick)
    # ---- settings ---------------------------------------------------------
    def open_settings(self):
        SettingsWindow(self)

    def _flash(self, msg, ok=True):
        self.status.config(text=msg[:120], fg=SUCCESS if ok else DANGER)


class SettingsWindow:
    """One place for the API key + agent picker."""

    def __init__(self, dock):
        self.dock = dock
        self.engine = dock.engine
        self.providers = self.engine.providers()
        self.provider = self.engine.agent_provider(dock.selected) or \
            self.providers[0]
        self._build()
    # ------------------------------------------------------------ layout --
    def _build(self):
        t = tk.Toplevel(self.dock.root)
        self.win = t
        t.title("TMEX Dock · Settings")
        t.configure(bg=BG)
        t.transient(self.dock.root)
        try:
            t.attributes("-topmost", True)
        except Exception:
            pass
        w, h = 400, 320
        rx, ry = self.dock.root.winfo_rootx(), self.dock.root.winfo_rooty()
        t.geometry(f"{w}x{h}+{rx + 20}+{max(20, ry - h - 10)}")
        t.minsize(360, 280)

        head = tk.Frame(t, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 2))
        tk.Label(head, text="Settings", bg=BG, fg=TEXT, font=UIB).pack(
            side="left")
        HoverLabel(head, text="✕", bg=BG, fg=TEXT_MUTE, font=UI, padx=6,
                   normal_bg=BG, hover=HOVER, command=t.destroy).pack(
            side="right")

        tk.Label(t, text="API key", bg=BG, fg=TEXT_MUTE,
                 font=(UIS[0], 8, "bold"), anchor="w").pack(fill="x", padx=14,
                                                            pady=(6, 2))

        # provider chips — clearly selectable, with a hover + selected state
        chips = tk.Frame(t, bg=BG)
        chips.pack(fill="x", padx=14)
        self._chip_labels = {}
        for p in self.providers:
            c = HoverLabel(chips, text=p, bg=GHOST, fg=TEXT_DIM, font=UIS,
                           padx=8, pady=3, normal_bg=GHOST, hover=HOVER,
                           command=lambda name=p: self.select(name))
            c.pack(side="left", padx=(0, 4), pady=2)
            self._chip_labels[p] = c

        row = tk.Frame(t, bg=BG)
        row.pack(fill="x", padx=14, pady=(10, 2))
        self.key_box = RingEntry(row, tk.Entry, bg=FIELD, show="•",
                                 width=24)
        self.key_entry = self.key_box.entry
        self.key_box.pack(side="left", fill="x", expand=True)

        # explicit eye toggle so the key is readable when the user wants it
        self.eye = HoverLabel(row, text="show", bg=GHOST, fg=TEXT_DIM,
                              font=UIS, padx=8, pady=3, normal_bg=GHOST,
                              hover=HOVER, command=self._toggle_eye)
        self.eye.pack(side="right", padx=(6, 0))
        self._shown = False

        self.msg = tk.Label(t, text="", bg=BG, fg=TEXT_MUTE, font=UIS,
                            anchor="w", wraplength=w - 28, justify="left")
        self.msg.pack(fill="x", padx=14, pady=(4, 0))

        btns = tk.Frame(t, bg=BG)
        btns.pack(fill="x", padx=14, pady=(10, 4))
        self.save_btn = HoverLabel(btns, text="Save", bg=ACCENT, fg=INK,
                                   font=UIB, padx=12, pady=4, normal_bg=ACCENT,
                                   hover=ACCENT_HI, command=self.save)
        self.save_btn.pack(side="right", padx=(6, 0))
        HoverLabel(btns, text="Test", bg=PANEL_ALT, fg=TEXT, font=UI, padx=12,
                   pady=4, normal_bg=PANEL_ALT, hover=HOVER,
                   command=self.test).pack(side="right", padx=(6, 0))
        HoverLabel(btns, text="Delete", bg=GHOST, fg=DANGER, font=UI, padx=12,
                   pady=4, normal_bg=GHOST, hover=HOVER,
                   command=self.delete).pack(side="left")

        tk.Frame(t, bg=STROKE, height=1).pack(fill="x", padx=14, pady=8)

        tk.Label(t, text="Agent", bg=BG, fg=TEXT_MUTE,
                 font=(UIS[0], 8, "bold"), anchor="w").pack(fill="x", padx=14)
        self.agent_row = tk.Frame(t, bg=BG)
        self.agent_row.pack(fill="x", padx=14, pady=(4, 6))
        self._render_agents()

        foot = tk.Frame(t, bg=BG)
        foot.pack(side="bottom", fill="x", padx=14, pady=8)
        tk.Label(foot, text=f"config: {self._cfg_path()}", bg=BG, fg=TEXT_MUTE,
                 font=(UIS[0], 8), anchor="w").pack(side="left")
        HoverLabel(foot, text="Open engine", bg=BG, fg=ACCENT, font=UIS,
                   normal_bg=BG, hover=HOVER,
                   command=lambda: self.msg.config(
                       text="run: python3 app.py", fg=TEXT_DIM)).pack(
            side="right")

        self.select(self.provider)
        self._tint_key_state()

    def _cfg_path(self):
        try:
            return str(self.engine.manager.paths.get("settings"))
        except Exception:
            return "~/.ai_agents_2027"

    def _render_agents(self):
        for w in self.agent_row.winfo_children():
            w.destroy()
        names = self.engine.agents()
        for n in names:
            sel = (n == self.dock.selected)
            lbl = HoverLabel(self.agent_row,
                             text=("● " if sel else "○ ") + n,
                             bg=(PANEL_ALT if sel else BG),
                             fg=(TEXT if sel else TEXT_DIM),
                             font=UIS, padx=6, pady=2,
                             normal_bg=(PANEL_ALT if sel else BG),
                             hover=HOVER,
                             command=lambda name=n: self.choose(name))
            lbl.pack(anchor="w")

    def choose(self, name):
        self.dock._choose_agent(name)
        self.provider = self.engine.agent_provider(name) or self.provider
        self.select(self.provider)
        self._render_agents()

    def select(self, provider):
        self.provider = provider
        for p, lbl in self._chip_labels.items():
            on = (p == provider)
            lbl.restyle(bg=ACCENT if on else GHOST,
                        fg=INK if on else TEXT_DIM)
            lbl._hover_bg = ACCENT_HI if on else HOVER
        self.key_box.set(self.engine.key_of(provider))
        self._tint_key_state()

    def _toggle_eye(self):
        self._shown = not self._shown
        self.key_box.config(show="" if self._shown else "•")
        self.eye.restyle(fg=ACCENT if self._shown else TEXT_DIM)
        self.eye.config(text="hide" if self._shown else "show")

    def _tint_key_state(self):
        has = bool(self.engine.key_of(self.provider))
        self.msg.config(
            text=("stored key found for " + self.provider) if has
            else ("no key stored for " + self.provider), fg=SUCCESS if has
            else TEXT_MUTE)

    def _val(self):
        return self.key_entry.get().strip()

    def save(self):
        key = self._val()
        if not key:
            self.msg.config(text="enter a key first", fg=WARNING)
            return
        okay = self.engine.set_key(self.provider, key)
        self.msg.config(text=f"saved {self.provider} key", fg=SUCCESS)
        self.dock._draw_face()
        if not okay:
            self.msg.config(text="save returned false", fg=DANGER)

    def test(self):
        key = self._val() or self.engine.key_of(self.provider)
        if not key:
            self.msg.config(text="no key to test", fg=WARNING)
            return
        self.msg.config(text="testing…", fg=TEXT_DIM)

        def go():
            ok, out = self.engine.test_key(self.provider, key)
            text = str(out)[:160]
            colour = SUCCESS if ok else DANGER
            self.dock._ui(lambda: self.msg.config(text=text, fg=colour))
        threading.Thread(target=go, daemon=True).start()

    def delete(self):
        if not self.engine.key_of(self.provider):
            self.msg.config(text="nothing stored", fg=TEXT_MUTE)
            return
        if self.engine.delete_key(self.provider):
            self.key_box.set("")
            self.msg.config(text=f"deleted {self.provider} key", fg=SUCCESS)
            self.dock._draw_face()
            self._tint_key_state()


# ------------------------------------------------------------------- main ---
def main():
    demo = "--demo" in sys.argv
    try:
        engine = DemoEngine() if demo else load_engine()
    except Exception as e:
        print(f"could not load TMEX engine: {type(e).__name__}: {e}")
        print("run with --demo, or from the TMEX folder so app.py imports.")
        return 2

    root = tk.Tk()
    root.title("TMEX Dock")
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass
    Dock(root, engine)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
