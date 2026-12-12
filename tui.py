#!/usr/bin/env python3
"""
tui.py — Text UI design system for TMEX Terminal
=====================================================
Zero-dependency rendering toolkit consumed by terminal.py.

  * Adaptive glyph set (unicode box-drawing <-> ASCII fallback)
  * Colour depth detection (truecolor / 256 / 16 / none) with NO_COLOR respect
  * Display-width maths (ANSI- and wide-glyph-aware) so borders never skew
  * Wordmark banner, titled panels, tables, key/value blocks, rules
  * Command registry + fuzzy matching + "did you mean" suggestions
  * readline glue: tab-completion, persistent history, sane keybindings
  * Arrow-key / numeric menu picker for navigable sub-screens

Nothing here imports app.py or terminal.py, so it stays cheap to import and
cannot create a circular dependency.
"""

from __future__ import annotations

import os
import re
import sys
import difflib
import shutil
import unicodedata

__all__ = [
    "Theme", "theme", "COLOR", "GLYPHS",
    "dwidth", "strip_ansi", "pad", "truncate", "fit",
    "fg", "bold", "dim", "italic", "underline",
    "ok", "warn", "err", "info", "accent", "muted",
    "hr", "rule", "banner", "panel", "table", "kv", "bullet",
    "wordmark", "statusline", "sparkline", "bar",
    "COMMANDS", "command_names", "fuzzy", "did_you_mean",
    "install_readline", "ask_menu", "supports_unicode",
]


# ---------------------------------------------------------------------------
# Environment / capability detection
# ---------------------------------------------------------------------------
def _stream_ok(stream) -> bool:
    try:
        return bool(stream.isatty())
    except Exception:
        return False


def _detect_color() -> bool:
    if os.getenv("NO_COLOR"):
        return False
    if os.getenv("FORCE_COLOR"):
        return True
    if os.getenv("TERM") == "dumb":
        return False
    return _stream_ok(sys.stdout)


COLOR = _detect_color()


