# TMEXIX

**AI automation for desktop and Termux** — one engine, four front-ends, and a
pluggable speech layer.

TMEX runs autonomous agents that can read and write files, run shell commands,
control the desktop, browse the web, and talk to seven LLM providers. The same
engine powers a full GUI, a compact chat sidebar, a terminal UI, and a
voice-first assistant.

```
appv2.py      Full desktop app        — the engine + complete GUI
app.py        Full desktop app        — the engine + complete GUI
buddy.py      Compact chat widget     — narrow sidebar, always handy
terminal.py   Terminal / CLI          — ASCII UI, works over SSH
bubbles.py    Voice assistant         — speak, it answers out loud
dock.py       Dock style assistant    — tyoe, it answers out
tui.py        Text UI design system   — shared by terminal.py
```

---
## Installation

```bash
git clone https://github.com/aycodewith-tech/TMEXIX.git
cd TMEXIX

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt   # or: pip install requests

# Optional extras
pip install aiohttp beautifulsoup4 playwright
playwright install chromium
```

## Quick start

```bash
pip install requests                # minimal; everything else is optional
python3 app.py                      # full GUI
python3 appv2.py                    # Version 2 full GUI
python3 buddy.py                    # compact chat
python3 terminal.py                 # terminal UI
python3 bubbles.py                  # voice assistant
python3 dock.py                     # Dock
```

Set a key in **⚙ Providers** (GUI) or export one:

```bash
export DEEPSEEK_API_KEY=sk-...
```

---

## What's new in this release

### New: `bubbles.py` — the voice front-end

A deliberately small, always-on-top window that talks. It contains **no agent
logic of its own**: providers, tools, plugins, MCP servers, memory and safety
gates are all imported from `app.py`, so it behaves exactly like the GUI and
Terminal builds.

**Four listening modes**, switchable from the UI:

| Mode | Behaviour |
|---|---|
| **Hold to talk** | Records while the big button is held; releases and transcribes. |
| **Tap to talk** | Tap to start, tap again to stop. |
| **Mic always on** | Continuously re-arms the mic, pausing while an agent runs, resuming when it finishes. |
| **Mic off** | Disabled — type instead. |

**Voice settings** (⚙) — pick from the system voices, then tune:

- **Voice** — searchable list of every installed voice (177 on a stock macOS).
- **Rate** — speaking speed in words per minute.
- **Pitch** and **Volume** — where the platform backend supports them.
- **Speak replies aloud** — read agent answers back to you.
- **Send transcription automatically** — skip the review step, or turn it off
  to fix a misheard word before sending.

Replies pass through a **speech sanitiser** before being spoken: fenced code
becomes "code block", markdown links keep their label and drop the URL, and
`*`/`#`/`_` markers are stripped, so the voice doesn't read punctuation aloud.

### Speech backends

TMEX probes the machine at startup and picks the best available option. It
degrades gracefully rather than crashing when something is missing.

**Text to speech** — `say` (macOS) → `termux-tts-speak` → `pyttsx3` → silent.
All speech runs through one serialised worker thread, because concurrent
synthesis processes clip each other; "Stop speaking" drains the queue cleanly
instead of killing a sentence mid-word.

**Speech to text** — `vosk` (offline) → `speech_recognition` (network) →
`termux-speech-to-text`.

| Backend | Needs | Key | Notes |
|---|---|---|---|
| **Vosk** *(default)* | `vosk` + `sounddevice` | none | Offline, ~40 MB model, no network, no per-request cost |
| `speech_recognition` | PyAudio | Google | Needs PortAudio headers; often unavailable |
| `termux-speech-to-text` | Termux:API | none | Android |

> **Why Vosk is preferred:** the network recogniser needs PyAudio, which has no
> prebuilt wheel on many systems, and Google's free endpoint sometimes returns
> `200` with an empty result set. Vosk runs locally, so it works offline and
> never sends audio off the machine.

Check what your machine supports:

```bash
python3 bubbles.py --doctor     # capability report
python3 bubbles.py --selftest   # no UI, no API calls
```

To place a Vosk model, use any of: `$TMEX_VOSK_MODEL`, `./models/`, `~/models/`.

### Safety note for voice

`bubbles.py` honours your `auto_confirm` setting, but when it is **on** the
status bar shows a red `⚠ auto-confirm ON — actions run without asking`. In a
hands-free UI a misheard word can trigger a destructive tool, so this is
surfaced rather than hidden.

---

## UI behaviour fixes

### First-click focus (GUI + Buddy)

On macOS, clicking a button in a backgrounded Tk window normally just raises
the window — the click is consumed and the button never fires. You had to
click the title bar first, then the button, which made both GUIs feel broken.

`install_click_focus_fix()` (in `app.py`, wired into both `app.py` and
`buddy.py`) intercepts that swallowed activation click and **replays it onto
the widget you actually hit**. It handles the cases a naive replay misses:

- **Walks up to the real control.** A click landing on a `ttk.Frame` or label
  background resolves to the button that contains it.
- **Steps out of internals.** ttk and `Text` children don't fire duplicate
  events on the way up.
- **Notebook tabs switch** on that first click, instead of being ignored.
- **Entries focus and park the cursor at the end** rather than doing nothing.

It uses `focus_displayof()` plus a toplevel `FocusIn`/`FocusOut` flag, because
neither signal is reliable on its own under Aqua.

### Terminal navigation

`terminal.py` gets a box banner, ASCII logo and status strip, plus:

