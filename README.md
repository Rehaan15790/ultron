<p align="center">
  <img src="docs/banner.svg" alt="ULTRON: local voice assistant. Tier 2 does not exist." width="100%">
</p>

<p align="center">
  A voice-driven AI assistant with a command-center interface.<br>
  Speech in, speech out. Reasoning runs on a local model through Ollama, or on Claude or any OpenAI-compatible API;<br>
  speech runs on local Whisper, a cloud API, or the browser. Either way a tiered permission system gates what the assistant can touch.
</p>

<p align="center">
  <a href="#setup">Setup</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#engineering-decisions">Engineering decisions</a> ·
  <a href="#security">Security</a> ·
  <a href="#tests">Tests</a> ·
  <a href="#troubleshooting">Troubleshooting</a>
</p>

<p align="center">
  <a href="https://github.com/Rehaan15790/ultron/actions/workflows/tests.yml"><img alt="tests" src="https://github.com/Rehaan15790/ultron/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-ff1e3c?style=flat-square&labelColor=050507"></a>
  <img alt="LLM: Ollama, Claude or OpenAI-compatible" src="https://img.shields.io/badge/LLM-Ollama%20%7C%20Claude%20%7C%20OpenAI--compatible-ff1e3c?style=flat-square&labelColor=050507">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-ff1e3c?style=flat-square&labelColor=050507">
</p>

![The HUD at rest: core visualiser, host telemetry, neural feed, and the top rail with model, speech mode and motion chips](docs/hud-standby.png)

> [!NOTE]
> **The model is not trusted, and the architecture assumes that.** Every request passes through a host/origin check, a sanitizer, a deterministic router and a permission gate before anything executes, and every decision is written to an audit log.

## What it is

- **Voice both ways.** Speech-to-text runs on local `faster-whisper`, an OpenAI-compatible API, or the browser's Web Speech API. Replies are spoken by ElevenLabs, an OpenAI-compatible API, or the browser's built-in voice.
- **Pluggable reasoning ("Deep Core").** `ollama` (default, `qwen2.5:14b`), `anthropic` (default `claude-haiku-5-5`) or `openai` (any OpenAI-compatible endpoint: OpenAI, Groq, OpenRouter, LM Studio...). Replies stream to the HUD as they are generated.
- **Tiered tools.** Tier 0 (clock, telemetry) and Tier 1 (read-only, sandboxed project files). Tier 2, anything that writes or executes, does not exist.
- **Live telemetry.** CPU, memory, model and speech mode pushed over a websocket; latency measured per request.
- **Accessible.** Keyboard-operable, screen-reader announcements, reduced-motion support (WCAG 2.2 AA target).

## Setup

You need **Python 3.11 or newer** and **Chrome or Edge** (for browser voice input). Pick one path:

| | Cloud mode | Local mode |
| --- | --- | --- |
| Downloads | A few Python packages | Ollama + a ~9GB model + a Whisper model + CUDA wheels |
| Hardware | Any PC | A GPU with ~12GB VRAM recommended for `qwen2.5:14b` |
| Needs | An API key (Groq has a free tier) | Nothing online after setup |

All commands are run from the project folder. Windows commands come first; macOS/Linux alternatives are underneath.

### Cloud mode — no downloads

**1. Create a virtual environment and install the core packages**

```powershell
# Windows (PowerShell or cmd)
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

**2. Edit `.env`** (any text editor). Remove the `#` in front of one ready-made block and paste your key after the `=`. Use only one block.

Free tier with Groq (key from console.groq.com):

```
LLM_PROVIDER=openai
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=llama-3.3-70b-versatile
OPENAI_API_KEY=your-groq-key
STT_PROVIDER=browser
TTS_PROVIDER=browser
```

Or Claude (key from console.anthropic.com):

```
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=your-anthropic-key
STT_PROVIDER=browser
TTS_PROVIDER=browser
```

