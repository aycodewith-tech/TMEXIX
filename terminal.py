#!/usr/bin/env python3
"""
TMEX Terminal — CLI companion to app.py
============================================
Shares the EXACT SAME data and logic as app.py:

  • ~/.ai_agents_2027/settings.json       (API keys + behavior toggles)
  • ~/.ai_agents_2027/agents.json         (agent definitions)
  • ~/.ai_agents_2027/memory/*.json       (conversations)
  • ~/.ai_agents_2027/schedules.json      (scheduled tasks)
  • ~/.ai_agents_2027/mcp_servers.json + plugins/

What's new in this version:
  • Vision indicator in agent listings ([vision] tag)
  • /longterm on|off to run agents in long-term mode
  • Banner shows long-term state
  • Full numeric settings editor (already present, re-verified)
  • Applied long_term flag when running tasks

Run:
    python3 terminal.py                  # interactive REPL
    python3 terminal.py --agent "..."    # start with a specific agent
    python3 terminal.py --input "..."    # run one task and exit
    python3 terminal.py --list-agents    # list agents and exit
    python3 terminal.py --list-keys      # show key status and exit
    python3 terminal.py --setup          # re-run the device profile wizard
"""

import os
import sys
import time
import queue
import json
import argparse
import threading
from datetime import datetime, timedelta

try:
    import signal
    signal.signal(signal.SIGINT, signal.default_int_handler)
except Exception:
    pass

if os.name == "nt":
    os.system("")

# ---------------------------------------------------------------------------
# Reuse app.py
# ---------------------------------------------------------------------------
print("\033[2m  loading config, agents, MCP…\033[0m", end="\r", flush=True)
import app as core  # noqa: F401
from app import (
    VERSION,
    PROVIDER_META,
    AgentManager,
    TaskMonitor,
    PerfMonitor,
    PluginManager,
    MCPManager,
    BrowserSession,
    ScheduleStore,
    Scheduler,
    SystemInfo,
    is_termux,
    has_display,
    _model_supports_vision,
)
print(" " * 60, end="\r", flush=True)

import tui  # noqa: E402  (text UI design system)


# ---------------------------------------------------------------------------
# ANSI helpers
# ---------------------------------------------------------------------------
def _supports_color():
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("FORCE_COLOR"):
        return True
    if not sys.stdout.isatty():
        return False
    if os.getenv("TERM") == "dumb":
        return False
    return True


COLOR = _supports_color()


def _c(text, code):
    if not COLOR:
        return str(text)
    return f"\033[{code}m{text}\033[0m"


def bold(s):   return _c(s, "1")
def dim(s):    return _c(s, "2")
def red(s):    return _c(s, "31")
def green(s):  return _c(s, "32")
def yellow(s): return _c(s, "33")
def blue(s):   return _c(s, "34")
def purple(s): return _c(s, "35")
def cyan(s):   return _c(s, "36")


def _supports_readline():
    try:
        import readline  # noqa
        return True
    except ImportError:
        return False


HAS_READLINE = _supports_readline()


def _pop_readline_history():
    if not HAS_READLINE:
        return
    try:
        import readline
        n = readline.get_current_history_length()
        if n > 0:
            readline.remove_history_item(n - 1)
    except Exception:
        pass


def _safe_input(prompt, default=""):
    try:
        v = input(prompt)
        return v if v is not None else default
    except (EOFError, KeyboardInterrupt):
        return default


# ---------------------------------------------------------------------------
# Terminal confirmation broker
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Presentation helpers — thin wrappers over tui so every screen looks alike
# ---------------------------------------------------------------------------
def _head(title, sub=""):
    """Section header: labelled rule plus an optional dim subtitle."""
    out = [tui.rule(title)]
    if sub:
        out.append(tui.muted("  " + sub))
    return "\n".join(out)


def _turn(label, role="accent"):
    """Rule with a coloured inline label — used for You/Agent turn headers."""
    w = tui.term_width()
    inner = f" {label} "
    pad_n = max(0, w - tui.dwidth(inner) - 2)
    return (tui.fg(tui.G["h"] * 2, "border") + tui.fg(inner, role)
            + tui.fg(tui.G["h"] * pad_n, "border"))


def _footer(actions=None, note=""):
    """Action bar of [key] label chips, e.g. [a] add · [e] edit."""
    chips = []
    for key, label in (actions or []):
        chips.append(tui.fg(f"[{key}]", "accent") + tui.muted(f" {label}"))
    line = ("   " + tui.fg(f" {tui.G['sep']}  ", "border").join(chips)) if chips else ""
    if note:
        line = (line + "\n" if line else "") + tui.muted("   " + note)
    return line


def _ask(prompt, default=""):
    """Input with the shared prompt styling."""
    return _safe_input(tui.muted(f"   {prompt} "), default)


def _badge(text, role="accent"):
    return tui.fg(f" {text} ", role)


