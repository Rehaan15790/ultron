<p align="center">
  <img src="docs/banner.svg" alt="ULTRON: local voice assistant. Tier 2 does not exist." width="100%">
</p>

<p align="center">
  A voice-driven AI assistant with a command-center interface.<br>
  Speech in, speech out. By default reasoning runs on a local 14B model and transcription on local Whisper;<br>
  a cloud mode runs it with nothing downloaded. Either way a tiered permission system gates what the assistant can touch.
</p>

<p align="center">
  <a href="#setup">Setup</a> ·
  <a href="#cloud-mode-no-downloads">Cloud mode</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#engineering-decisions">Engineering decisions</a> ·
  <a href="#security">Security</a> ·
  <a href="#tests">Tests</a>
</p>

<p align="center">
  <a href="https://github.com/Rehaan15790/ultron/actions/workflows/tests.yml"><img alt="tests" src="https://github.com/Rehaan15790/ultron/actions/workflows/tests.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-ff1e3c?style=flat-square&labelColor=050507"></a>
  <img alt="Ollama qwen2.5:14b" src="https://img.shields.io/badge/Ollama-qwen2.5:14b-ff1e3c?style=flat-square&logo=ollama&logoColor=white&labelColor=050507">
  <img alt="speech-to-text: local" src="https://img.shields.io/badge/speech--to--text-local-ff1e3c?style=flat-square&labelColor=050507">
</p>

![The console at rest](docs/hud-standby.png)

> [!NOTE]
> **The model is not trusted, and the architecture assumes that.** Every request passes through a sanitizer, a deterministic router and a permission gate before anything executes, and every decision is written to an audit log.

## What it is

- **Voice both ways.** The browser captures audio, local `faster-whisper` transcribes it, and ElevenLabs speaks the reply back in a custom voice.
- **Local reasoning.** `qwen2.5:14b` via Ollama, pinned in VRAM, about 0.8 s per reply.
- **Or cloud mode.** Claude or any OpenAI-compatible API for reasoning, browser or cloud speech, nothing to download. One `.env` switch per stage.
- **Tiered tools.** Tier 0 (clock, telemetry) and Tier 1 (read-only, sandboxed filesystem). Tier 2, anything that writes or executes, does not exist and is unreachable by policy.
- **Live telemetry.** CPU, memory, latency, uptime and model state pushed over a websocket.

## Architecture

```mermaid
flowchart TD
    MIC[Microphone] -->|audio blob| STT["/transcribe<br/>local faster-whisper<br/><i>or cloud / browser</i>"]
    TXT[Text input] --> SAN
    STT -->|transcript| SAN

    SAN["<b>InputSanitizer</b><br/>NFKC normalize · strip control<br/>and bidi chars · length caps"]
    SAN --> MEM{"memory<br/>command?"}
    MEM -->|"remember: / forget:"| STORE[(SQLite<br/>fact store)]
    MEM -->|no| CMD{"verb: argument<br/>grammar?"}

    CMD -->|"read: / list: / find:<br/>search: / tree:"| GATE
    CMD -->|no| EXACT{"exact token<br/>match?"}
    EXACT -->|"help / time / cpu / ram"| GATE
    EXACT -->|no match| CORE

    GATE{"<b>PermissionGate</b><br/>tier in ALLOWED_TIERS?"}
    GATE -->|denied| DENY[Refused]
    GATE -->|allowed| TOOLS["<b>Tool registry</b><br/>Tier 0: telemetry<br/>Tier 1: sandboxed reads"]

    CORE["<b>Deep Core</b><br/>Ollama · qwen2.5:14b<br/><i>or Claude / OpenAI-compatible</i>"]
    STORE -.->|"fenced as inert data<br/>in the system message"| CORE

    TOOLS --> OUT
    CORE --> OUT
    OUT["Response"] --> TTS["ElevenLabs / OpenAI / browser voice<br/>+ local pitch shift<br/><i>skipped above 600 chars</i>"]
    OUT --> HUD[HUD feed]
    TTS --> HUD

    SAN -.-> AUDIT[("audit.jsonl")]
    GATE -.-> AUDIT
    CORE -.-> AUDIT
```

The important property: **the LLM is downstream of every security decision.** It cannot route, cannot select a tool, and cannot widen its own permissions.

<details>
<summary><strong>Module map</strong></summary>

<br>

