#!/usr/bin/env python3
"""
TMEX Bubbles 2 — Voice Assistant
================================================================
A single-file, voice-first front-end for TMEX.

It reuses the ENTIRE engine from app.py — the same agents, providers,
API keys, settings file, session memory, MCP servers, plugins, tool
schemas, confirmation broker and task monitor. Nothing about the core
logic is re-implemented here; this file only adds the voice layer:

    speak()  <- text-to-speech   (macOS `say`, Linux `espeak-ng`,
                                  Android `termux-tts-speak`, Windows SAPI)
    listen() <- speech-to-text   (SpeechRecognition + Google / Sphinx /
                                  Whisper, or `termux-speech-to-text`)

Voice loop
----------
  1. Click 🎤 (or press Space, or enable Hands-Free).
  2. Bubbles listens, transcribes, and shows your words as a user bubble.
  3. The transcript is handed to AgentManager.run_agent() exactly like a
     typed prompt in app.py — so Bash/desktop tools, launchers, vision,
     agentic loops and long-term memory all behave identically.
  4. The reply is added as an agent bubble and spoken aloud.

Data compatibility
------------------
Because it imports `app` as `core`, Bubbles² reads and writes the same
files as app.py / buddy.py / terminal.py:

    ~/.ai_agents_2027/agents.json      agents + system prompts
    ~/.ai_agents_2027/settings.json    provider keys + behaviour flags
    ~/.ai_agents_2027/memory/          conversation memory
    ~/.ai_agents_2027/sessions.json    chat sessions

So if you already configured app.py, Bubbles² just works — no setup.

Run
---
    python3 bubbles2.py
    python3 bubbles2.py --say "hello"          # TTS smoke test
    python3 bubbles2.py --selftest             # offline checks
    python3 bubbles2.py --agent "Claude"       # start on an agent

Flags: --voice NAME (macOS voice) --rate N (words per minute)
       --hands-free (auto listen after every reply) --no-tts
"""

import os
import sys
import time
import queue
import argparse
import platform
import threading
import subprocess
import tkinter as tk
from tkinter import ttk, messagebox

# ---------------------------------------------------------------------------
# Reuse everything from app.py — this is the "full app.py data"
# ---------------------------------------------------------------------------
try:
    import app as core
    from app import (
        VERSION,
        THEME,
        PROVIDER_META,
        AgentManager,
        TaskMonitor,
        ConfirmationBroker,
        PerfMonitor,
        apply_theme,
        UI_FONT,
        UI_FONT_SMALL,
        UI_FONT_BOLD,
        UI_FONT_LARGE,
        UI_FONT_TITLE,
        MONO_FONT,
        _fit_window,
        install_click_focus_fix,
        ensure_front,
        BASE_DIR,
        SETTINGS_FILE,
        CONFIG_FILE,
    )
    CORE_OK = True
    CORE_ERROR = ""
except Exception as _e:  # pragma: no cover - only when app.py is missing
    CORE_OK = False
    CORE_ERROR = f"{type(_e).__name__}: {_e}"
    VERSION = "unknown"
    THEME = {"bg": "#0e1116", "panel": "#161b22", "panel_alt": "#1c2230",
             "border": "#2a3140", "text": "#e6edf3", "text_dim": "#8b949e",
             "accent": "#58a6ff", "accent_hi": "#79c0ff",
             "success": "#3fb950", "warning": "#d29922",
             "danger": "#f85149", "purple": "#bc8cff"}
    UI_FONT = ("Helvetica", 10)
    UI_FONT_SMALL = ("Helvetica", 9)
    UI_FONT_BOLD = ("Helvetica", 10, "bold")
    UI_FONT_LARGE = ("Helvetica", 12, "bold")
    UI_FONT_TITLE = ("Helvetica", 16, "bold")
    MONO_FONT = ("Menlo", 9)
    BASE_DIR = os.path.expanduser("~/.ai_agents_2027")

APP_TITLE = "TMEX Bubbles² — Voice Assistant"
VOICE_HISTORY = os.path.join(BASE_DIR, "voice_history.jsonl")

IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"
IS_TERMUX = ("com.termux" in os.environ.get("PREFIX", "")
             or os.path.exists("/data/data/com.termux"))