| Input | Effect |
|---|---|
| `/help` | Browse all commands |
| `/menu` | Numbered picker (no arrow keys needed) |
| `Tab` | Complete commands |
| `/q` | Quit |

Agent auto-selection is **key-aware**: rather than dropping you into an API
error, it reports `switched from Claude — that provider has no key set` and
picks a provider you can actually use.

Seven providers, all reachable in both **auto** and **manual** key modes.

| Provider | Adapter | Default model | Key variable |
|---|---|---|---|
| OpenAI | `openai` | `gpt-4o-mini` | `OPENAI_API_KEY` |
| Anthropic | `anthropic` | `claude-sonnet-4-5` | `ANTHROPIC_API_KEY` |
| Google Gemini | `gemini` | `gemini-2.0-flash` | `GEMINI_API_KEY` |
| DeepSeek | `openai` | `deepseek-chat` | `DEEPSEEK_API_KEY` |
| Groq | `openai` | `llama-3.3-70b-versatile` | `GROQ_API_KEY` |
| OpenRouter | `openai` | `openai/gpt-4o-mini` | `OPENROUTER_API_KEY` |
| Mistral | `openai` | `mistral-small-latest` | `MISTRAL_API_KEY` |

**Key resolution**

- **Auto** (`auto_env: true`, the default) — an environment variable wins; if
  the variable is unset, the key saved in the Providers dialog is used.
- **Manual** (`auto_env: false`) — only the key saved in the dialog is used;
  environment variables are ignored.

Both modes were verified against all seven providers. A missing key produces a
clear message rather than an exception:

```
⚠ No API key for 'openai'. Open ⚙ Providers or export OPENAI_API_KEY.
```

---

## Architecture

```
        app.py  ── engine: agents, tools, providers, memory, gates
          │
   ┌──────┼────────┬──────────┬───────────┐
app.py    buddy.py  terminal.py  bubbles.py  tui.py
(GUI)     (chat)    (CLI)        (voice)     (text design)
```

Every front-end shares the same `AgentManager`, `TaskMonitor`,
`ConfirmationBroker`, `PluginManager` and `MCPManager`. Tool calls are gated by
a single capability table — `CAPABILITIES` in `app.py`, **45 tools** across
`read` / `write` / `exec` / `net` / `desktop` / `privileged` — and an unmapped
or unknown tool fails safe to `write`, so a new plugin cannot bypass the
confirmation gate by accident.

> **Security note.** `type_text`, `press_key`, `notify`, `search_files`,
> `list_windows` and `check_port` were previously *unmapped* and therefore
> silently classified `read`, letting desktop-control tools run with no
> confirmation. They are now mapped explicitly, and unknown tools no longer
> fall back to `read`.

## Tools

**45 built-in agent tools**, each mapped to a capability in `CAPABILITIES`
(`app.py`): file read/write/patch, `shell`, `search_files`, directory listing,
URL opening, app launching, screenshots and screen reading (`see_screen`,
`view_image`), mouse and keyboard control, clipboard, notifications, HTTP
requests, process listing and killing, port checks, waits, assertions
(`assert_file`, `assert_cmd`, `assert_http`, `assert_window`), web search and
fetch, browser automation, and multi-step waits.

The self-test asserts that every tool has a capability mapping and reports any
that don't:

```
[7] Capability table
  45 capabilities defined; 0 tools without capability mapping
```

## Testing

```bash
python3 app.py --selftest                                   # 17 sections
python3 app.py --headless --agent 'Auto-Pilot (Agentic)' \
                           --input 'reply with exactly: ALIVE'
python3 bubbles.py --doctor
python3 bubbles.py --selftest
python3 terminal.py --list-keys
```

Last verified run on macOS (Python 3.x, DeepSeek key stored, no other
providers configured):

| Check | Result |
|---|---|
| `app.py --selftest` | 17 sections, all pass |
| Capability table | 45 defined, **0 tools unmapped** |
| `app.py --headless` → "reply ALIVE" | `ALIVE` |
| `call_llm_tools` → DeepSeek, 12 max tokens | `READMEOK`, 0.59 s |
| `bubbles.py --doctor` | TTS `say`, 177 voices, STT `vosk` |
| `bubbles.py --selftest` | PASS — modes, sanitiser, backends |
| `terminal.py --list-keys` | DeepSeek `stored`, others `missing` |

Keep live API tests small (`max_tokens=12`) — they are there to prove the
provider path works end to end, not to exercise the model.

## Requirements

Python 3.9+. `requests` is the only mandatory dependency.

```bash
pip install requests
pip install vosk sounddevice SpeechRecognition    # voice input (offline)
pip install pyttsx3                               # voice output off-macOS
```

---
## For Vosk Voice models 
**download the file here and extract in the same folder**
https://drive.google.com/file/d/1QIwVrxywfi3QAJLTFEwzQE_PJ6ihQsVJ/view?usp=drive_link
----
## Troubleshooting

**Voice input says "no STT installed"** — run `python3 bubbles.py --doctor`.
Install `vosk` and `sounddevice`, and make sure a model directory exists.

**Speech recognition returns empty text** — you're on the network backend.
Switch to Vosk, which runs locally.

**Voice input works but commands mis-trigger** — a misheard word is being
auto-sent. Turn off *Send transcription automatically* in ⚙ and review the text
first.

**No voices listed** — non-macOS without `pyttsx3`. Install it, or expect silent
operation.

**Key not picked up** — check `auto_env`. In auto mode an environment variable
overrides the saved key; in manual mode only the saved key counts.