| Module | Role |
| --- | --- |
| `src/security/sanitizer.py` | Input normalization, output ANSI stripping |
| `src/security/audit.py` | Rotating JSONL audit trail |
| `src/core/router.py` | Exact-match and `verb:` command routing |
| `src/core/sessions.py` | Per-tab conversation state (LRU + TTL) |
| `src/core/memory.py` | SQLite fact store, capped |
| `src/llm/` | Deep Core providers: Ollama, Anthropic, OpenAI-compatible |
| `src/tools/registry.py` | Tool registry and tier-based permission gate |
| `src/tools/fs_sandbox.py` | Path confinement for Tier 1 |
| `src/tools/tier1_tools.py` | Read-only filesystem tools |
| `src/voice/stt.py` | Speech-to-text: local Whisper or a cloud API |
| `src/voice/tts.py` | Text-to-speech: ElevenLabs or a cloud API |
| `src/voice/audio_fx.py` | Pitch shifting via libavfilter |
| `src/server.py` | FastAPI HUD, STT, TTS and `/config` endpoints |

</details>

### Streaming replies: `POST /chat/stream`

Same request body as `/chat` (`{"text": ..., "session_id": ...}`) and the same pipeline, but the reply arrives as Server-Sent Events while Deep Core is still generating. `/chat` is unchanged and still returns one JSON object. Events, in order:

| Event | Data | Meaning |
| --- | --- | --- |
| `delta` | `{"text": str}` | Next piece of the reply, already ANSI-stripped. Tool, memory and rejection replies arrive as a single `delta`. |
| `sentence` | `{"text": str}` | A complete sentence (trimmed), sent as soon as it ends, so the browser can start speaking (`speechSynthesis`) before the reply is finished. Only useful when `/config` reports `"tts": "browser"`. The last one may come just before `done`. |
| `error` | `{"message": str, "partial": bool}` | The Deep Core turn failed and was **rolled back**: the user turn is not in history. `partial` says some `delta`s had already been sent. The same message also follows as a final `delta`. |
| `done` | `{"response": str, "audio_url": str \| null}` | Always last. `response` is exactly the concatenation of every `delta`. `audio_url` is server-side TTS for the whole reply, produced as in `/chat` (null for browser/none TTS, over `TTS_MAX_CHARS`, or on TTS failure). |

Failure semantics: a failure before any output sends `error` (`partial: false`) and the same friendly text `/chat` would return. A failure after partial output keeps what was shown, appends `" [Deep Core link lost mid-reply. That answer was not saved.]"`, and saves nothing. A client that disconnects mid-stream also rolls the turn back. Requests on one session are serialized for the whole stream; other sessions are not blocked.

## The interface

A three-zone console: core visualiser, host telemetry, and a streaming feed. Every metric is real. The model names are reported from the running configuration, latency is measured per request, and the particle field responds to actual microphone RMS while listening.

![A live session](docs/hud-session.png)

Tier 1 commands bypass the model entirely, which is visible in the readout: the file read above completed in **145ms** against roughly 800ms for a Deep Core reply.

![Listening](docs/hud-listening.png)

## Setup