# ---------------------------------------------------------------------------
# Text-to-speech
# ---------------------------------------------------------------------------
class Speaker:
    """Cross-platform text-to-speech.

    Priority: native macOS `say` → termux-tts-speak → espeak-ng/espeak
              → pyttsx3 (pure python) → silent fallback.
    All calls run on a worker thread so the Tk loop never blocks.
    """

    def __init__(self, enabled=True, voice="", rate=180):
        self.enabled = enabled
        self.voice = voice or ""
        self.rate = int(rate or 180)
        self.q = queue.Queue()
        self._stop = threading.Event()
        self.backend = self._detect_backend()
        self._speaking = False
        t = threading.Thread(target=self._worker, daemon=True)
        t.start()

    # ----------------------------- backend -------------------------------
    @staticmethod
    def _which(name):
        for d in (os.environ.get("PATH", ""), "/usr/bin", "/bin",
                  "/usr/local/bin", "/opt/homebrew/bin"):
            p = os.path.join(d, name)
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
        return None

    def _detect_backend(self):
        if IS_MAC and self._which("say"):
            return "say"
        if IS_TERMUX and self._which("termux-tts-speak"):
            return "termux"
        for exe in ("espeak-ng", "espeak"):
            p = self._which(exe)
            if p:
                return p
        try:
            import pyttsx3  # noqa: F401
            return "pyttsx3"
        except Exception:
            pass
        return None

    # ------------------------------ api ----------------------------------
    @property
    def available(self):
        return self.backend is not None

    @property
    def speaking(self):
        return self._speaking

    def say(self, text, interrupt=False):
        text = (text or "").strip()
        if not self.enabled or not text or not self.available:
            return
        if interrupt:
            self.stop()
        self.q.put(text)

    def stop(self):
        """Kill whatever is currently being spoken."""
        self._stop.set()
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        b = self.backend
        try:
            if b == "say":
                subprocess.run(["/usr/bin/killall", "say"],
                               capture_output=True, timeout=5)
            elif b in ("espeak-ng", "espeak"):
                subprocess.run(["/usr/bin/pkill", "-f", b],
                               capture_output=True, timeout=5)
        except Exception:
            pass
        self._speaking = False
        self._stop.clear()

    # ---------------------------- worker ---------------------------------
    def _worker(self):
        pyttsx3_engine = None
        while True:
            text = self.q.get()
            if not text:
                continue
            self._speaking = True
            try:
                b = self.backend
                if b == "say":
                    argv = ["/usr/bin/say", "-r", str(self.rate)]
                    if self.voice:
                        argv += ["-v", self.voice]
                    argv.append(text)
                    subprocess.run(argv, timeout=max(30, len(text) // 6))
                elif b == "termux":
                    subprocess.run(["termux-tts-speak", text],
                                   timeout=max(30, len(text) // 6))
                elif b in ("espeak-ng", "espeak"):
                    subprocess.run([b, "-s", str(self.rate), text],
                                   timeout=max(30, len(text) // 6))
                elif b == "pyttsx3":
                    if pyttsx3_engine is None:
                        import pyttsx3
                        pyttsx3_engine = pyttsx3.init()
                        pyttsx3_engine.setProperty("rate", self.rate)
                    pyttsx3_engine.say(text)
                    pyttsx3_engine.runAndWait()
            except Exception:
                pass
            finally:
                self._speaking = False


# ---------------------------------------------------------------------------
# Speech-to-text
# ---------------------------------------------------------------------------
class Listener:
    """Cross-platform speech recognition.

    macOS/Linux/Windows : SpeechRecognition (Google Web Speech, free) with a
                          local Sphinx / Whisper fallback when offline.
    Termux              : `termux-speech-to-text` (Android's own recogniser).
    """

    def __init__(self, language="en-US", engine="google"):
        self.language = language
        self.engine = engine
        self.error = ""
        self._sr = None
        try:
            import speech_recognition as sr
            self._sr = sr
        except Exception as e:
            self.error = ("SpeechRecognition not installed — run: "
                          "pip install SpeechRecognition pyaudio")
            self._sr = None

    @property
    def available(self):
        if IS_TERMUX and Speaker._which("termux-speech-to-text"):
            return True
        if self._sr is not None:
            try:
                self._sr.Microphone.list_microphone_names()
                return True
            except Exception:
                return True  # assume yes; failure surfaces per-call
        return False

    def listen(self, timeout=8, phrase_limit=12):
        """Blocking. Returns (text, error)."""
        if IS_TERMUX and Speaker._which("termux-speech-to-text"):
            try:
                r = subprocess.run(["termux-speech-to-text"],
                                   capture_output=True, text=True,
                                   timeout=timeout + 10)
                out = (r.stdout or "").strip()
                return (out, "") if out else ("", "no speech detected")
            except Exception as e:
                return "", str(e)

        if self._sr is None:
            return "", self.error

        sr = self._sr
        rec = sr.Recognizer()
        rec.energy_threshold = 300
        rec.dynamic_energy_threshold = True
        try:
            with sr.Microphone() as source:
                rec.adjust_for_ambient_noise(source, duration=0.4)
                audio = rec.listen(source, timeout=timeout,
                                   phrase_time_limit=phrase_limit)
        except sr.WaitTimeoutError:
            return "", "listening timed out — nothing heard"
        except Exception as e:
            return "", f"microphone error: {e}"

        try:
            if self.engine == "google":
                text = rec.recognize_google(audio, language=self.language)
            elif self.engine == "sphinx":
                text = rec.recognize_sphinx(audio)
            elif self.engine == "whisper":
                text = rec.recognize_whisper(audio)
            else:
                text = rec.recognize_google(audio, language=self.language)
            return (text.strip(), "")
        except sr.UnknownValueError:
            return "", "couldn't understand the audio"
        except sr.RequestError as e:
            # Offline fallback
            try:
                return rec.recognize_sphinx(audio).strip(), ""
            except Exception:
                return "", f"speech service unreachable: {e}"
        except Exception as e:
            return "", str(e)


# ---------------------------------------------------------------------------
# Voice UI
# ---------------------------------------------------------------------------
class BubblesVoice:
    def __init__(self, root, opts):
        self.root = root
        self.opts = opts
        self.listening = False
        self.busy = False
        self.pending_thread = None
        self.events = queue.Queue()

        root.title(APP_TITLE)
        try:
            apply_theme(root)
        except Exception:
            root.configure(bg=THEME["bg"])
        try:
            _fit_window(root, 760, 720, 560, 460)
        except Exception:
            root.geometry("760x720")

        # Activate-on-show must happen before any widget is built, otherwise
        # the first click after launch lands on an inactive window and is
        # consumed by the WM. Previously this lived in main() inside a bare
        # try/except, so a failure left the window with no protection at all.
        try:
            install_click_focus_fix(root)
            ensure_front(root)
        except Exception as _e:
            print(f"[bubbles] activation fix unavailable: {_e}", file=sys.stderr)

        self.speaker = Speaker(enabled=not opts.no_tts,
                               voice=opts.voice, rate=opts.rate)
        self.listener = Listener(language=opts.language)

        # ---- shared engine, exactly as app.py builds it ----
        if CORE_OK:
            self.monitor = TaskMonitor()
            self.confirm = ConfirmationBroker(root)
            self.manager = AgentManager(self.monitor, self.confirm,
                                        perf=PerfMonitor())
        else:
            self.manager = None

        self.hands_free = tk.BooleanVar(value=bool(opts.hands_free))
        self.tts_on = tk.BooleanVar(value=not opts.no_tts)

        self._build_ui(opts.agent)
        self._pump()

        if not CORE_OK:
            self._agent_bubble(
                "⚠ Could not import app.py — run Bubbles² from the same "
                f"folder as app.py.\n\n{CORE_ERROR}")
        else:
            self._greet()

    # ------------------------------- UI ----------------------------------
    def _build_ui(self, start_agent):
        root = self.root
        hdr = ttk.Frame(root)
        hdr.pack(fill="x", padx=12, pady=(10, 4))
        ttk.Label(hdr, text="🫧 Bubbles²", style="Header.TLabel").pack(side="left")
        ttk.Label(hdr, text=f"voice assistant · engine {VERSION}",
                  style="Dim.TLabel").pack(side="left", padx=(8, 0))

        self.status = ttk.Label(hdr, text="● ready", style="Dim.TLabel")
        self.status.pack(side="right")

        # agent row ------------------------------------------------------
        row = ttk.Frame(root)
        row.pack(fill="x", padx=12, pady=4)
        ttk.Label(row, text="Agent:", style="TLabel").pack(side="left")
        names = self.manager.get_agent_names() if self.manager else []
        self.agent_var = tk.StringVar(
            value=start_agent if start_agent in names
            else (names[0] if names else ""))
        self.agent_box = ttk.Combobox(row, textvariable=self.agent_var,
                                      values=names, state="readonly", width=28)
        self.agent_box.pack(side="left", padx=(6, 12))
        self.agent_box.bind("<<ComboboxSelected>>", self._on_agent_change)

        ttk.Checkbutton(row, text="🔁 Hands-free",
                        variable=self.hands_free).pack(side="left")
        ttk.Checkbutton(row, text="🔊 Speak replies",
                        variable=self.tts_on,
                        command=self._on_tts_toggle).pack(side="left", padx=8)

        # transcript -----------------------------------------------------
        wrap = ttk.Frame(root, style="Card.TFrame")
        wrap.pack(fill="both", expand=True, padx=12, pady=6)
        self.canvas = tk.Canvas(wrap, bg=THEME["panel"],
                                highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.canvas, bg=THEME["panel"])
        self._win = self.canvas.create_window((0, 0), window=self.inner,
                                              anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(
            scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self._win,
                                                             width=e.width))
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.bind_all(seq, self._on_wheel)

        # controls -------------------------------------------------------
        ctl = ttk.Frame(root)
        ctl.pack(fill="x", padx=12, pady=(0, 10))

        self.mic_btn = tk.Button(
            ctl, text="🎤  Tap to speak", font=UI_FONT_LARGE,
            bg=THEME["accent"], fg="#04121f", activebackground=THEME["accent_hi"],
            relief="flat", padx=16, pady=10, command=self.toggle_listen,
            cursor="hand2")
        self.mic_btn.pack(side="left")

        self.stop_btn = tk.Button(
            ctl, text="■ Stop", font=UI_FONT, bg=THEME["panel_alt"],
            fg=THEME["text"], relief="flat", padx=12, pady=10,
            command=self.stop_all, cursor="hand2")
        self.stop_btn.pack(side="left", padx=8)

        entry_row = ttk.Frame(root)
        entry_row.pack(fill="x", padx=12, pady=(0, 4))
        self.entry = tk.Entry(entry_row, font=UI_FONT, bg=THEME["panel_alt"],
                              fg=THEME["text"], insertbackground=THEME["text"],
                              relief="flat")
        self.entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.entry.bind("<Return>", lambda e: self.send_typed())
        tk.Button(entry_row, text="Send", font=UI_FONT_BOLD,
                  bg=THEME["success"], fg="#04121f", relief="flat",
                  padx=14, command=self.send_typed,
                  cursor="hand2").pack(side="left", padx=(8, 0))

        hint = ttk.Label(root, style="Dim.TLabel",
                         text=("Space = listen · Esc = stop · typed text works "
                               "exactly like the mic"))
        hint.pack(fill="x", padx=14, pady=(0, 8))

        root.bind("<space>", self._space_key)
        root.bind("<Escape>", lambda e: self.stop_all())

        self._report_backends()

    def _report_backends(self):
        bits = []
        bits.append("TTS: " + (self.speaker.backend or "unavailable"))
        bits.append("STT: " + ("ready" if self.listener.available else "unavailable"))
        self._agent_bubble(
            "🫧 Voice channel online.\n" + " · ".join(bits) +
            ("\n\nTip: say “what can you do” or “take a screenshot”."))

    # ---------------------------- bubbles --------------------------------
    def _on_wheel(self, event):
        try:
            d = 1 if getattr(event, "delta", 0) < 0 or event.num == 5 else -1
            self.canvas.yview_scroll(d, "units")
        except Exception:
            pass

    def _bubble(self, text, mine=False):
        rowf = tk.Frame(self.inner, bg=THEME["panel"])
        rowf.pack(fill="x", padx=8, pady=4)
        bg = THEME["accent"] if mine else THEME["panel_alt"]
        fg = "#04121f" if mine else THEME["text"]
        lbl = tk.Label(rowf, text=text, bg=bg, fg=fg, font=UI_FONT,
                       justify="left", anchor="w", wraplength=520,
                       padx=12, pady=8, bd=0)
        lbl.pack(side="right" if mine else "left")
        lbl.bind("<Configure>",
                 lambda e: lbl.configure(wraplength=max(
                     240, self.canvas.winfo_width() - 90)))
        self.root.update_idletasks()
        self.canvas.yview_moveto(1.0)
        return lbl

    def _agent_bubble(self, text):
        return self._bubble(text, mine=False)

    def _user_bubble(self, text):
        return self._bubble(text, mine=True)

    # ------------------------------ state --------------------------------
    def _set_status(self, text, colour=None):
        try:
            self.status.configure(text=text,
                                  foreground=colour or THEME["text_dim"])
        except Exception:
            pass

    def _on_agent_change(self, _e=None):
        self._agent_bubble(f"Agent → **{self.agent_var.get()}**")
        self.speaker.say(f"Switched to {self.agent_var.get()}")

    def _on_tts_toggle(self):
        self.speaker.enabled = bool(self.tts_on.get())
        if not self.speaker.enabled:
            self.speaker.stop()

    def _space_key(self, event):
        if isinstance(event.widget, tk.Entry):
            return
        self.toggle_listen()

    def _greet(self):
        agent = self.agent_var.get()
        key_ok = bool(self.manager.resolve_key(
            self.manager.get_agent(agent).get("provider", ""))) \
            if self.manager and self.manager.get_agent(agent).get("type") in \
            ("llm", "agentic") else True
        extra = "" if key_ok else ("\n\n⚠ No API key found for this agent's "
                                   "provider — add one in app.py ⚙ Providers.")
        line = f"Hi! I'm Bubbles². Active agent: {agent}.{extra}"
        self._agent_bubble(line)
        self.speaker.say("Bubbles 2 ready. Tap the microphone and speak.")

    # ----------------------------- actions -------------------------------
    def toggle_listen(self):
        if self.listening:
            return
        if self.busy:
            self._agent_bubble("⏳ Still working on the last request…")
            return
        self.start_listen()

    def start_listen(self):
        if not self.listener.available:
            self._agent_bubble("🎤 " + (self.listener.error or
                                        "No microphone / STT backend found."))
            return
        self.listening = True
        self.mic_btn.configure(text="🎙 Listening…", bg=THEME["warning"])
        self._set_status("● listening", THEME["warning"])
        self.speaker.stop()
        self.pending_thread = threading.Thread(target=self._listen_worker,
                                               daemon=True)
        self.pending_thread.start()

    def _listen_worker(self):
        text, err = self.listener.listen()
        self.events.put(("heard", text, err))

    def stop_all(self):
        self.speaker.stop()
        if self.manager:
            try:
                self.manager.cancel_current()
            except Exception:
                pass
        self._set_status("● stopped", THEME["danger"])
        self.mic_btn.configure(text="🎤  Tap to speak", bg=THEME["accent"])

    def send_typed(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.entry.delete(0, "end")
        self._dispatch(text, spoken=False)

    # --------------------------- dispatch --------------------------------
    def _dispatch(self, text, spoken=True):
        if not self.manager:
            self._agent_bubble("⚠ app.py engine unavailable.")
            return
        if self.busy:
            self._agent_bubble("⏳ Busy — say “stop” first.")
            return
        agent = self.agent_var.get()
        self._user_bubble(text)
        self._log_voice(text, agent)
        self.busy = True
        self._set_status("● thinking", THEME["accent"])
        self.mic_btn.configure(text="💭 Thinking…", bg=THEME["panel_alt"])
        placeholder = self._agent_bubble("…")

        def cb(out):
            self.events.put(("reply", out, placeholder))

        try:
            self.manager.run_agent(agent, text, cb)
        except Exception as e:
            self.events.put(("reply", f"⚠ {type(e).__name__}: {e}", placeholder))

    def _log_voice(self, text, agent):
        try:
            os.makedirs(BASE_DIR, exist_ok=True)
            import json
            with open(VOICE_HISTORY, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"ts": time.time(), "agent": agent,
                                     "text": text}) + "\n")
        except Exception:
            pass

    @staticmethod
    def _for_speech(text):
        """Strip markdown / symbols so TTS doesn't read 'asterisk asterisk'."""
        out = []
        for ch in text or "":
            if ch in "*#`_>|":
                continue
            out.append(" " if ch in "\n\t" else ch)
        s = "".join(out)
        while "  " in s:
            s = s.replace("  ", " ")
        return s.strip()[:1200]

    # ----------------------------- pump ----------------------------------
    def _pump(self):
        try:
            while True:
                kind, a, b = self.events.get_nowait()
                if kind == "heard":
                    self.listening = False
                    self.mic_btn.configure(text="🎤  Tap to speak",
                                           bg=THEME["accent"])
                    if a:
                        self._set_status("● ready")
                        self._dispatch(a)
                    else:
                        self._set_status("● ready")
                        if b and "timed out" not in b:
                            self._agent_bubble(f"🎤 {b}")
                elif kind == "reply":
                    self.busy = False
                    try:
                        b.configure(text=a)
                    except Exception:
                        self._agent_bubble(a)
                    self._set_status("● ready", THEME["success"])
                    self.mic_btn.configure(text="🎤  Tap to speak",
                                           bg=THEME["accent"])
                    self.canvas.yview_moveto(1.0)
                    if self.tts_on.get():
                        self.speaker.say(self._for_speech(a))
                    if self.hands_free.get() and not self.listening:
                        self.root.after(1200, self.start_listen)
        except queue.Empty:
            pass
        self.root.after(120, self._pump)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def selftest():
    print("TMEX Bubbles² self-test")
    print("-" * 52)
    print(f"app.py import        : {'OK' if CORE_OK else 'FAIL ' + CORE_ERROR}")
    sp = Speaker(enabled=True)
    print(f"TTS backend          : {sp.backend or 'none (silent)'}")
    li = Listener()
    print(f"STT available        : {li.available}" +
          (f"  ({li.error})" if li.error else ""))
    if CORE_OK:
        mgr = AgentManager(TaskMonitor(), type("C", (), {
            "ask": lambda *a, **k: True,
            "ask_input": lambda *a, **k: "",
            "ask_choice": lambda *a, **k: "Skip"})())
        agents = mgr.get_agent_names()
        print(f"agents from app.py   : {len(agents)} -> {', '.join(agents[:6])}"
              + (" …" if len(agents) > 6 else ""))
        print(f"settings file        : {SETTINGS_FILE} "
              f"({'exists' if os.path.exists(SETTINGS_FILE) else 'not yet created'})")
        provs = sorted({a.get('provider', '') for a in mgr.agents.values()} - {''})
        keyed = [p for p in provs if mgr.resolve_key(p)]
        print(f"providers configured : {', '.join(keyed) or 'none (set keys in app.py)'}")
    print("-" * 52)
    print("Result:", "PASS" if CORE_OK else "FAIL")
    return 0 if CORE_OK else 1


def main(argv=None):
    p = argparse.ArgumentParser(description="TMEX Bubbles² — voice assistant")
    p.add_argument("--agent", default="Auto-Pilot (Agentic)")
    p.add_argument("--voice", default="", help="TTS voice name (macOS `say -v ?`)")
    p.add_argument("--rate", type=int, default=180, help="speech rate (wpm)")
    p.add_argument("--language", default="en-US", help="STT language code")
    p.add_argument("--hands-free", action="store_true",
                   help="auto-listen after every reply")
    p.add_argument("--no-tts", action="store_true", help="disable spoken replies")
    p.add_argument("--say", default="", help="speak a phrase and exit")
    p.add_argument("--selftest", action="store_true")
    opts = p.parse_args(argv)

    if opts.selftest:
        return selftest()

    if opts.say:
        sp = Speaker(enabled=True, voice=opts.voice, rate=opts.rate)
        if not sp.available:
            print("No TTS backend found.", file=sys.stderr)
            return 1
        sp.say(opts.say)
        while sp.speaking or not sp.q.empty():
            time.sleep(0.1)
        time.sleep(0.4)
        return 0

    root = tk.Tk()
    try:
        app = BubblesVoice(root, opts)
        try:
            # Bring the window to the front once it is actually mapped.
            root.after(120, lambda: ensure_front(root))
        except Exception:
            pass
    except Exception as e:
        import traceback
        traceback.print_exc()
        try:
            messagebox.showerror("Bubbles² startup failed", str(e))
        except Exception:
            pass
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