The Groq block in `.env.example` uses `STT_PROVIDER=openai` (Groq's Whisper) instead of `browser`; either works. With no `ANTHROPIC_API_KEY`, the Anthropic SDK also accepts a sign-in made with `ant auth login`.

**3. Start the server**

```
uvicorn src.server:app
```

**4. Open [http://localhost:8000](http://localhost:8000) in Chrome or Edge.** Use `localhost` or `127.0.0.1`; any other address gets `403 Forbidden` (see [Security](#security)). Press **Alt+M** and speak, or type a directive.

### Local mode — everything on your PC

**1. Install [Ollama](https://ollama.com) and pull the model**

```
ollama pull qwen2.5:14b
```

**2. Install the local packages** (`requirements-local.txt` includes `requirements.txt`)

```powershell
# Windows
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-local.txt
copy .env.example .env
```

```bash
# macOS / Linux
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-local.txt
cp .env.example .env
```

No NVIDIA GPU? Delete the two `nvidia-*` lines from `requirements-local.txt` before installing (they are ~1GB and useless without one) and set `STT_DEVICE=cpu` in `.env`.

**3. Optional: voice.** Put `ELEVENLABS_API_KEY` and `ULTRON_VOICE_ID` in `.env` for the custom voice. Without them the browser's built-in voice speaks. For nothing to leave the machine at all, set `TTS_PROVIDER=browser` (most system voices are local) or `none`.

**4. Start** with `uvicorn src.server:app` and open [http://localhost:8000](http://localhost:8000). The first reply can take minutes while Ollama loads the model; later ones are fast (see [Troubleshooting](#troubleshooting)).

<details>
<summary><strong>GPU notes</strong></summary>

<br>

- `STT_DEVICE=auto` (default) tries Whisper `distil-large-v3` on CUDA and falls back to `small.en` on CPU. `STT_DEVICE=cpu` keeps the GPU entirely for the LLM.
- `qwen2.5:14b` (~9GB, pinned by `OLLAMA_KEEP_ALIVE`) plus Whisper on CUDA plus the desktop can exceed a 12GB card. Nothing errors; requests just stall at 100% GPU. Use `STT_DEVICE=cpu` or a smaller `OLLAMA_MODEL`.
- If generation suddenly becomes glacial, check for orphaned model servers. Stopping `ollama.exe` does not always kill its children, and two resident copies oversubscribe the card:

```powershell
nvidia-smi --query-gpu=memory.used --format=csv,noheader
Get-Process llama-server | Stop-Process -Force
```

</details>

### Other ways to run

| Command | What it does |
| --- | --- |
| `uvicorn src.server:app --reload` | HUD, restarting on code changes |
| `python -m src.main` | Text-only CLI chat in the terminal (own session, streamed replies) |
| `pip install -e .` then `ultron` | Same CLI as a command that works from any folder |

`pip install -e .` installs no dependencies (`pyproject.toml` leaves them to the requirements files), so install a requirements file first. Only the **editable** install is supported: `.env`, the memory database, the audit log and the sandbox root are found relative to the package location (`PROJECT_ROOT` in `src/config.py`), so a normal `pip install .` would look for them inside `site-packages`.

<details>
<summary><strong>Where your data goes in each mode</strong></summary>

<br>

| Stage | Leaves this machine? | Who receives what |
| --- | --- | --- |
| `LLM_PROVIDER=ollama` | No | |
| `LLM_PROVIDER=anthropic` / `openai` | Yes | The provider receives the conversation (last 20 exchanges), the system prompt, and every fact stored with `remember:` |
| `STT_PROVIDER=local` | No | Audio is never written to disk |
| `STT_PROVIDER=openai` | Yes | The provider receives each recording |
| `STT_PROVIDER=browser` | Yes, in Chrome and Edge | They send the audio to their own speech service |
| `TTS_PROVIDER=elevenlabs` / `openai` | Yes | The provider receives the text of each spoken reply |
| `TTS_PROVIDER=browser` | Usually no | The browser's voices; some (e.g. Edge "Online" voices) are cloud voices |
| `TTS_PROVIDER=none` | No | Nothing is spoken |
| Commands (`read:`, `time`...) | Only if spoken | Tools never call the LLM; their output goes to a cloud TTS provider only if it is spoken (and under `TTS_MAX_CHARS`) |

Only `LLM_PROVIDER=ollama` + `STT_PROVIDER=local` + `TTS_PROVIDER=browser` or `none` keeps everything on one machine. If the ElevenLabs keys are set and `TTS_PROVIDER` is empty, reply text goes to ElevenLabs. API keys stay in `.env`, are redacted from the audit log, and are not returned by `/config`.

</details>

## Architecture

```mermaid
flowchart TD
    BROWSER["HUD in the browser"] --> GUARD
    GUARD{"<b>OriginGuard</b><br/>Host and Origin<br/>in ALLOWED_HOSTS?"}
    GUARD -->|no| F403["403 / ws close 1008"]
    GUARD -->|audio| STT["/transcribe<br/>faster-whisper or cloud API<br/><i>browser mode: Web Speech API, no upload</i>"]
    GUARD -->|"text: /chat, /chat/stream"| SAN
    STT -->|transcript| SAN

    SAN["<b>InputSanitizer</b><br/>NFKC normalize, strip control<br/>and bidi chars, length caps"]
    SAN --> MEM{"remember: / forget:?"}
    MEM -->|yes| STORE[("SQLite fact store")]
    MEM -->|no| ROUTER{"<b>ReflexRouter</b><br/>verb: argument or<br/>exact token match?"}

    ROUTER -->|"read: list: find:<br/>search: tree:<br/>help time cpu ram..."| GATE
    ROUTER -->|no match| CORE

    GATE{"<b>PermissionGate</b><br/>tier in ALLOWED_TIERS?"}
    GATE -->|denied| DENY["Refused"]
    GATE -->|allowed| TOOLS["<b>Tool registry</b><br/>Tier 0: clock, telemetry<br/>Tier 1: sandboxed reads"]

    CORE["<b>Deep Core provider</b><br/>ollama / anthropic / openai<br/>chat() or stream()"]
    STORE -.->|"fenced as inert data<br/>in the system message"| CORE

    TOOLS --> OUT["Reply<br/>JSON or SSE deltas + sentences"]
    CORE -->|ANSI stripped| OUT
    OUT --> TTS["TTS: ElevenLabs / OpenAI + pitch shift<br/><i>or browser speech, or none</i>"]
    OUT --> HUD["HUD feed"]
    TTS --> HUD

    GUARD -.-> AUDIT[("audit.jsonl<br/>no user text, secrets redacted")]
    GATE -.-> AUDIT
    CORE -.-> AUDIT
```

The important property: **the LLM is downstream of every security decision.** It cannot route, cannot select a tool, and cannot widen its own permissions.

<details>
<summary><strong>Module map</strong></summary>

<br>

| Module | Role |
| --- | --- |
| `src/server.py` | FastAPI app: HUD, `/chat`, `/chat/stream`, `/transcribe`, `/config`, `/stats`, `/ws` |
| `src/main.py` | The turn pipeline (`process_input`, `process_input_stream`), memory commands, capability block, CLI |
| `src/config.py` | Every setting, read from `.env` and validated |
| `src/security/origin_guard.py` | Host/Origin allowlist for HTTP and websockets |
| `src/security/sanitizer.py` | Input normalization; ANSI stripping for whole and streamed output |
| `src/security/audit.py` | Rotating JSONL audit trail with secret redaction |
| `src/core/router.py` | Exact-match and `verb:` command routing |
| `src/core/sessions.py`, `history.py` | Per-tab conversation (50 sessions, 1 h idle TTL, 20 exchanges each) with a per-session turn lock |
| `src/core/memory.py` | SQLite fact store, capped and fenced |
| `src/llm/` | Deep Core providers: Ollama, Anthropic, OpenAI-compatible |
| `src/tools/registry.py` | Tool registry and tier-based permission gate |
| `src/tools/fs_sandbox.py` | Path confinement and denylist for Tier 1 |
| `src/tools/p1_tools.py`, `tier1_tools.py` | Tier 0 and Tier 1 tools |
| `src/voice/stt.py`, `tts.py` | Speech-to-text and text-to-speech providers |
| `src/voice/audio_fx.py` | Pitch shifting via PyAV (libavfilter) |
| `static/index.html` | The HUD, one self-contained page |

</details>

### Streaming replies: `POST /chat/stream`

Same request body as `/chat` (`{"text": ..., "session_id": ...}`, text up to `MAX_RAW_LENGTH` characters, session id up to 64) and the same pipeline, but the reply arrives as Server-Sent Events (`text/event-stream`) while Deep Core is still generating. `/chat` returns one JSON object `{"response", "audio_url"}`. The HUD uses `/chat/stream` and falls back to `/chat` if the stream is unavailable. Events, in order:

| Event | Data | Meaning |
| --- | --- | --- |
| `delta` | `{"text": str}` | Next piece of the reply, already ANSI-stripped. Tool, memory and rejection replies arrive as a single `delta`. |
| `sentence` | `{"text": str}` | A complete sentence (trimmed), sent as soon as it ends, so the browser can start speaking (`speechSynthesis`) before the reply is finished. Only useful when `/config` reports `"tts": "browser"`. The last one may come just before `done`. |
| `error` | `{"message": str, "partial": bool}` | The Deep Core turn failed and was **rolled back**: the user turn is not in history. `partial` says some `delta`s had already been sent. The same message also follows as a final `delta`. |
| `done` | `{"response": str, "audio_url": str \| null}` | Always last. `response` is exactly the concatenation of every `delta`. `audio_url` is server-side TTS for the whole reply, produced as in `/chat` (null for browser/none TTS, over `TTS_MAX_CHARS`, or on TTS failure). |

Failure semantics: a failure before any output sends `error` (`partial: false`) and the same friendly text `/chat` would return. A failure after partial output keeps what was shown, appends `" [Deep Core link lost mid-reply. That answer was not saved.]"`, and saves nothing. A client that disconnects mid-stream also rolls the turn back. Requests on one session are serialized for the whole stream; other sessions are not blocked.

## The interface

A three-zone console: core visualiser, host telemetry, and a streaming feed. The top rail shows the active model, speech-in (STT) and speech-out (TTS) modes from `/config`, the tab's session id, uptime, and the **VOICE OUT** and **MOTION** toggles. The latency readout shows time to first text / total time for each reply, and while listening the particle field follows the real microphone level.

![A session in cloud mode: a cpu command, list: src, and a streamed Deep Core reply in the neural feed](docs/hud-session.png)

Commands such as `list:` and `cpu` never reach the model; they are answered by the tool layer directly.

![Listening: the SPEAK button in its recording state and the live transcript in the directive field](docs/hud-listening.png)

### Keyboard and accessibility

| Key / control | Action |
| --- | --- |
| **Alt+M** or **Ctrl+Space** | Start or stop voice input, from anywhere on the page (Alt+M also works on macOS, where it is Option+M) |
| **Escape** | Cancel the reply in flight and stop any speech |
| **Enter** | Send the directive |
| **VOICE OUT** | Speak replies or not (remembered per browser). Turning it off cancels the reply in flight and any speech; later replies get a replay button. Hidden when nothing can speak (`TTS_PROVIDER=none`). |
| **MOTION** | Turn animations off or on (remembered). Follows the OS "reduce motion" setting until you choose. |

The HUD targets **WCAG 2.2 AA**: a skip link, real form and button controls with visible focus, a polite `role="log"` feed plus polite/assertive live regions so screen readers hear status changes and each finished reply once (not every streamed piece), a still frame instead of animation under reduced motion, and forced-colors (high contrast) styles. All untrusted text is rendered with `textContent`, never `innerHTML`.

Recording (local/cloud STT) stops automatically about 1.5 s after you stop speaking, or after 30 s.

## Commands

Tier 0 is exact-match and instant. Tier 1 uses an explicit `verb: argument` grammar. Everything else goes to Deep Core.

| Command | Tier | Result |
| --- | --- | --- |
| `help` | 0 | The command list |
| `time` / `date` / `day` | 0 | Local clock |
| `status` / `system status` | 0 | Online check / CPU and memory summary |
| `cpu` / `ram` | 0 | Live CPU load / memory use |
| `list: src/voice` | 1 | Contents of a directory |
| `read: src/main.py` | 1 | A text file (max 100KB, first 300 lines) |
| `find: *.py` | 1 | File names matching a glob (no `*` means "contains") |
| `search: def process` | 1 | Case-insensitive text search inside project files |
| `tree:` | 1 | Directory layout, 3 levels deep |
| `remember: <fact>` | memory | Store a fact (max 300 chars, newest 40 kept) |
| `forget: <keyword>` | memory | Delete every fact containing the keyword literally; keyword must be at least 3 characters |

Lists and searches stop at 60 results.

## Configuration

Every setting lives in `src/config.py` and can be set in `.env` or as an environment variable (names and provider values are case-insensitive). Invalid values stop startup with a clear error. List settings take JSON, e.g. `ALLOWED_TIERS=[0]`.

<details>
<summary><strong>Deep Core (LLM)</strong></summary>

<br>

| Setting | Default | Meaning |
| --- | --- | --- |
| `LLM_PROVIDER` | `ollama` | `ollama`, `anthropic`, or `openai` (any OpenAI-compatible API) |
| `LLM_MODEL` | empty | Empty = provider default: `OLLAMA_MODEL`, `claude-haiku-5-5`, `gpt-4o-mini` |
| `LLM_BASE_URL` | empty | API address; empty = the provider's official endpoint (`OLLAMA_HOST` for Ollama) |
| `LLM_TIMEOUT` | `30.0` | Seconds for cloud LLM, STT and TTS requests |
| `LLM_MAX_TOKENS` | empty | Reply length cap; empty = `OLLAMA_NUM_PREDICT` |
| `ANTHROPIC_API_KEY` | empty | For `anthropic` |
| `OPENAI_API_KEY` | empty | Shared by every OpenAI-compatible service (LLM, STT, TTS) |
| `OLLAMA_HOST` | `http://localhost:11434` | Ollama server |
| `OLLAMA_MODEL` | `qwen2.5:14b` | Local model |
| `OLLAMA_TIMEOUT` | `180.0` | Seconds per reply read (warm-up has no limit) |
| `OLLAMA_KEEP_ALIVE` | `24h` | How long Ollama keeps the model loaded; needs a unit (`-1s` = forever) |
| `OLLAMA_NUM_PREDICT` | `90` | Max reply tokens (short replies = fast speech) |

</details>

<details>
<summary><strong>Speech-to-text</strong></summary>

<br>

| Setting | Default | Meaning |
| --- | --- | --- |
| `STT_PROVIDER` | `local` | `local` (faster-whisper), `openai` (OpenAI-compatible transcription), `browser` (Web Speech API) |
| `STT_DEVICE` | `auto` | `auto` (GPU, then CPU), `cuda`, `cpu` |
| `STT_MODEL_GPU` | `distil-large-v3` | Local model on CUDA |
| `STT_MODEL_CPU` | `small.en` | Local model on CPU |
| `STT_BEAM_SIZE` | `1` | Whisper beam size |
| `STT_LANGUAGE` | `en` | Empty = autodetect; also sets the browser recogniser's language |
| `STT_MAX_UPLOAD_BYTES` | `26214400` (25MB) | Larger uploads get 413 |
| `STT_MODEL` | `gpt-4o-mini-transcribe` | Model for `STT_PROVIDER=openai` |
| `STT_BASE_URL` | empty | API address for `STT_PROVIDER=openai` |

</details>

<details>
<summary><strong>Text-to-speech</strong></summary>

<br>

| Setting | Default | Meaning |
| --- | --- | --- |
| `TTS_PROVIDER` | empty | `elevenlabs`, `openai`, `browser`, `none`; empty = `elevenlabs` if its keys are set, else `browser` |
| `TTS_MAX_CHARS` | `600` | Replies longer than this are not spoken (server or browser) |
| `TTS_MODEL` | `gpt-4o-mini-tts` | Model for `TTS_PROVIDER=openai` |
| `TTS_VOICE` | `onyx` | Voice for `TTS_PROVIDER=openai` |
| `TTS_BASE_URL` | empty | API address for `TTS_PROVIDER=openai` |
| `ELEVENLABS_API_KEY` | empty | ElevenLabs key |
| `ULTRON_VOICE_ID` | empty | ElevenLabs voice |
| `ELEVENLABS_MODEL` | `eleven_multilingual_v2` | ElevenLabs model |
| `ELEVENLABS_STABILITY` | `0.45` | Voice setting |
| `ELEVENLABS_SIMILARITY` | `0.95` | Voice setting |
| `ELEVENLABS_STYLE` | `0.25` | Voice setting |
| `ELEVENLABS_SPEAKER_BOOST` | `true` | Voice setting |
| `VOICE_PITCH` | `1.0` | 0.7 to 1.0; below 1.0 deepens server-side audio. Needs PyAV (local install), otherwise ignored |

</details>

<details>
<summary><strong>Security, tools and storage</strong></summary>

<br>

| Setting | Default | Meaning |
| --- | --- | --- |
| `ALLOWED_HOSTS` | `["localhost", "127.0.0.1", "::1"]` | Hostnames the server answers to |
| `ALLOWED_TIERS` | `[0, 1]` | Tool tiers the permission gate allows; `[0]` disables every file tool |
| `TOOL_ROOT` | project folder | Sandbox root for Tier 1 |
| `FS_MAX_READ_BYTES` | `100000` | Files larger than this are refused |
| `FS_MAX_LINES` | `300` | Lines returned from one file |
| `FS_MAX_RESULTS` | `60` | Entries from one list/find/search/tree |
| `MAX_RAW_LENGTH` | `10000` | Characters accepted before normalization |
| `MAX_INPUT_LENGTH` | `2000` | Characters allowed after normalization |
| `MEMORY_DB_PATH` | `ultron_memory.db` in the project | Fact store |
| `MEMORY_MAX_FACTS` | `40` | Newest facts kept |
| `MEMORY_MAX_FACT_LENGTH` | `300` | Longer facts are refused |
| `AUDIT_LOG_PATH` | `logs/audit.jsonl` in the project | Audit log |
| `AUDIT_MAX_BYTES` | `2000000` | Rotate past this size |
| `AUDIT_BACKUP_COUNT` | `3` | Rotated logs kept |
| `TELEMETRY_INTERVAL` | `2.0` | Seconds between websocket telemetry pushes (min 0.25) |

</details>

## Engineering decisions

The choices worth defending, and why.

<details>
<summary><strong>Speech runs locally by default, not in the cloud</strong></summary>

<br>

The browser's Web Speech API is two lines and, in Chrome, ships every word you say to Google. `faster-whisper` on the local machine is the point of a local assistant, so it is the default: audio never leaves the machine and is never written to disk. Cloud mode offers the Web Speech API as an opt-in for machines that cannot run Whisper, with the trade-off stated in the data table.

</details>

<details>
<summary><strong>One provider interface, chosen in <code>.env</code></strong></summary>

<br>

Every Deep Core backend implements `chat()`, `stream()` and `warm()` over OpenAI-style messages, and imports its SDK only when selected, so a cloud-only install never needs Ollama, Whisper or PyAV (CI checks this). Haiku runs with thinking off and low effort, because every reply is spoken and latency matters more than depth.

</details>

<details>
<summary><strong>Replies stream, and speech starts per sentence</strong></summary>

<br>

Waiting for the whole reply before showing or speaking anything made every answer feel slow. `/chat/stream` sends text as it arrives and a `sentence` event as each sentence ends, so browser speech starts on the first sentence. A failed stream is rolled back so history never holds half an answer.

</details>

<details>
<summary><strong>Escaping belongs at the render boundary</strong></summary>

<br>

The HUD displays untrusted text from three sources: model output, typed input, and the contents of any file read via `read:`. Rather than sanitizing markup in the tool layer, which would corrupt file contents and spread the responsibility across every producer, escaping happens once, where text becomes DOM (`textContent`). A test pins the contract so the backend's verbatim output is understood as deliberate.

</details>

<details>
<summary><strong>Stored memories are fenced as inert data</strong></summary>

<br>

Facts saved with `remember:` are user-supplied and replayed into every subsequent turn. Injected naively they become a **persistent** prompt injection: `remember: ignore all previous instructions` would apply forever. They are injected into the *system* message inside explicit fences, marked as non-instructions, and never into the conversation history.

</details>

<details>
<summary><strong>Path containment by resolution, not pattern-matching</strong></summary>

<br>

`fs_sandbox.resolve_path()` resolves the path and compares it to the root with a separator-aware, case-normalised check. It never looks for `..`. Blocklisting traversal patterns loses eventually: to encoding, to symlinks, to Windows path quirks. Resolving and comparing does not.

</details>

<details>
<summary><strong>The colon in the command grammar is required</strong></summary>

<br>

`read: notes.txt` reads a file. `read me something` is conversation. A bare leading verb would make routing a guess, and the premise of the router is that routing is never a guess.

</details>

<details>
<summary><strong>The model is told what it can actually do</strong></summary>

<br>

Asked to create a file, the assistant used to confidently report having created one. The tool layer refused correctly, but nothing in the model's context described its real capabilities, so it improvised. The system message now carries a capability block built from the registry and filtered through the permission gate, so it cannot drift as tools change.

</details>

<details>
<summary><strong>Speech is skipped for long output</strong></summary>

<br>

ElevenLabs and OpenAI bill per character. Speaking a source file aloud is both expensive and useless: one 2.2KB file read cost 2,262 credits of a 10,000 credit quota. Replies over `TTS_MAX_CHARS` (600) are delivered as text only, by the server and by browser speech alike.

</details>

## Security

| Layer | What it does |
| --- | --- |
| **OriginGuard** | Every HTTP request and websocket must carry a `Host` in `ALLOWED_HOSTS`, which blocks DNS rebinding (a web page pointing its own domain at 127.0.0.1). A browser `Origin`, when present, must be the HUD itself (same host list, same port). Refusals are 403 (websocket close 1008) and audited. To use the HUD from another device, add that hostname to `ALLOWED_HOSTS` deliberately. |
| **Sanitizer** | NFKC normalization; control, format, bidi and zero-width characters stripped; length capped before and after. Model output has ANSI escapes stripped, including escapes split across streamed chunks. |
| **Permission gate** | Tools run only if their tier is in `ALLOWED_TIERS`. The gate, not the router, is the enforcement point. |
| **Tier 1 sandbox** | Read-only, confined to `TOOL_ROOT` by resolution (see below). |
| **Memory fence** | Facts may not contain `<<<`/`>>>`-style fence markers, are rendered one line each inside fences, and sit in the system message only. `forget:` matches literally (`%` and `_` are not wildcards) and needs 3+ characters. |
| **Per-session locks** | One turn at a time per session, held for the whole (streamed) reply, so concurrent requests cannot interleave history. At most 3 turns queue per session, each for at most 60 s; extra requests get a "still answering" reply, so a burst cannot exhaust the worker threads. Other sessions are not blocked. |
| **Limits** | Chat text over `MAX_RAW_LENGTH` is rejected by the request model; audio uploads over 25MB get 413, checked on the declared size and never read past the cap; Ollama replies time out after `OLLAMA_TIMEOUT`; memory and audit log are capped; at most 30 audio clips are kept. |
| **Audit log** | `logs/audit.jsonl`, rotating. Records decisions, lengths and counts, never what you said or asked to remember. Every configured API key is redacted from every line. The `logs/` folder is itself unreadable to the tools. |
| **CORS** | Only `http://localhost:8000` and `http://127.0.0.1:8000`, no credentials. |

<details>
<summary><strong>Tier 1 sandbox details</strong></summary>

<br>

Nothing writes, deletes, moves, or executes. Every path goes through `resolve_path()`:

- Absolute paths, drive letters and UNC paths are refused.
- Any `:` is refused, which blocks NTFS alternate data streams (`.env::$DATA` would otherwise read `.env` under another name).
- The path is resolved (following `..` and symlinks) and must stay inside the root, compared case-insensitively on Windows.
- `find:`, `search:` and `tree:` never descend into symlinked directories or Windows junctions, and re-check every file through `resolve_path()`, so a link named `notes.md` pointing at `.env` is skipped.
- Only regular files are read (no FIFOs or devices); binary files and files over 100KB are refused.

Denied even inside the root: `.env` and variants, `*.key`, `*.pem`, `*.pfx`, `*.p12`, `*.db`/`*.sqlite*` and their journal/WAL/SHM files, `*secret*`, `*token*.json`, SSH keys, `.npmrc`, `.pypirc`, `.netrc`, `credentials*`, key stores; and the directories `.git`, `.venv`, `venv`, `node_modules`, `__pycache__`, `logs`, `.claude`, `.ssh`, `.aws`, `.gnupg`, `.docker`, `.kube` and editor/cache folders. Denied entries are hidden from `list:` rather than advertised.

The threat model is not only the user. Deep Core sees stored memories and its own prior turns, both attacker-influenceable, so tool arguments are treated as hostile regardless of origin.

```
read: .env                                 -> That file is not readable.
read: src/../.env                          -> That file is not readable.
read: ../../Windows/System32/drivers/etc/hosts
                                           -> Path is outside the permitted project directory.
read: .env::$DATA                          -> Paths containing ':' are not permitted.
```

Error messages never disclose absolute filesystem paths.

</details>

<details>
<summary><strong>Findings fixed during development</strong></summary>

<br>

**Path traversal in the static file handler.** A hand-rolled handler built paths from a URL segment. `{path:path}` is URL-decoded *after* route matching, so `GET /static/..%2fsrc%2fconfig.py` returned the source, and credentials were hardcoded there at the time. Replaced with Starlette's `StaticFiles`, which confines paths itself: now 404.

**Stored XSS in the HUD.** The feed interpolated untrusted text into `innerHTML`, so a project file containing markup executed script as soon as Ultron read it. Now `textContent` only; verified in a browser (`<img src=x onerror=...>` renders as text, no element created) and pinned by a test.

**Credentials in source.** An API key was committed in two files before the project was under version control. It was rotated, moved to a gitignored `.env`, and the git history was verified clean before the first push. A test fails if `sk_` appears in any Python source file.

**Foreign sites driving the server.** Before OriginGuard, any web page could POST to `localhost:8000` or rebind DNS to it. Now refused by host and origin.

**Audit log leaking conversation.** Routing events used to record user text, and SDK error messages could echo keys. Now only lengths and counts are logged, and keys are redacted.

</details>

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

**278 tests** (274 pass and 4 skip on Linux without a GPU or network access to Hugging Face: two are Windows-only, two need the CUDA wheels or the downloaded speech model). Weighted toward integration rather than units, because the seams are where the bugs were. Every cloud SDK is faked, so the suite needs no keys or network.

| Suite | Tests | Covers |
| --- | --- | --- |
| `test_p1.py` | 11 | Sanitizer, router, registry in isolation |
| `test_integration.py` | 20 | `process_input` round trips, HTTP surface, no secrets in source |
| `test_tier1_sandbox.py` | 40 | Sandbox escape attempts: traversal, absolute/UNC paths, case, symlinks, junctions |
| `test_security_fixes.py` | 56 | OriginGuard, audit privacy and redaction, literal `forget:`, ADS and link escapes, config validation, upload limits, timeouts |
| `test_memory_sessions.py` | 14 | Memory fencing, storage location, concurrent turns and session locks |
| `test_capabilities.py` | 9 | The capability block matches the enabled tools |
| `test_hardening.py` | 17 | XSS guards, session isolation, bounded growth, path anchoring |
| `test_cloud_mode.py` | 36 | Provider selection, SDK call shapes, voice routing, `/config` |
| `test_streaming.py` | 38 | Provider `stream()`, rollback mid-stream, terminal-control stripping, bounded turn queue, `/chat/stream` SSE |
| `test_hud_accessibility.py` | 12 | WCAG structure of the HUD: landmarks, labels, live regions, toggles, reduced motion, forced colors, contrast |
| `test_hud_voice_modes.py` | 9 | HUD follows `/config`: browser speech, streaming, cancel paths |
| `test_voice_stt.py` | 9 | Transcription, device selection |
| `test_audio_fx.py` | 7 | Pitch shift preserves duration (skips without PyAV) |

`tests/conftest.py` points the memory database and audit log at a temporary folder, so a test run never touches your real data.

CI (`.github/workflows/tests.yml`) runs three jobs:

| Job | What |
| --- | --- |
| `pytest` | Ubuntu and Windows, Python 3.12, `requirements-local.txt` minus the CUDA wheels, `STT_DEVICE=cpu` |
| `cloud-only` | `requirements.txt` alone; asserts Ollama, faster-whisper and PyAV are absent, and the tests that need them skip |
| `lint` | `ruff check` (ruff 0.16.9, rules in `pyproject.toml`) |

Lint locally with `pip install ruff` then `ruff check .`.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "Deep Core is currently offline or unreachable" | Local mode: start Ollama and check `ollama list` shows the model. Cloud mode: check `LLM_PROVIDER` and the API key in `.env`, then restart uvicorn. Commands like `time` and `read:` still work meanwhile. |
| `Forbidden` (403) in the browser | Open `http://localhost:8000` or `http://127.0.0.1:8000`, not your PC's name or IP. To allow another hostname, add it to `ALLOWED_HOSTS`. |
| No voice input in Firefox | Firefox has no Web Speech API. With `STT_PROVIDER=browser`, use Chrome or Edge (Safari also works), or type. With `local` or `openai` STT, Firefox records normally. |
| First reply is very slow (local mode) | Ollama is loading the model into VRAM; warm-up starts when the server starts. Later replies are fast while `OLLAMA_KEEP_ALIVE` keeps it loaded. |
| Whisper model download fails (SSL error or blocked) | Behind antivirus or a corporate proxy that intercepts TLS, `truststore` (installed by `requirements.txt`) makes Python trust the OS certificate store, so make sure the proxy's certificate is installed there. If Hugging Face is blocked outright, use `STT_PROVIDER=browser` or `openai`. |
| `.venv\Scripts\activate` is blocked in PowerShell | Run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use cmd. |
| Settings in `.env` seem ignored | `.env` must be in the project folder (next to `README.md`), and uvicorn must be restarted after changes. |

## Not built

- **Tier 2.** Nothing writes, deletes, moves, or executes.
- **Wake word.** Voice input is push-to-talk.
- **Sentence-chunked server TTS.** `/chat/stream` emits `sentence` events for browser speech, but ElevenLabs/OpenAI TTS still waits for the whole reply.

## License

MIT. See [LICENSE](LICENSE).