def _ago(ts):
    """'3m ago' style relative time from an ISO timestamp."""
    try:
        dt = datetime.fromisoformat(str(ts))
    except Exception:
        return str(ts or "")[:16]
    secs = (datetime.now() - dt).total_seconds()
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{int(secs // 60)}m ago"
    if secs < 86400:
        return f"{int(secs // 3600)}h ago"
    return f"{int(secs // 86400)}d ago"


def _dur(ms):
    """Human duration from milliseconds."""
    if ms is None:
        return "—"
    try:
        ms = float(ms)
    except Exception:
        return "—"
    if ms < 1000:
        return f"{ms:.0f}ms"
    if ms < 60000:
        return f"{ms / 1000:.1f}s"
    return f"{ms / 60000:.1f}m"


def _ellipsis(s, n):
    s = str(s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"
class TerminalConfirm:
    def __init__(self):
        self.requests = queue.Queue()
        self.auto_yes = False

    def ask(self, title, message, timeout=120):
        if self.auto_yes:
            return True
        result = {"value": False}
        ev = threading.Event()
        self.requests.put({"kind": "yesno", "title": title,
                           "message": message, "result": result, "event": ev})
        ev.wait(timeout=timeout + 5)
        return bool(result["value"])

    def ask_input(self, title, message, default="", timeout=300):
        if self.auto_yes:
            return default or ""
        result = {"value": None}
        ev = threading.Event()
        self.requests.put({"kind": "input", "title": title,
                           "message": message, "default": default,
                           "result": result, "event": ev})
        ev.wait(timeout=timeout + 5)
        return result["value"] if result["value"] is not None else (default or "")

    def ask_choice(self, title, message, options, timeout=600):
        if self.auto_yes:
            return options[0] if options else None
        result = {"value": options[-1] if options else None}
        ev = threading.Event()
        self.requests.put({"kind": "choice", "title": title,
                           "message": message, "options": options,
                           "result": result, "event": ev})
        ev.wait(timeout=timeout + 5)
        return result["value"]

    def cancel_all(self):
        while True:
            try:
                req = self.requests.get_nowait()
            except queue.Empty:
                break
            if req["event"].is_set():
                continue
            k = req["kind"]
            if k == "yesno":
                req["result"]["value"] = False
            elif k == "input":
                req["result"]["value"] = req.get("default", "")
            elif k == "choice":
                opts = req.get("options", [])
                req["result"]["value"] = opts[-1] if opts else None
            req["event"].set()


# ---------------------------------------------------------------------------
# First-launch device profile wizard
# ---------------------------------------------------------------------------
DEVICE_OPTIONS = [
    ("desktop", "Desktop (stationary PC)"),
    ("laptop", "Laptop"),
    ("server", "Server (headless)"),
    ("vm", "Virtual machine / Docker"),
    ("termux", "Android / Termux"),
    ("wsl", "WSL (Windows Subsystem for Linux)"),
    ("sbc", "Raspberry Pi / single-board computer"),
    ("other", "Other"),
]

USE_CASE_OPTIONS = [
    ("general", "General desktop automation"),
    ("research", "Web research / information gathering"),
    ("dev", "Software development / file management"),
    ("sysadmin", "System administration / server tasks"),
    ("android", "Android / Termux automation"),
    ("mixed", "Mixed / all of the above"),
]


def first_launch_wizard(manager):
    """Collect a one-time device profile used by agentic agents."""
    print()
    print(tui.panel("Device profile", [
        tui.muted("helps agentic agents understand this machine"),
        tui.muted("every question is skippable · re-run any time with /setup"),
    ], role="accent"))
    print()

    info = SystemInfo.detect()
    step = [0]

    def next_step(label):
        step[0] += 1
        print()
        print(tui.rule(f"step {step[0]} · {label}"))

    def pick(label, options):
        next_step(label)
        idx = tui.ask_menu(f"{label}?", [o[1] for o in options],
                           prompt="pick · q = skip")
        return options[idx] if idx is not None else None

    d = pick("device type", DEVICE_OPTIONS)
    profile = {
        "device_type": d[0] if d else "",
        "device_label": d[1] if d else "",
        "os": (info.get("distro") or info.get("os") or "").strip(),
        "desktop_env": (info.get("desktop") or "").strip(),
        "session": (info.get("session") or "").strip(),
        "use_case": "", "use_case_label": "", "notes": "",
        "detected": {
            "os": info.get("os"), "release": info.get("release"),
            "arch": info.get("arch"), "distro": info.get("distro"),
            "termux": info.get("termux"), "session": info.get("session"),
            "desktop": info.get("desktop"), "is_root": info.get("is_root"),
        },
        "ts": datetime.now().isoformat(timespec="seconds"),
    }

    if not profile["device_type"]:
        if is_termux():
            profile["device_type"] = "termux"
            profile["device_label"] = "Android / Termux"
        elif os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
            profile["device_type"] = "container"
            profile["device_label"] = "Container"

    next_step("operating system")
    print(tui.muted(f"   detected: {profile['os'] or '(unknown)'}"))
    ans = _ask("Enter = accept, or type the correct OS ›").strip()
    if ans:
        profile["os"] = ans

    if has_display() or profile["desktop_env"]:
        next_step("desktop environment")
        print(tui.muted(f"   detected: {profile['desktop_env'] or profile['session']}"))
        ans = _ask("Enter = accept, or DE (gnome/kde/i3/sway/headless) ›").strip()
        if ans:
            profile["desktop_env"] = ans

    u = pick("main use case", USE_CASE_OPTIONS)
    if u:
        profile["use_case"], profile["use_case_label"] = u[0], u[1]

    next_step("notes")
    ans = _ask("notes (Enter to skip) ›").strip()
    if ans:
        profile["notes"] = ans

    manager.settings["device_profile"] = profile
    manager.settings["terminal_first_launch_done"] = True
    manager.save_settings()

    print()
    print(tui.kv([
        ("device", tui.fg(profile["device_label"] or "—", "text")),
        ("os", tui.fg(profile["os"] or "—", "text")),
        ("desktop", tui.fg(profile["desktop_env"] or "—", "text")),
        ("use case", tui.fg(profile["use_case_label"] or "—", "text")),
    ], indent=3))
    print()
    print(tui.ok("profile saved — agentic agents will use it"))
    print(tui.muted("   change later with /setup or /profile"))
    print()
class TerminalScheduler(Scheduler):
    def __init__(self, store, manager, buddy,
                 on_fire=None, tick_seconds=30):
        super().__init__(store, manager, on_fire=on_fire,
                         tick_seconds=tick_seconds)
        self.buddy = buddy

    def _check(self):
        if self.buddy and self.buddy._is_running:
            return
        super()._check()


# ---------------------------------------------------------------------------
# Terminal buddy
# ---------------------------------------------------------------------------
class TerminalBuddy:
    def __init__(self):
        self.monitor = TaskMonitor()
        self.confirm = TerminalConfirm()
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

        self.ui_events = queue.Queue()
        self.result_queue = queue.Queue()
        # Tracks streamed assistant text for the current turn so the final
        # "response" block doesn't repeat text already shown via the
        # reasoning stream when `show_thinking` is enabled.
        self._turn_streamed = ""       # accumulated text for this turn
        self._turn_streamed_last = ""  # last streamed block (for comparison)
        self._schedule_results = []
        self._scheduler_running_count = 0
        self._done = None
        self._started = 0.0
        self._is_running = False
        self._watchdog = int(
            self.manager.settings.get("watchdog_seconds", 600))
        self.show_thinking = bool(
            self.manager.settings.get("terminal_show_thinking", False))
        self._long_term_default = bool(
            self.manager.settings.get("terminal_long_term_default", False))

        self.sched_store = ScheduleStore()
        self.scheduler = None

        self.current_agent = self._load_last_agent()

    # ------------------------------------------------------------------
    def _provider_has_key(self, provider):
        """True when this provider can actually authenticate."""
        if not provider:
            return False
        keys = self.manager.settings.get("keys", {}) or {}
        if keys.get(provider):
            return True
        env = (PROVIDER_META.get(provider, {}) or {}).get("key_env")
        return bool(env and os.environ.get(env))

    def _load_last_agent(self):
        names = self.manager.get_agent_names()
        if not names:
            return None
        last = (self.manager.settings.get("terminal_last_agent")
                or self.manager.settings.get("buddy_last_agent"))

        def usable(n):
            ag = self.manager.get_agent(n) or {}
            return self._provider_has_key(ag.get("provider", ""))

        order = []
        if last and last in names:
            order.append(last)
        for pref in ("Web Researcher (Agentic)", "Auto-Pilot (Agentic)"):
            if pref in names and pref not in order:
                order.append(pref)
        order += [n for n in names if n not in order]

        # Prefer what the user used last — but only if it can authenticate,
        # otherwise the first thing they'd see is a "no API key" error.
        for name in order:
            if usable(name):
                self._agent_switched_from = (
                    last if (last and name != last and last in names) else None)
                return name
        self._agent_switched_from = None
        return order[0]

    def _save_last_agent(self, name):
        self.manager.settings["terminal_last_agent"] = name
        self.manager.save_settings()

    def _on_agent_event(self, kind, payload):
        if self._scheduler_running_count > 0:
            return
        self.ui_events.put((kind, payload))

    def _on_schedule_fire(self, sid, output):
        self._schedule_results.append((sid, output))

    def _agent_vision(self, name):
        ag = self.manager.get_agent(name)
        return _model_supports_vision(ag.get("provider"), ag.get("model"))

    # ------------------------------------------------------------------
    def _banner(self):
        keys = self.manager.settings.get("keys", {}) or {}
        live = sorted(k for k, v in keys.items() if v)
        n_agents = len(self.manager.get_agent_names())
        n_plugins = len(self.plugin_mgr.by_name)
        n_mcp = len(self.mcp_mgr.clients)
        n_sched = len(self.sched_store.all())

        if live:
            labels = [PROVIDER_META.get(p, {}).get("label", p.title())
                      for p in live]
            sub = "connected: " + " · ".join(labels)
        else:
            sub = "no API key — run /keys"

        print()
        print(tui.banner(VERSION, sub))
        print()

        # Compact status strip: counts, separated by a middot.
        sep = tui.fg(f"  {tui.G['sep']}  ", "border")
        strip = [
            tui.fg(f"{n_agents} agents", "text"),
            tui.fg(f"{len(live)} key{'s' if len(live) != 1 else ''}",
                   "ok" if live else "warn"),
            tui.fg(f"{n_plugins} plugins", "text"),
            tui.fg(f"{n_mcp} MCP", "text"),
            tui.fg(f"{n_sched} schedules", "text"),
        ]
        print("  " + sep.join(strip))
        self._show_agent_line()

        switched = getattr(self, "_agent_switched_from", None)
        if switched:
            print("  " + tui.warn(
                f"switched from {switched} — that provider has no key set"))

        if self._long_term_default:
            print("  " + tui.warn(tui.fg("long-term mode is ON for new tasks", "warn")))
        print()
        print(tui.rule("commands"))
        print(tui.kv([
            ("/help", tui.fg("browse all commands", "muted")),
            ("/menu", tui.fg("interactive picker (arrow-free, numbered)", "muted")),
            ("Tab", tui.fg("complete commands and agent names", "muted")),
            ("Ctrl+C", tui.fg("cancel running task", "muted")),
            ("Ctrl+D", tui.fg("exit", "muted")),
        ], indent=2))
        print()

    def _show_agent_line(self):
        if self.current_agent:
            ag = self.manager.get_agent(self.current_agent)
            atype = ag.get("type", "?")
            prov = ag.get("provider", "?")
            model = ag.get("model", "?")
            mr = ag.get("max_rounds") or self.manager.settings.get(
                "max_rounds", 40)
            vis = (" " + tui.fg("vision", "accent2")) if self._agent_vision(
                self.current_agent) else ""
            print("  " + tui.fg(tui.G["arrow"], "border") + " "
                  + tui.bold(tui.fg(self.current_agent, "text"))
                  + tui.fg(f"  [{atype}, {mr} rounds]", "muted")
                  + tui.fg(f"  {prov}/{model}", "muted")
                  + vis)
        else:
            print("  " + tui.warn(tui.fg(
                "no agent selected — use /agent or /menu", "warn")))

    def run(self):
        if not self.manager.settings.get("terminal_first_launch_done"):
            first_launch_wizard(self.manager)

        self._install_readline()

        if self.manager.settings.get("scheduler_enabled", True):
            self.scheduler = TerminalScheduler(
                self.sched_store, self.manager, self,
                on_fire=self._on_schedule_fire, tick_seconds=30)
            self.scheduler.start()

        self._banner()
        try:
            self._repl()
        finally:
            self._on_exit()
        return 0

    # ------------------------------------------------------------------
    def _install_readline(self):
        """Tab-completion for commands + agent names, and persistent history."""
        def _candidates(prefix: str):
            out = []
            try:
                import readline
                buf = readline.get_line_buffer()
            except Exception:
                buf = prefix
            first = buf.split(" ", 1)[0].lower() if buf else ""
            # After "/agent " (or an alias) complete agent names.
            if " " in buf and tui.resolve(first) == "/agent":
                try:
                    out.extend(self.manager.get_agent_names())
                except Exception:
                    pass
            return out

        hist = os.path.join(
            os.path.expanduser("~"), ".ai_agents_2027", "terminal_history")
        self._readline_ready = tui.install_readline(hist, completer_fn=_candidates)

    def _prompt(self) -> str:
        """Contextual prompt: agent name plus mode badges."""
        glyph = tui.fg(tui.G["prompt"], "accent")
        if not self.current_agent:
            return f"{tui.fg(tui.G['arrow'], 'warn')} {glyph} "
        name = self.current_agent
        if tui.dwidth(name) > 22:
            name = tui.truncate(name, 22)
        bits = [tui.fg(name, "text")]
        if self._long_term_default:
            bits.append(tui.fg("lt", "warn"))
        if self.show_thinking:
            bits.append(tui.fg("think", "accent2"))
        if self._is_running:
            bits.append(tui.fg("busy", "err"))
        sep = tui.fg(tui.G["sep"], "border")
        return sep.join(bits) + " " + glyph + " "

    def _repl(self):
        while True:
            while self._schedule_results:
                sid, out = self._schedule_results.pop(0)
                body = (str(out) or "(empty)").splitlines()
                print()
                print(_turn(f"schedule {sid[:6]} completed", "ok"))
                for line in body[:6]:
                    print("   " + tui.fg(line, "text"))
                if len(body) > 6:
                    print(tui.muted(f"   … {len(body) - 6} more lines · /schedules › o"))

            self._drain_ui()
            while not self.confirm.requests.empty():
                self._process_confirm()

            try:
                line = input(self._prompt()).strip()
            except EOFError:
                print()
                print(tui.muted("   bye"))
                return
            except KeyboardInterrupt:
                print()
                print(tui.muted("   ^C — type /quit to exit"))
                continue

            if not line:
                continue

            if line.startswith("/"):
                if self._handle_command(line):
                    return
            else:
                self._run_task(line)
    def _handle_command(self, line):
        parts = line.split(maxsplit=2)
        cmd = parts[0].lower()
        rest = parts[1:]

        if cmd in ("/quit", "/exit", "/q"):
            print(dim("  bye"))
            return True
        if cmd in ("/help", "/h", "/?"):
            self._cmd_help(rest[0] if rest else "")
        elif cmd in ("/menu", "/m"):
            if self._cmd_menu():
                return True
        elif cmd in ("/setup", "/wizard", "/profile"):
            first_launch_wizard(self.manager)
        elif cmd in ("/agent", "/a"):
            self._cmd_agent(rest)
        elif cmd in ("/agents", "/ag"):
            self._cmd_agents()
        elif cmd in ("/keys", "/key", "/k"):
            self._cmd_keys()
        elif cmd in ("/settings", "/set", "/rounds"):
            if rest and rest[0] == "show":
                self._cmd_settings_show()
            else:
                self._cmd_settings()
        elif cmd in ("/schedules", "/sched"):
            self._cmd_schedules()
        elif cmd in ("/longterm", "/lt"):
            self._cmd_longterm(rest)
        elif cmd in ("/memory", "/mem"):
            self._cmd_memory(rest)
        elif cmd in ("/history", "/hist"):
            self._cmd_history()
        elif cmd in ("/sessions", "/ss"):
            self._cmd_sessions()
        elif cmd in ("/session", "/s"):
            self._cmd_session(rest)
        elif cmd in ("/tasks", "/t"):
            self._cmd_tasks()
        elif cmd == "/perf":
            self._cmd_perf()
        elif cmd == "/thinking":
            self._toggle_thinking(rest)
        elif cmd == "/clear":
            os.system("cls" if os.name == "nt" else "clear")
            self._banner()
        else:
            print()
            print(tui.err(f"unknown command: {cmd}"))
            near = tui.did_you_mean(cmd, tui.command_names() + tui.all_invocations())
            if near:
                print(tui.muted("  did you mean: ") + ", ".join(
                    tui.fg(n, "accent") for n in near))
            print(tui.muted("  /help lists everything · /menu picks interactively"))
            print()
        return False

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------
    def _cmd_sessions(self):
        sessions = self.manager.session_list()
        cur = self.manager.current_session()
        print()
        print(tui.rule("sessions"))
        if not sessions:
            print(tui.muted("  no sessions"))
        for i, ses in enumerate(sessions, 1):
            mark = "▸" if cur and ses.id == cur.id else " "
            title = ses.title
            n = len(ses.messages)
            prev = ses.preview()
            line = f" {mark} {i:>2}. {title:<28} {n:>3} msg"
            print(tui.fg(line, "accent" if mark == "▸" else "text"))
            if prev:
                print(tui.muted(f"        {prev}"))
        print(tui.muted("  /session switch <n> | new <name> | rename <name> | delete"))
        print()

    def _cmd_session(self, rest):
        if not rest:
            self._cmd_sessions()
            return
        sub = rest[0].lower()
        arg = " ".join(rest[1:]).strip()
        sessions = self.manager.session_list()
        cur = self.manager.current_session()

        def _pick(key):
            if not key:
                return cur
            if key.isdigit():
                i = int(key) - 1
                if 0 <= i < len(sessions):
                    return sessions[i]
                return None
            for ses in sessions:
                if ses.id == key or ses.title.lower() == key.lower():
                    return ses
            return None

        if sub in ("list", "ls"):
            self._cmd_sessions()

        elif sub == "new":
            ses = self.manager.new_session(title=arg)
            print(tui.ok(f"  ✓ new session: {ses.title}"))
            print(tui.muted(f"    id {ses.id}"))

        elif sub in ("switch", "use", "go"):
            ses = _pick(arg)
            if not ses:
                print(tui.err(f"  no such session: {arg}"))
                return
            self.manager.switch_session(ses.id)
            print(tui.ok(f"  ✓ switched to: {ses.title} "
                         f"({len(ses.messages)} msgs)"))

        elif sub == "rename":
            ses = cur
            if not ses:
                print(tui.err("  no active session"))
                return
            if not arg:
                print(tui.err("  usage: /session rename <new name>"))
                return
            self.manager.rename_session(ses.id, arg)
            print(tui.ok(f"  ✓ renamed to: {arg}"))

        elif sub in ("delete", "del", "rm"):
            ses = _pick(arg) if arg else cur
            if not ses:
                print(tui.err(f"  no such session: {arg}"))
                return
            if not self._confirm_delete_session(ses):
                print(tui.muted("  cancelled"))
                return
            self.manager.delete_session(ses.id)
            new_cur = self.manager.current_session()
            print(tui.ok(f"  ✓ deleted: {ses.title}"))
            if new_cur:
                print(tui.muted(f"    now on: {new_cur.title}"))

        elif sub in ("clear",):
            ses = cur
            if not ses:
                print(tui.err("  no active session"))
                return
            self.manager.sessions.clear(ses.id)
            if self.current_agent:
                self.manager.clear_memory(self.current_agent)
            print(tui.ok(f"  ✓ cleared: {ses.title}"))

        elif sub in ("show", "info"):
            ses = _pick(arg) if arg else cur
            if not ses:
                print(tui.err("  no such session"))
                return
            print()
            print(tui.rule(f"session: {ses.title}"))
            print(f"  id:      {ses.id}")
            print(f"  agent:   {ses.agent or '—'}")
            print(f"  created: {ses.created}")
            print(f"  updated: {ses.updated}")
            print(f"  messages: {len(ses.messages)}")
            for m in ses.messages[-12:]:
                who = "You" if m.get("role") == "user" else "Agent"
                txt = " ".join(str(m.get("content", "")).split())[:90]
                print(f"   {who:>5}: {txt}")
            print()

        else:
            print(tui.err(f"  unknown /session subcommand: {sub}"))
            print(tui.muted("  try: new, switch, rename, delete, clear, show, list"))

    def _confirm_delete_session(self, ses):
        try:
            ans = input(tui.fg(
                f"  Delete session \"{ses.title}\" ({len(ses.messages)} msgs)? [y/N] ",
                "warn")).strip().lower()
            return ans in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            return False

    # ------------------------------------------------------------------
    def _cmd_menu(self):
        """Numbered command palette; prompts for arguments when a command has them."""
        entries = []
        for cat in tui.CATEGORY_ORDER:
            for name in sorted(tui.COMMANDS):
                meta = tui.COMMANDS[name]
                if meta["cat"] != cat:
                    continue
                entries.append((name, meta["desc"]))
        idx = tui.ask_menu("Command palette", entries, prompt="run")
        if idx is None:
            return
        name = entries[idx][0]
        meta = tui.COMMANDS.get(name, {})
        args = (meta.get("args") or "").strip()

        if name in ("/quit", "/clear", "/menu", "/setup"):
            return bool(self._handle_command(name))

        if args:
            raw = _ask(f"{name} {args} ›").strip()
            if not raw:
                # bare invocation is still useful for list-style commands
                self._handle_command(name)
                return
            self._handle_command(f"{name} {raw}")
            return
        self._handle_command(name)

    def _cmd_help(self, term: str = ""):
        term = (term or "").strip().lstrip("/").lower()

        if term:
            hits = tui.fuzzy(term, tui.command_names(), limit=12)
            print()
            if not hits:
                print(tui.warn(f"no command matches “{term}”"))
                near = tui.did_you_mean(term, tui.command_names())
                if near:
                    print(tui.muted("  did you mean: ") + ", ".join(
                        tui.fg(n, "accent") for n in near))
                print()
                return
            print(tui.rule(f"help · {term}"))
            rows = [[tui.fg(n, "accent"),
                     tui.fg(tui.COMMANDS[n]["args"], "muted"),
                     tui.COMMANDS[n]["desc"]] for n in hits]
            print(tui.table(["command", "args", "description"], rows))
            print()
            return

        print()
        print(tui.rule("help"))
        for cat in tui.CATEGORY_ORDER:
            entries = [(n, m) for n, m in tui.COMMANDS.items()
                       if m["cat"] == cat]
            if not entries:
                continue
            entries.sort(key=lambda x: x[0])
            print()
            print("  " + tui.bold(tui.fg(cat, "accent2")))
            rows = []
            for name, meta in entries:
                alias = meta.get("alias") or []
                alias_s = tui.fg(", " + ", ".join(alias), "border") if alias else ""
                rows.append([
                    tui.fg(name, "accent") + alias_s,
                    tui.fg(meta["args"], "muted"),
                    meta["desc"],
                ])
            print(tui.table(["command", "args", "description"], rows))

        print()
        print(tui.rule("navigation"))
        print(tui.kv([
            ("anything else", "is sent straight to the current agent"),
            ("/help <term>", "filter commands, e.g. /help sched"),
            ("/menu", "numbered picker for every command"),
            ("Tab", "complete a command or agent name"),
            ("↑ / ↓", "scroll through input history"),
            ("Ctrl+C", "cancel the running task"),
            ("Ctrl+D", "exit"),
        ], indent=2))
        print()

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Agent helpers
    # ------------------------------------------------------------------
    def _switch_agent(self, name):
        """Make `name` the active agent, persist the choice, confirm it."""
        self.current_agent = name
        self._save_last_agent(name)
        print()
        print(tui.ok(f"active agent → {tui.bold(tui.fg(name, 'accent'))}"))

    def _agents_table(self, names, numbered=True):
        """Shared agent table used by /agent and /agents."""
        s = self.manager.settings
        rows = []
        for i, n in enumerate(names, 1):
            ag = self.manager.get_agent(n) or {}
            atype = (ag.get("type") or "?").strip()
            mr = ag.get("max_rounds") or s.get("max_rounds", 40)
            desc = (ag.get("description") or "").strip()

            model = ""
            if atype in ("llm", "agentic"):
                model = f"{ag.get('provider', '?')}/{ag.get('model', '?')}"
            elif ag.get("command"):
                cmd = ag["command"]
                if isinstance(cmd, list):
                    cmd = " ".join(str(c) for c in cmd)
                model = str(cmd)

            active = n == self.current_agent
            if active:
                name_cell = (tui.fg(tui.G["arrow"], "ok") + " "
                             + tui.bold(tui.fg(n, "text")))
            else:
                name_cell = "  " + tui.fg(n, "text")
            if self._agent_vision(n):
                name_cell += " " + tui.fg("👁", "accent2")

            cells = []
            if numbered:
                cells.append(tui.fg(f"{i:>2}", "muted"))
            cells += [
                name_cell,
                tui.fg(atype, "info"),
                tui.muted(str(mr)),
                tui.muted(_ellipsis(model, 26)) if model else tui.muted("—"),
                tui.fg(_ellipsis(desc, 34), "muted"),
            ]
            rows.append(cells)

        heads = (["#"] if numbered else []) + [
            "agent", "type", "rounds", "model / command", "description"]
        return tui.table(heads, rows, aligns=["right"] + ["left"] * 5)
    def _cmd_agent(self, rest):
        names = self.manager.get_agent_names()
        if rest and rest[0]:
            target = " ".join(rest).strip()
            if target in self.manager.agents:
                self._switch_agent(target)
                return
            if target.isdigit():
                idx = int(target) - 1
                if 0 <= idx < len(names):
                    self._switch_agent(names[idx])
                    return
            print()
            print(tui.err(f"no agent: {target}"))
            near = tui.fuzzy(target, names, limit=3)
            if near:
                print(tui.muted("   did you mean: ")
                      + ", ".join(tui.fg(n, "accent") for n in near))
            print()
            return

        if not names:
            print(tui.warn("no agents defined — add one with /agents"))
            return

        print()
        print(_head("agents", "select with a number, or type to filter"))
        print(self._agents_table(names, numbered=True))
        print()
        choice = tui.ask_menu("Switch agent", names, prompt="pick")
        if choice is None:
            print(tui.muted("   cancelled"))
            return
        self._switch_agent(names[choice])

    def _cmd_agents(self):
        while True:
            names = self.manager.get_agent_names()
            print()
            print(_head("agent manager",
                        f"{len(names)} defined · active: {self.current_agent or 'none'}"))
            if not names:
                print(tui.muted("   nothing here yet — press [a] to create one"))
            else:
                print(self._agents_table(names))
            print()
            print(_footer([("a", "add"), ("e", "edit"), ("d", "delete"),
                           ("Enter", "back")]))

            ans = _ask("action ›").strip().lower()
            if not ans:
                return
            if ans == "a":
                self._agent_add_wizard()
                continue
            if ans not in ("e", "d"):
                print(tui.warn("unknown action"))
                continue
            if not names:
                print(tui.warn("no agents to " + ("edit" if ans == "e" else "delete")))
                continue

            pick = tui.ask_menu(
                "Edit agent" if ans == "e" else "Delete agent",
                [(n, _ellipsis((self.manager.get_agent(n) or {}).get("description"), 40))
                 for n in names], prompt="pick")
            if pick is None:
                continue
            name = names[pick]

            if ans == "e":
                self._agent_edit_wizard(name)
                continue

            print()
            print(tui.warn(f"delete “{tui.bold(tui.fg(name, 'text'))}”?"))
            c = _ask("confirm [y/N] ›").strip().lower()
            if c == "y":
                self.manager.agents.pop(name, None)
                self.manager.save_agents()
                if self.current_agent == name:
                    self.current_agent = self._load_last_agent()
                print(tui.ok(f"deleted {name}"))
            else:
                print(tui.muted("   kept"))

    def _agent_add_wizard(self):
        print()
        print(_head("new agent", "Enter accepts defaults · Esc-free, type q to cancel"))

        name = _ask("name ›").strip()
        if not name or name.lower() == "q":
            print(tui.muted("   cancelled"))
            return
        if name in self.manager.agents:
            print(tui.err(f"“{name}” already exists"))
            return

        types = ["shell", "python", "desktop", "launcher", "llm", "agentic"]
        hints = ["run a shell command", "run python, result = f(input)",
                 "click / type / keypress", "open an app or url",
                 "chat with an LLM", "LLM + tools (plans and executes)"]
        idx = tui.ask_menu("Agent type",
                           [(t, hints[i]) for i, t in enumerate(types)],
                           prompt="type")
        if idx is None:
            print(tui.muted("   cancelled"))
            return
        atype = types[idx]

        desc = _ask("description ›").strip()
        data = {"type": atype, "description": desc, "command": ""}

        if atype in ("llm", "agentic"):
            providers = list(PROVIDER_META.keys())
            pidx = tui.ask_menu(
                "Provider",
                [(p, PROVIDER_META[p]["label"]) for p in providers],
                prompt="provider")
            provider = providers[pidx] if pidx is not None else \
                ("deepseek" if "deepseek" in providers else providers[0])
            data["provider"] = provider

            meta = PROVIDER_META[provider]
            print()
            print(tui.kv([
                ("suggested", tui.muted(", ".join(meta["models"][:4]))),
                ("vision", tui.muted(", ".join(meta.get("vision_models", [])[:3])
                                     or "none")),
            ], indent=3))
            model = _ask(f"model [{meta['default_model']}] ›").strip()
            data["model"] = model or meta["default_model"]

            sp = _ask("system prompt (Enter for default) ›").strip()
            data["system_prompt"] = sp or "You are a helpful assistant."

            mr = _ask("max rounds (Enter for global default) ›").strip()
            if mr.isdigit():
                data["max_rounds"] = int(mr)
        else:
            print(tui.muted("   placeholders: {name} {input}"))
            data["command"] = _ask("command ›").strip()

        self.manager.agents[name] = data
        self.manager.save_agents()
        print()
        print(tui.ok(f"created “{name}” ")
              + tui.muted(f"[{atype}]"))

    def _agent_edit_wizard(self, name):
        ag = self.manager.get_agent(name)
        if not ag:
            return
        print()
        print(_head(f"edit · {name}", "Enter keeps the current value"))
        atype = ag.get("type", "shell")

        new_desc = _ask(f"description [{_ellipsis(ag.get('description', ''), 40)}] ›").strip()
        if new_desc:
            ag["description"] = new_desc

        if atype in ("llm", "agentic"):
            p = ag.get("provider", "openai")
            providers = list(PROVIDER_META.keys())
            pidx = tui.ask_menu(
                "Provider",
                [(x, PROVIDER_META[x]["label"] + ("  ← current" if x == p else ""))
                 for x in providers], prompt=f"provider [{p}] · q = keep")
            if pidx is not None:
                ag["provider"] = providers[pidx]
                p = providers[pidx]

            meta = PROVIDER_META.get(p, {})
            m = ag.get("model", "")
            new_m = _ask(f"model [{m}] ›").strip()
            if new_m:
                ag["model"] = new_m
            elif meta.get("default_model") and not m:
                ag["model"] = meta["default_model"]

            sp = ag.get("system_prompt", "") or ""
            print()
            print(tui.rule(f"system prompt · {len(sp)} chars", role="border"))
            for line in sp.splitlines()[:4]:
                print(tui.muted("   " + _ellipsis(line, 66)))
            new_sp = _ask("new prompt (\\n for newline, Enter keeps) ›").strip()
            if new_sp:
                ag["system_prompt"] = new_sp.replace("\\n", "\n")

            mr = ag.get("max_rounds", "")
            new_mr = _ask(f"max rounds [{mr or 'global'}] ›").strip()
            if new_mr.isdigit():
                ag["max_rounds"] = int(new_mr)
        else:
            cmd = ag.get("command", "")
            if isinstance(cmd, list):
                cmd = json.dumps(cmd)
            new_cmd = _ask(f"command [{_ellipsis(cmd, 50)}] ›").strip()
            if new_cmd:
                ag["command"] = new_cmd

        self.manager.save_agents()
        print()
        print(tui.ok(f"saved “{name}”"))
    def _cmd_keys(self):
        providers = list(PROVIDER_META.keys())
        while True:
            keys = self.manager.settings.get("keys", {})
            auto_env = bool(self.manager.settings.get("auto_env", True))
            rows = []
            live = 0
            for i, p in enumerate(providers, 1):
                meta = PROVIDER_META[p]
                stored = bool(keys.get(p))
                env_set = auto_env and bool(os.getenv(meta["key_env"], ""))
                if stored:
                    state = tui.fg("ready", "ok"); src = "stored"
                elif env_set:
                    state = tui.fg("ready", "ok"); src = "env"
                else:
                    state = tui.fg("missing", "warn"); src = "—"
                if stored or env_set:
                    live += 1
                rows.append([
                    tui.fg(f"{i:>2}", "muted"),
                    tui.fg(meta["label"], "text"),
                    state,
                    tui.muted(src),
                    tui.muted(meta["key_env"]),
                ])

            print()
            print(_head("providers", f"{live} of {len(providers)} ready · "
                                              "keys are stored locally"))
            print(tui.table(["#", "provider", "status", "source", "environment variable"],
                            rows, aligns=["right", "left", "left", "left", "left"]))
            print()
            print(_footer([("0", "back")],
                          note="pick a provider number to set, replace, test or "
                               "delete its key"))

            ans = _ask("provider # ›").strip()
            if ans == "0" or not ans:
                return
            if not (ans.isdigit() and 1 <= int(ans) <= len(providers)):
                print(tui.warn("not a provider number"))
                continue

            p = providers[int(ans) - 1]
            meta = PROVIDER_META[p]
            existing = keys.get(p, "")
            shown = ((existing[:4] + "…" + existing[-4:])
                     if len(existing) > 10 else (existing or "(empty)"))
            print()
            print(tui.rule(meta["label"]))
            print(tui.kv([
                ("stored key", tui.fg(shown, "muted")),
                ("env var", tui.muted(
                    f"{meta['key_env']} "
                    f"({'set' if os.getenv(meta['key_env']) else 'unset'})")),
                ("options", tui.muted("new key · '-' delete · 't' test · Enter keep")),
            ], indent=3))
            val = _ask("›").strip()
            if val == "-":
                keys.pop(p, None)
                self.manager.settings["keys"] = keys
                self.manager.save_settings()
                print(tui.warn(f"deleted key for {p}"))
            elif val.lower() == "t":
                self._test_provider_key(p)
            elif val:
                keys[p] = val
                self.manager.settings["keys"] = keys
                self.manager.save_settings()
                print(tui.ok(f"saved key for {p}"))
            else:
                print(tui.muted("   unchanged"))

    def _test_provider_key(self, provider):
        key = self.manager.settings.get("keys", {}).get(provider, "")
        if not key and self.manager.settings.get("auto_env", True):
            key = os.getenv(PROVIDER_META[provider]["key_env"], "")
        if not key:
            print(red("  no key available to test"))
            return
        model = PROVIDER_META[provider]["default_model"]
        custom = _safe_input(
            dim(f"  test model [{model}]: "), "").strip()
        if custom:
            model = custom
        print(dim("  testing…"))
        ok, msg = core._test_key(provider, key, model)
        if ok:
            print(green(f"  {msg}"))
        else:
            print(red(f"  {msg}"))

    # ------------------------------------------------------------------
    _SETTINGS = [
        ("max_rounds", "Max agentic rounds", "int", 5, 500),
        ("long_term_max_rounds", "Long-term max rounds", "int", 20, 2000),
        ("long_term_watchdog_seconds", "Long-term watchdog (s)", "int", 60, 86400),
        ("watchdog_seconds", "Default watchdog (s)", "int", 30, 86400),
        ("max_retries", "Max retries per step", "int", 0, 10),
        ("memory_enabled", "Memory enabled", "bool", None, None),
        ("strict_mode", "Strict mode (no Skip)", "bool", None, None),
        ("supervisor_enabled", "Supervisor (verify before done)", "bool", None, None),
        ("dry_run", "Dry run (no execution)", "bool", None, None),
        ("auto_confirm", "Auto-confirm tools", "bool", None, None),
        ("sandbox_shell", "Sandbox shell (bwrap)", "bool", None, None),
        ("scheduler_enabled", "Scheduler enabled", "bool", None, None),
        ("auto_env", "Read keys from environment", "bool", None, None),
        ("terminal_show_thinking", "Show reasoning (terminal)", "bool", None, None),
    ]

    def _cmd_settings_show(self):
        s = self.manager.settings
        rows = []
        for key, label, kind, _mn, _mx in self._SETTINGS:
            v = s.get(key, False if kind == "bool" else 0)
            if kind == "bool":
                state = (tui.fg("on", "ok") if v else tui.fg("off", "muted"))
            else:
                state = tui.fg(str(v), "text")
            rows.append([tui.fg(label, "muted"), state])
        if self._long_term_default:
            rows.append([tui.fg("long-term mode", "muted"), tui.fg("on", "warn")])
        print()
        print(_head("settings"))
        print(tui.table(["setting", "value"], rows, aligns=["left", "left"]))
        print()

    def _cmd_settings(self):
        while True:
            s = self.manager.settings
            rows = []
            for i, (key, label, kind, _mn, _mx) in enumerate(self._SETTINGS, 1):
                v = s.get(key, False if kind == "bool" else 0)
                if kind == "bool":
                    state = (tui.fg("● on", "ok") if v
                             else tui.fg("○ off", "muted"))
                else:
                    state = tui.fg(str(v), "text")
                rows.append([tui.fg(f"{i:>2}", "muted"),
                             tui.fg(label, "text"), state])

            print()
            print(_head("settings", "toggles flip instantly · numbers prompt for a value"))
            print(tui.table(["#", "setting", "value"], rows,
                            aligns=["right", "left", "left"]))
            print()
            print(_footer([("0", "save & exit")]))

            ans = _ask("edit # ›").strip()
            if ans == "0" or not ans:
                break
            if not (ans.isdigit() and 1 <= int(ans) <= len(self._SETTINGS)):
                print(tui.warn("not a setting number"))
                continue

            key, label, kind, mn, mx = self._SETTINGS[int(ans) - 1]
            if kind == "bool":
                s[key] = not bool(s.get(key, False))
                print(tui.ok(f"{label} → {'on' if s[key] else 'off'}"))
            else:
                cur = s.get(key, mn or 0)
                new = _ask(f"{label} [{cur}] ›").strip()
                if not new:
                    continue
                try:
                    v = int(new)
                    if mn is not None and v < mn:
                        v = mn
                    if mx is not None and v > mx:
                        v = mx
                    s[key] = v
                    note = "" if str(v) == new.strip() else f" (clamped to {mn}–{mx})"
                    print(tui.ok(f"{label} → {v}{note}"))
                except ValueError:
                    print(tui.err("not a number"))

        self.manager.save_settings()
        self.confirm.auto_yes = bool(
            self.manager.settings.get("auto_confirm", False))
        self.show_thinking = bool(
            self.manager.settings.get("terminal_show_thinking", False))
        self._watchdog = int(
            self.manager.settings.get("watchdog_seconds", 600))
        print()
        print(tui.ok("settings saved"))

    def _cmd_longterm(self, rest):
        if rest and rest[0].lower() in ("on", "off"):
            self._long_term_default = rest[0].lower() == "on"
        else:
            self._long_term_default = not self._long_term_default
        self.manager.settings["terminal_long_term_default"] = \
            self._long_term_default
        self.manager.save_settings()
        state = (tui.fg("ON", "ok") if self._long_term_default
                 else tui.muted("OFF"))
        print(f"   {tui.muted('long-term mode')} → {state}")
        if self._long_term_default:
            print(tui.kv([
                ("rounds", tui.fg(str(self.manager.settings.get(
                    "long_term_max_rounds", 200)), "text")),
                ("watchdog", tui.fg(f"{self.manager.settings.get('long_term_watchdog_seconds', 3600)}s", "text")),
            ], indent=6))
    def _cmd_schedules(self):
        if not self.manager.settings.get("scheduler_enabled", True):
            print()
            print(tui.warn("scheduler is disabled — turn it on in /settings"))
            return

        STATUS_ROLE = {"done": "ok", "running": "warn",
                       "failed": "err", "pending": "muted"}

        while True:
            scheds = self.sched_store.all()
            rows = []
            for i, s in enumerate(scheds, 1):
                when = (s.get("run_at", "") or "").replace("T", " ")[:16]
                status = str(s.get("status", "?"))
                role = STATUS_ROLE.get(status, "muted")
                repeat = s.get("repeat", "none")
                if s.get("long_term"):
                    repeat += " +long"
                if not s.get("enabled", True):
                    status += " (off)"
                rows.append([
                    tui.fg(f"{i:>2}", "muted"),
                    tui.fg(s["id"][:6], "accent2"),
                    tui.muted(when or "—"),
                    tui.fg(_ellipsis(s.get("agent", "?"), 20), "text"),
                    tui.muted(repeat),
                    tui.fg(status, role),
                ])

            print()
            print(_head("schedules", f"{len(scheds)} defined"))
            if scheds:
                print(tui.table(["#", "id", "when", "agent", "repeat", "status"],
                                rows,
                                aligns=["right", "left", "left", "left",
                                        "left", "left"]))
            else:
                print(tui.muted("   nothing scheduled yet — press [a] to add one"))
            print()
            print(_footer([("a", "add"), ("e", "edit"), ("d", "delete"),
                           ("t", "toggle"), ("r", "run now"), ("o", "output"),
                           ("Enter", "back")]))

            ans = _ask("action ›").strip().lower()
            if not ans:
                return
            if ans == "a":
                self._schedule_add_wizard()
                continue
            if ans not in ("e", "d", "r", "t", "o"):
                print(tui.warn("unknown action"))
                continue
            if not scheds:
                print(tui.warn("nothing to do — no schedules"))
                continue

            pick = tui.ask_menu(
                {"e": "Edit schedule", "d": "Delete schedule",
                 "r": "Run now", "t": "Toggle enabled",
                 "o": "Show output"}[ans],
                [(f"{s['id'][:6]}", f"{_ellipsis(s.get('input', ''), 44)} · "
                                    f"{s.get('run_at', '')[:16]}") for s in scheds],
                prompt="pick")
            if pick is None:
                continue
            sid = scheds[pick]["id"]

            if ans == "e":
                self._schedule_edit_wizard(sid)
            elif ans == "d":
                print()
                print(tui.warn(f"delete schedule {tui.bold(sid[:6])}?"))
                if _ask("confirm [y/N] ›").strip().lower() == "y":
                    self.sched_store.remove(sid)
                    print(tui.ok("deleted"))
                else:
                    print(tui.muted("   kept"))
            elif ans == "r":
                if self.scheduler:
                    self.scheduler.run_now(sid)
                    print(tui.ok(f"fired {sid[:6]}"))
                else:
                    print(tui.warn("scheduler not running"))
            elif ans == "t":
                s = self.sched_store.get(sid)
                on = not s.get("enabled", True)
                self.sched_store.update(sid, enabled=on)
                print(tui.ok(f"{sid[:6]} → {'enabled' if on else 'disabled'}"))
            elif ans == "o":
                s = self.sched_store.get(sid)
                out = s.get("last_output", "") or "(empty)"
                print()
                print(_head(f"schedule {sid[:6]}", s.get("agent", "")))
                print(tui.kv([
                    ("when", tui.fg(s.get("run_at", "—"), "text")),
                    ("repeat", tui.fg(s.get("repeat", "none"), "text")),
                    ("status", tui.fg(s.get("status", "?"), "text")),
                    ("input", tui.muted(_ellipsis(s.get("input", ""), 60))),
                ], indent=3))
                print()
                print(tui.rule("last output"))
                for line in out.splitlines()[:20]:
                    print("   " + tui.fg(line, "text"))
                print()

    def _schedule_add_wizard(self):
        print()
        print(bold("  + New Schedule"))
        names = self.manager.get_agent_names()
        if not names:
            print(red("  no agents available"))
            return
        print(dim("  Agents: " + ", ".join(f"{i+1}={n}" for i, n in enumerate(names))))
        a = _safe_input(dim("  Agent # [1]: "), "").strip()
        agent = (names[int(a) - 1]
                 if a.isdigit() and 1 <= int(a) <= len(names)
                 else names[0])

        print(dim("  Input (use \\n for newlines):"))
        inp = _safe_input(dim("  › "), "").strip().replace("\\n", "\n")
        if not inp:
            print(red("  cancelled — empty input"))
            return

        default_when = (datetime.now() + timedelta(minutes=5)).strftime(
            "%Y-%m-%d %H:%M")
        when_s = _safe_input(
            dim(f"  Run at [YYYY-MM-DD HH:MM, default {default_when}]: "),
            "").strip()
        if not when_s:
            run_at = datetime.now() + timedelta(minutes=5)
        else:
            try:
                run_at = datetime.strptime(when_s, "%Y-%m-%d %H:%M")
            except ValueError:
                print(red("  invalid time — use YYYY-MM-DD HH:MM"))
                return

        repeat = _safe_input(
            dim("  Repeat [none/hourly/daily/weekly, default none]: "),
            "").strip().lower() or "none"
        if repeat not in ("none", "hourly", "daily", "weekly"):
            repeat = "none"

        lt = _safe_input(
            dim("  Long-term task? [y/N]: "), "").strip().lower() == "y"

        self.sched_store.add(agent=agent, input_=inp, run_at=run_at,
                              repeat=repeat, long_term=lt)
        print(green(f"  ✓ Scheduled for "
                    f"{run_at.strftime('%Y-%m-%d %H:%M')}"
                    f"{' (' + repeat + ')' if repeat != 'none' else ''}"))

    def _schedule_edit_wizard(self, sid):
        s = self.sched_store.get(sid)
        if not s:
            return
        print()
        print(bold(f"  Edit Schedule {sid[:6]}"))
        print(dim("  Press Enter to keep current value."))

        names = self.manager.get_agent_names()
        print(dim(f"  current agent: {s['agent']}"))
        print(dim("  Agents: " + ", ".join(f"{i+1}={n}" for i, n in enumerate(names))))
        a = _safe_input(dim("  new agent # (Enter to keep): "), "").strip()
        agent = s["agent"]
        if a.isdigit() and 1 <= int(a) <= len(names):
            agent = names[int(a) - 1]

        cur_inp = s.get("input", "")
        print(dim(f"  current input: {cur_inp[:100]}"
                  f"{'…' if len(cur_inp) > 100 else ''}"))
        new_inp = _safe_input(
            dim("  new input (\\n for newlines, Enter to keep): "),
            "").strip().replace("\\n", "\n")
        input_ = new_inp or cur_inp

        cur_when = (s.get("run_at", "") or "").replace("T", " ")[:16]
        new_when = _safe_input(
            dim(f"  run at [{cur_when}]: "), "").strip()
        run_at_str = s.get("run_at", "")
        if new_when:
            try:
                dt = datetime.strptime(new_when, "%Y-%m-%d %H:%M")
                run_at_str = dt.isoformat(timespec="seconds")
            except ValueError:
                print(red("  invalid time — keeping current"))

        cur_rep = s.get("repeat", "none")
        new_rep = _safe_input(
            dim(f"  repeat [{cur_rep}] (none/hourly/daily/weekly): "),
            "").strip().lower()
        repeat = new_rep if new_rep in ("none", "hourly", "daily", "weekly") \
            else cur_rep

        cur_lt = bool(s.get("long_term", False))
        lt_ans = _safe_input(
            dim(f"  long-term [{'y' if cur_lt else 'n'}] (y/n, Enter to keep): "),
            "").strip().lower()
        if lt_ans == "y":
            long_term = True
        elif lt_ans == "n":
            long_term = False
        else:
            long_term = cur_lt

        self.sched_store.update(
            sid, agent=agent, input=input_, run_at=run_at_str,
            repeat=repeat, long_term=long_term)
        print(green(f"  ✓ Saved schedule {sid[:6]}"))

    # ------------------------------------------------------------------
    def _cmd_memory(self, rest):
        if not self.current_agent:
            print(tui.warn("no agent selected — use /agent to pick one"))
            return
        mem = self.manager.get_memory(self.current_agent)
        count = mem.count() if mem else 0
        print()
        print(tui.kv([("agent", tui.fg(self.current_agent, "text")),
                      ("messages", tui.fg(str(count), "text"))], indent=3))
        if rest and rest[0] == "clear":
            print()
            print(tui.warn(f"clear memory for {tui.bold(self.current_agent)}?"))
            ans = _ask("confirm [y/N] ›").strip().lower()
            if ans in ("y", "yes"):
                self.manager.clear_memory(self.current_agent)
                print(tui.ok("cleared"))
            else:
                print(tui.muted("   kept"))
        print()

    def _cmd_history(self):
        recent = list(self.manager.history.get_recent(20))
        print()
        print(_head("history", f"last {len(recent)} tasks"))
        if not recent:
            print(tui.muted("   no tasks run yet"))
            print()
            return
        rows = []
        for h in reversed(recent):
            ok = bool(h.get("success"))
            rows.append([
                tui.fg(tui.G["tick"] if ok else tui.G["cross"],
                       "ok" if ok else "err"),
                tui.fg(_ellipsis(h.get("agent", "?"), 18), "text"),
                tui.muted(_ago(h.get("ts", ""))),
                tui.muted(_ellipsis(h.get("command", ""), 50)),
            ])
        print(tui.table(["", "agent", "when", "command"], rows,
                        aligns=["left", "left", "left", "left"]))
        print()

    def _cmd_tasks(self):
        tasks = self.monitor.get_tasks()
        print()
        print(_head("tasks", f"{len(tasks)} this session"))
        if not tasks:
            print(tui.muted("   no tasks yet — type a prompt to run one"))
            print()
            return
        rows = []
        for t in tasks[-15:]:
            st = str(t.get("status", "?"))
            role = {"done": "ok", "running": "warn",
                    "error": "err", "failed": "err"}.get(st, "muted")
            dur = t.get("duration")
            rows.append([
                tui.fg(st, role),
                tui.fg(_ellipsis(t.get("agent", "?"), 18), "text"),
                tui.muted(_dur(dur * 1000) if dur else "…"),
                tui.muted(_ellipsis(t.get("input", ""), 48)),
            ])
        print(tui.table(["status", "agent", "time", "input"], rows,
                        aligns=["left", "left", "right", "left"]))
        print()

    def _cmd_perf(self):
        s = self.perf.summary()
        print()
        print(_head("performance"))
        print(tui.kv([
            ("llm calls", tui.fg(str(s["llm_calls"]), "text")),
            ("avg latency", tui.fg(_dur(s["llm_avg_ms"]), "text")),
            ("tokens in", tui.fg(f"{s['tokens_in']:,}", "text")),
            ("tokens out", tui.fg(f"{s['tokens_out']:,}", "text")),
        ], indent=3))
        if s["actions"]:
            print()
            print(tui.rule("tools"))
            rows = []
            for name, ok_rate, avg, total in sorted(s["actions"]):
                rate = ok_rate * 100
                role = "ok" if rate >= 90 else ("warn" if rate >= 60 else "err")
                rows.append([
                    tui.fg(_ellipsis(name, 24), "text"),
                    tui.muted(str(total)),
                    tui.fg(f"{rate:3.0f}%", role),
                    tui.muted(tui.bar(ok_rate, 1.0, width=12)),
                    tui.muted(_dur(avg)),
                ])
            print(tui.table(["tool", "runs", "ok", "", "avg"], rows,
                            aligns=["left", "right", "right", "left", "right"]))
        print()

    def _toggle_thinking(self, rest):
        if rest and rest[0] in ("on", "off"):
            self.show_thinking = rest[0] == "on"
        else:
            self.show_thinking = not self.show_thinking
        self.manager.settings["terminal_show_thinking"] = self.show_thinking
        self.manager.save_settings()
        state = tui.fg("on", "ok") if self.show_thinking else tui.muted("off")
        print(f"   {tui.muted('reasoning stream')} → {state}")
    def _run_task(self, inp):
        if not self.current_agent:
            print(tui.warn("no agent selected — use /agent to pick one"))
            return
        if self._is_running:
            print(tui.warn("busy — a task is already running (^C to cancel)"))
            return

        agent = self.manager.get_agent(self.current_agent)
        if agent.get("type") in ("llm", "agentic") and not inp:
            return

        while True:
            try:
                self.ui_events.get_nowait()
            except queue.Empty:
                break

        lt_tag = (tui.fg(" long-term ", "warn") if self._long_term_default else "")
        print()
        print(_turn("you", "info"))
        for line in (inp.splitlines() or [inp]):
            print("   " + tui.fg(line, "text"))
        print()
        print(_turn(self.current_agent + (" " + lt_tag if lt_tag else "")))

        profile_backup = None
        if agent.get("type") == "agentic":
            profile = self.manager.settings.get("device_profile")
            if profile:
                profile_backup = agent.get("system_prompt", "")
                profile_txt = ("\n\nUser device profile:\n"
                               + json.dumps(profile, indent=2, default=str))
                agent["system_prompt"] = (profile_backup or "") + profile_txt

        self._done = threading.Event()
        self._started = time.time()
        self._is_running = True
        self._task_long_term = self._long_term_default
        self._turn_streamed = ""
        self._turn_streamed_last = ""

        def cb(out):
            self.result_queue.put(out)
            self._done.set()

        try:
            self.manager.run_agent(self.current_agent, inp, cb,
                                   long_term=self._task_long_term)
            self._wait_for_task()
        finally:
            if profile_backup is not None:
                agent["system_prompt"] = profile_backup
            self._is_running = False

    def _wait_for_task(self):
        cancelled = False
        wd = (int(self.manager.settings.get("long_term_watchdog_seconds",
                                            3600))
              if self._task_long_term else self._watchdog)
        try:
            while not self._done.is_set():
                self._drain_ui()
                self._process_confirm()

                if time.time() - self._started > wd:
                    if not cancelled:
                        print(tui.warn("   ⏰ watchdog fired — cancelling task"))
                        self.manager.cancel_current()
                        self.confirm.cancel_all()
                        cancelled = True

                try:
                    self._done.wait(0.15)
                except KeyboardInterrupt:
                    print(tui.warn("\n   ■ cancelling…"))
                    self.manager.cancel_current()
                    self.confirm.cancel_all()
                    cancelled = True
        except Exception as e:
            print(tui.err(f"\n   error: {e}"))

        self._drain_ui()

        try:
            out = self.result_queue.get_nowait()
        except queue.Empty:
            out = "(no response)"

        secs = time.time() - self._started
        body = (out or "").strip() or "(no response)"
        # If reasoning stream already showed this exact text, don't repeat it.
        if (self.show_thinking and self._turn_streamed_last
                and body.strip() == self._turn_streamed_last.strip()):
            print()
            print(_turn(f"response · {_dur(secs * 1000)}"
                        + (" · cancelled" if cancelled else "")
                        + " · (streamed above)", "ok"))
            print()
            self._turn_streamed = ""
            self._turn_streamed_last = ""
            return
        print()
        print(_turn(f"response · {_dur(secs * 1000)}"
                    + (" · cancelled" if cancelled else ""), "ok"))
        for line in body.splitlines():
            print("   " + tui.fg(line, "text"))
        print()
        self._turn_streamed = ""
        self._turn_streamed_last = ""

    def _drain_ui(self):
        try:
            while True:
                kind, payload = self.ui_events.get_nowait()
                if kind == "phase":
                    print(tui.muted(f"   · {payload}"))
                elif kind == "stream":
                    if self.show_thinking:
                        text = str(payload).strip()
                        if text and text != self._turn_streamed_last:
                            self._turn_streamed += text + "\n"
                            self._turn_streamed_last = text
                            for line in text.splitlines():
                                print(tui.fg("   │ ", "border")
                                      + tui.fg(line, "accent2"))
                elif kind == "step":
                    i, total, desc, state = payload
                    mark = {"running": "▶", "ok": "✓",
                            "fail": "✕"}.get(state, "•")
                    label = (f"[{i}/{total}] {mark} {desc}" if i
                             else f"{mark} {desc}")
                    role = {"ok": "ok", "fail": "err"}.get(state, "muted")
                    print("   " + tui.fg(label, role))
        except queue.Empty:
            pass

    def _process_confirm(self):
        try:
            req = self.confirm.requests.get_nowait()
        except queue.Empty:
            return

        lines = [tui.fg(l, "text") for l in str(req["message"]).splitlines()]
        if req["kind"] == "choice":
            for i, o in enumerate(req["options"], 1):
                lines.append(tui.fg(f"{i}", "muted") + "  " + tui.fg(o, "text"))
        print()
        print(tui.panel(f"⚠ {req['title']}", lines, role="warn"))

        try:
            if req["kind"] == "yesno":
                ans = input(tui.muted("   proceed? [y/N] › ")).strip().lower()
                _pop_readline_history()
                req["result"]["value"] = ans in ("y", "yes")
            elif req["kind"] == "input":
                v = input(tui.muted("   › "))
                _pop_readline_history()
                req["result"]["value"] = v
            elif req["kind"] == "choice":
                opts = req["options"]
                while True:
                    ans = input(tui.muted(
                        f"   choice [1-{len(opts)}] › ")).strip()
                    if ans.isdigit() and 1 <= int(ans) <= len(opts):
                        _pop_readline_history()
                        req["result"]["value"] = opts[int(ans) - 1]
                        break
                    print(tui.err(f"   enter 1-{len(opts)}"))
        except (EOFError, KeyboardInterrupt):
            print(tui.warn("\n   interrupted — using safe default"))
            if req["kind"] == "choice":
                opts = req.get("options", [])
                req["result"]["value"] = opts[-1] if opts else None
            else:
                req["result"]["value"] = None

        req["event"].set()

    def _on_exit(self):
        try:
            if self.scheduler:
                self.scheduler.stop()
        except Exception:
            pass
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


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(
        description="TMEX Terminal — CLI companion to app.py")
    parser.add_argument("--agent", help="agent to start with")
    parser.add_argument("--input", help="run one task and exit")
    parser.add_argument("--long-term", action="store_true",
                        help="run with long-term mode (extended rounds)")
    parser.add_argument("--list-agents", action="store_true",
                        help="list available agents and exit")
    parser.add_argument("--list-keys", action="store_true",
                        help="show stored / env API key status and exit")
    parser.add_argument("--setup", action="store_true",
                        help="re-run the device profile wizard and exit")
    args = parser.parse_args()

    buddy = TerminalBuddy()

    if args.long_term:
        buddy._long_term_default = True

    if args.setup:
        first_launch_wizard(buddy.manager)
        return 0

    if args.list_agents:
        for n in buddy.manager.get_agent_names():
            ag = buddy.manager.get_agent(n)
            mr = ag.get("max_rounds") or buddy.manager.settings.get(
                "max_rounds", 40)
            vis = "👁" if buddy._agent_vision(n) else " "
            print(f"{vis} {n:32s} [{ag.get('type', '?'):8s}, {mr:3d} rounds] "
                  f"{ag.get('description', '')}")
        return 0

    if args.list_keys:
        keys = buddy.manager.settings.get("keys", {})
        auto_env = bool(buddy.manager.settings.get("auto_env", True))
        for p, meta in PROVIDER_META.items():
            stored = bool(keys.get(p))
            env_set = auto_env and bool(os.getenv(meta["key_env"], ""))
            if stored:
                src = "stored"
            elif env_set:
                src = "env"
            else:
                src = "missing"
            print(f"{meta['label']:14s} {src}")
        return 0

    if args.agent:
        if args.agent in buddy.manager.agents:
            buddy.current_agent = args.agent
        else:
            print(red(f"unknown agent: {args.agent}"))
            return 1

    if args.input:
        buddy._run_task(args.input)
        buddy._on_exit()
        return 0

    return buddy.run()


if __name__ == "__main__":
    sys.exit(main())