This is local mode, the default. For no downloads at all, skip to [Cloud mode](#cloud-mode-no-downloads).

### `pip install -r requirements-local.txt`

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-local.txt
copy .env.example .env
```

Put your ElevenLabs credentials in `.env`. Without them the browser's built-in voice speaks instead; everything else still works.

### `ollama pull qwen2.5:14b`

```bash
ollama pull qwen2.5:14b
```

### `uvicorn src.server:app --reload`

Run the HUD at `http://127.0.0.1:8000`:

```bash
uvicorn src.server:app --reload
```

Or the CLI only:

```bash
python -m src.main
```

## Cloud mode (no downloads)

No Ollama, no 9GB model, no Whisper weights, no GPU. Three settings choose where each stage runs:

| Setting | Local (default) | Cloud | Browser |
| --- | --- | --- | --- |
| `LLM_PROVIDER` | `ollama` | `anthropic`, or `openai` for any OpenAI-compatible API | |
| `STT_PROVIDER` | `local` | `openai` (OpenAI, Groq...) | `browser` |
| `TTS_PROVIDER` | | `elevenlabs`, `openai` | `browser`, or `none` |

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Then in `.env`, uncomment the ready-made block. With Claude:

```
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=your-key-from-console.anthropic.com
STT_PROVIDER=browser
TTS_PROVIDER=browser
```

With no `ANTHROPIC_API_KEY` set, the SDK also accepts a browser sign-in made with `ant auth login`. For a free tier, the Groq block in `.env.example` uses the `openai` provider for both reasoning and transcription. Start the server as usual with `uvicorn src.server:app`. The default model is `claude-haiku-5-5`, picked for latency because every reply is spoken; `LLM_MODEL` overrides it.

`STT_PROVIDER=browser` uses the Web Speech API: Chrome, Edge and Safari support it, Firefox does not (the HUD says so and you can still type). `TTS_PROVIDER=browser` works in all of them; the HUD's top rail shows which mode each stage is in.

`requirements.txt` is the core install. `requirements-local.txt` adds Ollama, `faster-whisper`, PyAV and the CUDA wheels, and `requirements-dev.txt` adds the test tools. The pitch shift needs PyAV, so in a core-only install `VOICE_PITCH` is ignored.

<details>
<summary><strong>Where your data goes in each mode</strong></summary>

<br>

| Stage | Leaves this machine? | Who receives what |
| --- | --- | --- |
| `LLM_PROVIDER=ollama` | No | |
| `LLM_PROVIDER=anthropic` / `openai` | Yes | The provider receives the whole conversation (up to 20 turns), the system prompt, and every fact stored with `remember:` |
| `STT_PROVIDER=local` | No | Audio is never written to disk |
| `STT_PROVIDER=openai` | Yes | The provider receives each recording |
| `STT_PROVIDER=browser` | Depends on the browser | Chrome and Edge send the audio to their own speech service |
| `TTS_PROVIDER=elevenlabs` / `openai` | Yes | The provider receives the text of each spoken reply |
| `TTS_PROVIDER=browser` | Usually no | The browser's voices; some are cloud voices |
| Commands (`read:`, `time`...) | Only the output | Tool output goes to the TTS provider if it is spoken; tools never call the LLM |

Only local mode with `TTS_PROVIDER=browser` or `none` keeps everything on one machine. The default with ElevenLabs keys sends reply text to ElevenLabs. API keys stay in `.env`, are never logged, and are not returned by `/config`.

</details>

## Commands

Tier 0 is exact-match and instant. Tier 1 takes an argument via an explicit `verb: argument` grammar.

```
help / time / date / day / status / system status / cpu / ram

list: src/voice          contents of a directory
read: src/main.py        contents of a text file
find: *.py               filenames matching a glob
search: def process      find text inside project files
tree:                    project layout

remember: <fact>
forget: <keyword>
```

Everything else reaches Deep Core.

## Engineering decisions

The choices worth defending, and why.

<details>
<summary><strong>Speech runs locally by default, not in the cloud</strong></summary>

<br>

The browser's Web Speech API is two lines and, in Chrome, ships every word you say to Google. `faster-whisper` on the local machine is the whole point of a "local assistant," so the extra work was the only honest option. In local mode audio never leaves the machine and is never written to disk. Cloud mode offers the Web Speech API as an opt-in for machines that cannot run Whisper, with the trade-off stated above.

</details>

<details>
<summary><strong>Escaping belongs at the render boundary</strong></summary>

<br>

The HUD displays untrusted text from three sources: model output, typed input, and the contents of any file read via `read:`. Rather than sanitizing markup in the tool layer, which would corrupt file contents and spread the responsibility across every producer, escaping happens once, where text becomes DOM. A test pins the contract so the backend's verbatim output is understood as deliberate.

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

ElevenLabs and OpenAI bill per character. Speaking a source file aloud is both expensive and useless: one 2.2KB file read cost 2,262 credits of a 10,000 credit quota. Replies over 600 characters are delivered as text only.

</details>

## Security

Findings fixed during development, with evidence.

<details>
<summary><strong>Path traversal in the static file handler</strong></summary>

<br>

A hand-rolled handler built paths from a URL segment. `{path:path}` is URL-decoded *after* route matching, so `%2f` walked straight past it:

```
GET /static/..%2fsrc%2fconfig.py    ->  200, full source returned
```

Since credentials were hardcoded in `server.py` at the time, this exposed the API key to anyone who could reach the port. Replaced with Starlette's `StaticFiles`, which confines paths itself:

```
GET /static/..%2fsrc%2fconfig.py    ->  404
```

</details>

<details>
<summary><strong>Stored XSS in the HUD</strong></summary>

<br>

The terminal log interpolated untrusted text into `innerHTML`. A project file containing markup executed script as soon as Ultron read it aloud. Verified in a browser before and after:

```
server sends:  <img src=x onerror="window.__XSS_FIRED=true">
DOM contains:  &lt;img src=x onerror="..."&gt;
img tags created: 0        xssFired: false
```

</details>

<details>
<summary><strong>Credentials in source</strong></summary>

<br>

An API key was committed in two files before the project was under version control. It was rotated, moved to a gitignored `.env`, and the git history was verified clean before the first push. A test fails if `sk_` reappears anywhere in the source tree.

</details>

<details>
<summary><strong>Sandbox escapes</strong></summary>

<br>

37 tests attempt to break out of the Tier 1 sandbox: encoded traversal, absolute paths, UNC paths, drive letters, case variation, symlinks, and directory junctions, the last being the escape an unprivileged user can actually create on Windows.

```
read: .env                                 -> That file is not readable.
read: src/../.env                          -> That file is not readable.
read: ../../Windows/System32/drivers/etc/hosts
                                           -> Path is outside the permitted project directory.
search: <live key prefix>                  -> no matches
```

Error messages never disclose absolute filesystem paths.

</details>

## Tier 1 filesystem access

Read-only, confined to `TOOL_ROOT`. Nothing writes, deletes, moves, or executes.

Denied even inside the root: `.env` and friends, `*.key`/`*.pem`, `*.db`, `.git/`, `.venv/`, `node_modules/`. Reads are capped at 100KB and 300 lines, and binary files are refused.

The threat model is not only the user. Deep Core sees stored memories and its own prior turns, both attacker-influenceable, so tool arguments are treated as hostile regardless of origin.

To disable every file tool at once:

```
ALLOWED_TIERS=[0]
```

The permission gate, not the router, is the enforcement point.

## Voice

Click **SPEAK** or press **Ctrl+Space**. Recording stops automatically about 1.5 s after you stop speaking. The core animation is driven by real microphone level while listening.

Speech runs on the CPU (`small.en`, about 0.7 s) so the GPU belongs entirely to the reasoning model. On CPU, `base.en` mishears "I am Ultron" as "IAM Ultron" and `distil-small.en` hears "Altron"; `small.en` is the smallest one that gets it right.

<details>
<summary><strong>VRAM budget</strong></summary>

<br>

`qwen2.5:14b` (9.5GB, pinned by `OLLAMA_KEEP_ALIVE`) plus Whisper on CUDA plus the desktop exceeds a 12GB card, and everything thrashes: no error, just 100% GPU utilisation and requests stalling for minutes.

If generation suddenly becomes glacial, check for orphaned model servers. Stopping `ollama.exe` does not always kill its children, and two resident copies will oversubscribe the card:

```powershell
nvidia-smi --query-gpu=memory.used --format=csv,noheader
Get-Process llama-server | Stop-Process -Force
```

</details>

## Tests

```bash
pip install -r requirements-dev.txt
pytest -q
```

228 tests, weighted toward integration rather than units, because the seams are where the bugs were. The unit tests once passed a full suite while every reflex tool was broken in production, because nothing exercised `process_input` end to end.

| Suite | Covers |
| --- | --- |
| `test_p1.py` | Components in isolation |
| `test_integration.py` | `process_input` round trips, HTTP surface |
| `test_tier1_sandbox.py` | Sandbox escape attempts |
| `test_capabilities.py` | The capability block matches reality |
| `test_hardening.py` | XSS guards, session isolation, bounded growth |
| `test_voice_stt.py` | Transcription, device selection |
| `test_audio_fx.py` | Pitch shift preserves duration |
| `test_cloud_mode.py` | Provider selection, SDK call shapes, voice routing, `/config` |
| `test_streaming.py` | Provider `stream()`, rollback mid-stream, split ANSI escapes, `/chat/stream` SSE |

Every cloud SDK is faked, so the suite needs no keys or network. CI runs it twice: once with the local packages, once from `requirements.txt` alone, where the tests that need Whisper or PyAV skip themselves.

## Not built

- **Tier 2.** Nothing writes, deletes, moves, or executes.
- **Wake word.** Voice input is push-to-talk.
- **Sentence-chunked server TTS.** `/chat/stream` streams text and emits `sentence` events for browser speech, but server-side TTS still waits for the whole reply; synthesizing per sentence would cut time-to-first-audio from about 6 s to about 2 s.

## License

MIT. See [LICENSE](LICENSE).