def _detect_depth() -> int:
    """0 = none, 1 = 16 colour, 2 = 256 colour, 3 = truecolor."""
    if not COLOR:
        return 0
    if os.getenv("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return 3
    if "256" in os.getenv("TERM", ""):
        return 2
    return 1


DEPTH = _detect_depth()


def supports_unicode() -> bool:
    """Best-effort check that the terminal can render box-drawing glyphs."""
    if os.getenv("AI_TERM_ASCII"):
        return False
    if os.name == "nt":
        # Modern Windows Terminal handles it; legacy conhost does not.
        return bool(os.getenv("WT_SESSION"))
    enc = (getattr(sys.stdout, "encoding", "") or "").lower()
    if enc.replace("-", "").replace("_", "") in ("ascii", "ansix3.41968"):
        return False
    return True


UNICODE = supports_unicode()


# ---------------------------------------------------------------------------
# Glyph sets
# ---------------------------------------------------------------------------
if UNICODE:
    GLYPHS = {
        "tl": "╭", "tr": "╮", "bl": "╰", "br": "╯",
        "h": "─", "v": "│",
        "dtl": "┌", "dtr": "┐", "dbl": "└", "dbr": "┘",
        "lt": "├", "rt": "┤", "tt": "┬", "bt": "┴", "x": "┼",
        "dh": "═", "dv": "║",
        "arrow": "→", "bullet": "•", "ellipsis": "…",
        "check": "✓", "cross": "✗", "warn": "!", "info": "i",
        "prompt": "❯", "sep": "·", "block": "█", "dot": "·",
        "bar_full": "█", "bar_empty": "░",
    }
else:
    GLYPHS = {
        "tl": "+", "tr": "+", "bl": "+", "br": "+",
        "h": "-", "v": "|",
        "dtl": "+", "dtr": "+", "dbl": "+", "dbr": "+",
        "lt": "+", "rt": "+", "tt": "+", "bt": "+", "x": "+",
        "dh": "=", "dv": "|",
        "arrow": "->", "bullet": "*", "ellipsis": "...",
        "check": "v", "cross": "x", "warn": "!", "info": "i",
        "prompt": ">", "sep": "-", "block": "#", "dot": ".",
        "bar_full": "#", "bar_empty": "-",
    }

G = GLYPHS


# ---------------------------------------------------------------------------
# Display width (ANSI + wide glyph aware)
# ---------------------------------------------------------------------------
_ANSI_RE = re.compile(r"\033\[[0-9;]*[A-Za-z]")


def strip_ansi(s: str) -> str:
    return _ANSI_RE.sub("", str(s))


def dwidth(s: str) -> int:
    """Visible column count of a string, ignoring ANSI escapes."""
    total = 0
    for ch in strip_ansi(s):
        if unicodedata.combining(ch):
            continue
        ea = unicodedata.east_asian_width(ch)
        total += 2 if ea in ("W", "F") else 1
    return total


def pad(s: str, width: int, align: str = "left") -> str:
    """Pad to *display* width (ANSI-safe)."""
    gap = max(0, width - dwidth(s))
    if align == "right":
        return " " * gap + s
    if align == "center":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def truncate(s: str, width: int, ell: str = None) -> str:
    """Trim to display width, appending an ellipsis if trimmed."""
    ell = G["ellipsis"] if ell is None else ell
    if dwidth(s) <= width:
        return s
    out, used = "", 0
    limit = max(0, width - dwidth(ell))
    for ch in s:
        cw = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + cw > limit:
            break
        out += ch
        used += cw
    return out + ell


def fit(s: str, width: int) -> str:
    return pad(truncate(s, width), width)


def term_width(default: int = 80) -> int:
    try:
        return shutil.get_terminal_size((default, 24)).columns
    except Exception:
        return default


# ---------------------------------------------------------------------------
# Colour
# ---------------------------------------------------------------------------
# Named roles -> (truecolor RGB, 256 index, 16-colour code)
_PALETTE = {
    "accent":  ("#7aa2f7", 111, 36),   # soft blue
    "accent2": ("#bb9af7", 141, 35),   # violet
    "ok":      ("#9ece6a", 113, 32),   # green
    "warn":    ("#e0af68", 179, 33),   # amber
    "err":     ("#f7768e", 204, 31),   # red
    "info":    ("#7dcfff", 117, 36),   # cyan
    "muted":   ("#565f89", 60, 90),    # grey-blue
    "text":    ("#c0caf5", 189, 37),   # near-white
    "border":  ("#3b4261", 60, 90),    # dim border
    "border2": ("#545c7e", 61, 90),    # brighter border
}


class Theme:
    """Colour role lookup honouring detected depth."""

    def code(self, role: str) -> str:
        rgb, idx, basic = _PALETTE.get(role, _PALETTE["text"])
        if DEPTH >= 3:
            r, g, b = (int(rgb[i:i + 2], 16) for i in (1, 3, 5))
            return f"38;2;{r};{g};{b}"
        if DEPTH == 2:
            return f"38;5;{idx}"
        if DEPTH == 1:
            return str(basic)
        return ""

    def paint(self, text, role: str = "text") -> str:
        if not COLOR or not DEPTH:
            return str(text)
        return f"\033[{self.code(role)}m{text}\033[0m"


theme = Theme()


def fg(text, role: str = "text") -> str:
    return theme.paint(text, role)


def bold(s) -> str:
    if not COLOR:
        return str(s)
    return f"\033[1m{s}\033[0m"


def dim(s) -> str:
    if not COLOR:
        return str(s)
    return f"\033[2m{s}\033[0m"


def italic(s) -> str:
    if not COLOR:
        return str(s)
    return f"\033[3m{s}\033[0m"


def underline(s) -> str:
    if not COLOR:
        return str(s)
    return f"\033[4m{s}\033[0m"


# Semantic shorthands ------------------------------------------------------
def ok(msg) -> str:
    return f"{fg(G['check'], 'ok')} {msg}"


def warn(msg) -> str:
    return f"{fg(G['warn'], 'warn')} {msg}"


def err(msg) -> str:
    return f"{fg(G['cross'], 'err')} {msg}"


def info(msg) -> str:
    return f"{fg(G['info'], 'info')} {msg}"


def accent(msg) -> str:
    return fg(msg, "accent")


def muted(msg) -> str:
    return fg(msg, "muted")


# ---------------------------------------------------------------------------
# Rules and lines
# ---------------------------------------------------------------------------
def hr(width: int = None, char: str = None, role: str = "border") -> str:
    width = width or term_width()
    return fg((char or G["h"]) * width, role)


def rule(label: str = "", width: int = None, role: str = "border") -> str:
    """A horizontal rule with an optional inline, left-aligned label."""
    width = width or term_width()
    if not label:
        return hr(width, role=role)
    inner = f" {label} "
    pad_n = max(0, width - dwidth(inner))
    left = G["h"] * 2
    right = G["h"] * max(0, pad_n - 2)
    return (fg(left, role) + fg(inner, "muted") + fg(right, role))


# ---------------------------------------------------------------------------
# Wordmark banner
# ---------------------------------------------------------------------------
_WORDMARK = (
    ["▄▀█", "█", " ", "█▄▄", "█░█", "█▀▄", "█▀▄", "█▄█"],
    ["█▀█", "█", " ", "█▄█", "▀▀█", "█▄▀", "█▄▀", "░█░"],
)

_WORDMARK_ASCII = (
    ["  _   ___   ___ _   _ ___  ___   __",
     " /_\\ |_ _| | _ ) | | |   \\|   \\ / /",
     "/_/ \\_\\|_|  | _ \\ |_| | |) | |) / _ \\",
    ]
)


def wordmark() -> str:
    """Two-row block-letter 'AI BUDDY' wordmark."""
    if not UNICODE:
        return "\n".join(fg(l, "accent") for l in _WORDMARK_ASCII[0])
    row1 = " ".join(_WORDMARK[0])
    row2 = " ".join(_WORDMARK[1])
    return f"{fg(row1, 'accent')}\n{fg(row2, 'accent2')}"


# ---------------------------------------------------------------------------
# Banner
# ---------------------------------------------------------------------------
def banner(version: str = "", subtitle: str = "", width: int = None) -> str:
    """Full-width greeting banner with wordmark and tagline."""
    width = width or term_width()
    w = max(40, min(width - 2, 76))
    top = fg(G["tl"] + G["h"] * (w - 2) + G["tr"], "border")
    bot = fg(G["bl"] + G["h"] * (w - 2) + G["br"], "border")
    v = fg(f"v{version}", "muted") if version else ""
    title = bold(fg("TMEX Terminal", "text"))
    head = f" {title}  {v}" if v else f" {title}"

    lines = [top, fg(G['v'], 'border') + pad(head, w - 2) + fg(G['v'], 'border')]

    wm = wordmark().split("\n")
    for l in wm:
        lines.append(fg(G['v'], 'border') + " " + pad(l, w - 3) + fg(G['v'], 'border'))

    if subtitle:
        lines.append(fg(G['v'], 'border') + pad(" " + fg(subtitle, "muted"), w - 2)
                     + fg(G['v'], 'border'))
    lines.append(bot)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------
def panel(title: str = "", lines=None, width: int = None,
          role: str = "border", padding: int = 1) -> str:
    """Boxed panel with an optional title inset into the top border."""
    lines = [str(l) for l in (lines or [])]
    avail = (width or term_width()) - 2
    content_w = max([dwidth(l) for l in lines] + [0])
    inner = min(max(content_w + padding * 2, dwidth(title) + 6), avail)

    out = []
    if title:
        t = f" {fg(title, 'accent2')} "
        fill = inner - dwidth(t) - 1
        out.append(fg(G["tl"] + G["h"], role) + t
                   + fg(G["h"] * max(0, fill) + G["tr"], role))
    else:
        out.append(fg(G["tl"] + G["h"] * inner + G["tr"], role))

    for l in lines:
        body = " " * padding + fit(l, inner - padding * 2) + " " * padding
        out.append(fg(G["v"], role) + body + fg(G["v"], role))

    out.append(fg(G["bl"] + G["h"] * inner + G["br"], role))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Table
# ---------------------------------------------------------------------------
def table(headers, rows, aligns=None, width: int = None) -> str:
    """Aligned table with a light header rule and no outer border."""
    headers = [str(h) for h in (headers or [])]
    rows = [[str(c) for c in r] for r in (rows or [])]
    ncol = max([len(headers)] + [len(r) for r in rows] or [1])
    aligns = list(aligns or [])
    aligns += ["left"] * (ncol - len(aligns))

    headers += [""] * (ncol - len(headers))
    for r in rows:
        r += [""] * (ncol - len(r))

    widths = []
    for i in range(ncol):
        widths.append(max([dwidth(headers[i])] + [dwidth(r[i]) for r in rows]))

    # Shrink gracefully instead of wrapping off-screen.
    limit = (width or term_width()) - 2
    while sum(widths) + 2 * (ncol - 1) > limit and max(widths) > 6:
        widths[widths.index(max(widths))] -= 1

    def render_row(cells, colour=None):
        parts = []
        for i, c in enumerate(cells):
            txt = fit(c, widths[i]) if aligns[i] == "left" else pad(truncate(c, widths[i]), widths[i], aligns[i])
            parts.append(fg(txt, colour) if colour else txt)
        return "  " + "  ".join(parts).rstrip()

    out = [render_row(headers, "muted")]
    out.append("  " + fg("  ".join(G["h"] * w for w in widths), "border"))
    for r in rows:
        out.append(render_row(r))
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Key/value block
# ---------------------------------------------------------------------------
def kv(pairs, indent: int = 2, sep: str = None) -> str:
    """Two-column key/value listing with aligned values."""
    pairs = [(str(k), str(v)) for k, v in (pairs or [])]
    if not pairs:
        return ""
    kw = max(dwidth(k) for k, _ in pairs)
    sep = sep if sep is not None else G["sep"]
    out = []
    for k, v in pairs:
        out.append(" " * indent + muted(pad(k, kw)) + " " + fg(sep, "border")
                   + " " + v)
    return "\n".join(out)


def bullet(items, indent: int = 2, role: str = "accent") -> str:
    return "\n".join(" " * indent + fg(G["bullet"], role) + " " + str(i)
                     for i in (items or []))


# ---------------------------------------------------------------------------
# Status line / meters
# ---------------------------------------------------------------------------
def statusline(parts, width: int = None) -> str:
    """Single line of ' · '-joined segments, right-padded to full width."""
    width = width or term_width()
    body = f" {fg(G['sep'], 'border')} ".join(str(p) for p in (parts or []))
    return fg(G["v"], "border") + " " + body


def bar(value: float, total: float, width: int = 20,
        role: str = "ok") -> str:
    """Simple textual progress bar."""
    total = total or 1
    frac = max(0.0, min(1.0, value / total))
    filled = int(round(frac * width))
    return (fg(G["bar_full"] * filled, role)
            + fg(G["bar_empty"] * (width - filled), "border"))


def sparkline(values, width: int = 20) -> str:
    blocks = "▁▂▃▄▅▆▇█" if UNICODE else ".:-=+*#@"
    vals = [float(v) for v in (values or [])][-width:]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    out = ""
    for v in vals:
        idx = int((v - lo) / span * (len(blocks) - 1))
        out += blocks[max(0, min(len(blocks) - 1, idx))]
    return fg(out, "accent")


# ---------------------------------------------------------------------------
# Command registry  (single source of truth for help + completion)
# ---------------------------------------------------------------------------
# name -> dict(category, args, desc, aliases)
COMMANDS = {
    "/help":     dict(cat="Core",   args="[term]", desc="show help, optionally filtered by term",
                      alias=["/h", "/?"]),
    "/menu":     dict(cat="Core",   args="", desc="navigable command palette",
                      alias=["/m"]),
    "/clear":    dict(cat="Core",   args="", desc="clear the screen and redraw banner",
                      alias=["/cls"]),
    "/quit":     dict(cat="Core",   args="", desc="exit the terminal",
                      alias=["/exit", "/q"]),

    "/agent":    dict(cat="Agents", args="[n|name]", desc="list agents or switch to one",
                      alias=["/a"]),
    "/agents":   dict(cat="Agents", args="", desc="add / edit / delete agents",
                      alias=["/ag"]),
    "/thinking": dict(cat="Agents", args="[on|off]", desc="stream reasoning between steps",
                      alias=[]),
    "/longterm": dict(cat="Agents", args="[on|off]", desc="extended rounds + watchdog for new tasks",
                      alias=["/lt"]),

    "/keys":     dict(cat="Config", args="", desc="edit / test / delete API keys",
                      alias=["/key", "/k"]),
    "/settings": dict(cat="Config", args="[show]", desc="edit rounds, watchdogs, retries, toggles",
                      alias=["/set", "/rounds"]),
    "/setup":    dict(cat="Config", args="", desc="re-run the device profile wizard",
                      alias=["/wizard", "/profile"]),

    "/schedules": dict(cat="Tasks", args="", desc="add / edit / delete / run schedules",
                       alias=["/sched"]),
    "/tasks":    dict(cat="Tasks", args="", desc="running + recent tasks",
                      alias=["/t"]),
    "/history":  dict(cat="Tasks", args="", desc="recent task history",
                      alias=["/hist"]),
    "/sessions": dict(cat="Tasks", args="", desc="list conversation sessions",
                      alias=["/ss"]),
    "/session":  dict(cat="Tasks", args="[new|switch|rename|delete] [name|id]",
                      desc="manage conversation sessions", alias=["/s"]),
    "/memory":   dict(cat="Tasks", args="[clear]", desc="message count / clear memory",
                      alias=["/mem"]),
    "/perf":     dict(cat="Tasks", args="", desc="per-LLM and per-tool statistics",
                      alias=[]),
}

CATEGORY_ORDER = ["Core", "Agents", "Config", "Tasks"]

_ALIAS_MAP = {}
for _name, _meta in COMMANDS.items():
    _ALIAS_MAP[_name] = _name
    for _a in _meta.get("alias", []):
        _ALIAS_MAP[_a] = _name


def resolve(cmd: str) -> str:
    """Map an alias to its canonical command name."""
    return _ALIAS_MAP.get(cmd.lower(), cmd.lower())


def command_names() -> list:
    return sorted(COMMANDS.keys())


def all_invocations() -> list:
    return sorted(_ALIAS_MAP.keys())


def fuzzy(query: str, candidates=None, limit: int = 6) -> list:
    """Subsequence-then-difflib fuzzy match, best first."""
    candidates = list(candidates if candidates is not None else command_names())
    q = query.lower().strip()
    if not q:
        return candidates[:limit]

    scored, seen = [], set()
    for c in candidates:
        cl = c.lower()
        if q in cl:
            scored.append((0.0, c))          # substring: strongest
        else:
            # subsequence match keeps "/sch" -> "/schedules" working
            it, ok_sub = iter(cl), True
            for ch in q:
                if not any(ch == x for x in it):
                    ok_sub = False
                    break
            if ok_sub:
                scored.append((0.5, c))
            else:
                r = difflib.SequenceMatcher(None, q, cl).ratio()
                if r >= 0.55:
                    scored.append((1.0 - r, c))
    for _, c in sorted(scored):
        if c not in seen:
            seen.add(c)
    return [c for _, c in sorted(scored)][:limit]


def did_you_mean(word: str, candidates=None) -> list:
    candidates = list(candidates if candidates is not None else command_names())
    return difflib.get_close_matches(word.lower(), candidates, n=3, cutoff=0.6)


# ---------------------------------------------------------------------------
# readline integration
# ---------------------------------------------------------------------------
def install_readline(history_path: str = None, extra_words=None,
                     completer_fn=None) -> bool:
    """
    Configure readline: tab completion, persistent history, emacs bindings.

    ``completer_fn(prefix) -> list[str]`` may be supplied to inject dynamic
    candidates (agent names, schedule ids, ...). Returns True on success.
    """
    try:
        import readline
    except ImportError:
        return False

    # --- history ----------------------------------------------------
    if history_path:
        try:
            os.makedirs(os.path.dirname(history_path), exist_ok=True)
            if os.path.exists(history_path):
                readline.read_history_file(history_path)
            readline.set_history_length(1000)
            import atexit
            atexit.register(lambda: _safe_write_history(readline, history_path))
        except Exception:
            pass

    # --- completion -------------------------------------------------
    static = [c for c in all_invocations()]
    dynamic = list(extra_words or [])

    def _completions(text, state):
        buf = readline.get_line_buffer()
        begidx = readline.get_begidx()

        # Only complete the first token (the command) and known keywords.
        try:
            matches = []
            if completer_fn:
                try:
                    matches = list(completer_fn(text) or [])
                except Exception:
                    matches = []
            pool = list(dict.fromkeys(matches + static + dynamic))
            cands = [w for w in pool if w.startswith(text)]
            # If the user is mid-word and nothing matches, offer fuzzy hits.
            if not cands and text:
                cands = fuzzy(text, pool, limit=6)
            cands = sorted(dict.fromkeys(cands))
            return cands[state] if state < len(cands) else None
        except Exception:
            return None

    readline.set_completer(_completions)
    readline.set_completer_delims(" \t\n")

    # macOS ships libedit, which uses different binding syntax than GNU
    # readline. Pick the right dialect so we don't spew "bind: Invalid
    # command" to the user's terminal on every launch.
    is_libedit = "libedit" in (getattr(readline, "__doc__", "") or "")
    try:
        if is_libedit:
            readline.parse_and_bind("bind ^I rl_complete")
        else:
            readline.parse_and_bind("tab: complete")
    except Exception:
        pass

    if not is_libedit:
        for opt in ("set completion-ignore-case on",
                    "set bell-style none",
                    "set show-all-if-ambiguous on",
                    "set colored-stats on"):
            try:
                readline.parse_and_bind(opt)
            except Exception:
                pass
    else:
        # libedit equivalent of quiet bell + case-insensitive completion
        for opt in ("bind ^I rl_complete", "set bell-style none"):
            try:
                readline.parse_and_bind(opt)
            except Exception:
                pass
    return True


def _safe_write_history(readline, path):
    try:
        readline.write_history_file(path)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Navigable menu
# ---------------------------------------------------------------------------
def ask_menu(title: str, options, prompt: str = "select",
             allow_cancel: bool = True, input_fn=None) -> int | None:
    """
    Numbered menu with optional fuzzy filter. Returns a zero-based index or
    None when cancelled. ``options`` may be str or (label, description).
    """
    input_fn = input_fn or input
    norm = []
    for o in options:
        if isinstance(o, (tuple, list)):
            label, desc = (str(o[0]), str(o[1]) if len(o) > 1 else "")
        else:
            label, desc = str(o), ""
        norm.append((label, desc))

    def draw(filtered, query=""):
        lines = []
        for i, (label, desc) in enumerate(filtered, 1):
            num = fg(f"{i:>2}", "muted")
            lab = fg(label, "text")
            d = muted(f"  {desc}") if desc else ""
            lines.append(f" {num}  {lab}{d}")
        head = title if not query else f"{title}  {muted('/' + query)}"
        print()
        print(panel(head, lines))

    filtered = norm
    query = ""
    while True:
        draw(filtered, query)
        try:
            raw = input_fn(f" {fg(G['prompt'], 'accent')} {muted(prompt + ' (/filter, q=cancel): ')}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None

        if raw.lower() in ("q", "quit", "cancel") and allow_cancel:
            return None
        if not raw:
            continue
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(filtered):
                # Map back to the original option index
                return norm.index(filtered[idx])
            print(warn("no such option"))
            continue
        query = raw
        filtered = [o for o in norm
                    if query.lower() in o[0].lower()
                    or query.lower() in o[1].lower()]
        if not filtered:
            print(muted(f"   nothing matches “{query}” — filter cleared"))
            query = ""
            filtered = norm
