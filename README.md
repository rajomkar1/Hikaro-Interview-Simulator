<div align="center">

# Hikaro Interview Simulator

**Real-time AI coach for mock interviews - live answers, coding help with auto-run test cases, and trainer reviews.**

[![Tests](https://github.com/YOUR_GITHUB_USERNAME/hikaro-interview-simulator/actions/workflows/tests.yml/badge.svg)](https://github.com/YOUR_GITHUB_USERNAME/hikaro-interview-simulator/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Platform](https://img.shields.io/badge/platform-Windows-0078D6)
![PyQt6](https://img.shields.io/badge/UI-PyQt6-41CD52)
![FastAPI](https://img.shields.io/badge/server-FastAPI-009688)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

![Hikaro Interview Simulator panel](docs/screenshots/panel_answer.png)

</div>

---

## Table of contents

- [About](#about)
- [Features](#features)
- [Screenshots](#screenshots)
- [How it works](#how-it-works)
- [How it stays fast](#how-it-stays-fast)
- [Tech stack](#tech-stack)
- [Getting started](#getting-started)
- [Usage](#usage)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Testing](#testing)
- [Privacy and security](#privacy-and-security)
- [Limitations](#limitations)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)
- [Author](#author)

## About

Students at training centers practise mock interviews, but in the moment they often freeze, ramble, or don't know
how to explain a concept or start a coding problem. **Hikaro Interview Simulator** is a Windows desktop app that
sits next to the mock interview and coaches the student in real time:

- it **listens** to both the interviewer and the student,
- **reads the screen** (coding problems, test cases, the student's editor),
- shows **short, natural answers** the student can say - usually ready by the time the interviewer stops talking,
- gives **coding help** and runs the visible test cases in the background,
- and **saves every session** so a trainer can review it and AI notes can suggest what to practise next.

The panel is always visible and labelled **PRACTICE SESSION**. It never hides from screen sharing and never controls
the keyboard or mouse - it is a training tool for sessions where everyone knows it is practice.

## Features

### Live interview help
- ⚡ **Answers start while the interviewer is still speaking** and are shown at the natural pause.
- 🗣️ **English, Hindi and Hinglish** questions; follow-ups ("and the other one?"), sub-questions and trap questions.
- 📝 **Short spoken format** - a direct one-line answer first, then 1-4 short lines (6 lines max).
- 🎯 **Grounded in the student's profile** - resume facts and project notes only; it says so when project data is missing.
- 🔁 **Low-confidence speech** -> suggests "Sorry, could you please repeat that?"; ambiguous questions -> "Do you mean ... or ...?".

### Quick buttons
- **Explain simply** and **More detail** on every answer, plus **3 buttons recommended for that question**
  (real-life example, code example, dry run, edge cases, STAR story, trade-offs ...).
- Smart extras: **What is &lt;term&gt;?** for beginners and the **likely next question** with its answer ready.
- Results open as **tabs**; the top button is prepared in the background, so it opens instantly.
- If the interviewer asks for it out loud (*"give me a code example of this"*), the prepared result becomes the answer.
- Hotkeys **Ctrl+Shift+1...5**.

### Coding and technical rounds
- Reads the **problem, test cases and starter code** from the screen.
- **Approach first**, then the code, then the **test results** (pass / fail, got vs expected) - Python and SQL run
  automatically, with one repair attempt if a test fails.
- Follows the student's **editor cursor**, jumps to a line the interviewer asks about, gives short typing hints.
- System-design component order, group-discussion entry lines and counter-points.

### Before and after the session
- **Profile preparation** from resume, job description, public GitHub repos and notes -> project facts, a speech
  vocabulary and ~100 likely questions with ready answers.
- **Mock interviews** with a spoken AI interviewer and feedback; a **question bank** from past sessions.
- **Resume tailoring** for a job, with the gaps to prepare for.
- **AI notes** after every session; **export** to Markdown or a printable PDF page.
- **Trainer portal** - session codes, preparation, encrypted log upload and review.

## Screenshots

| Live answer with quick buttons | A quick-button result as a tab |
|---|---|
| ![Answer panel](docs/screenshots/panel_answer.png) | ![Code example tab](docs/screenshots/panel_code_tab.png) |

## How it works

```mermaid
flowchart LR
  subgraph PC[Student PC - desktop app]
    A[Capture<br/>interviewer + mic audio,<br/>screen, active editor] --> B[Live speech-to-text<br/>2 streams]
    B --> C[Listener<br/>question state, pauses,<br/>follow-ups]
    C --> D[Answer agent<br/>draft + full answer,<br/>ready answers, buttons]
    C --> E[Coach<br/>stuck / coding / GD]
    E --> F[Code runner<br/>tests in background]
    D --> P[Practice panel - PyQt6]
    E --> P
  end
  subgraph S[Server - FastAPI, holds all API keys]
    L[/listener/classify/] --- M[/answer/stream/]
    M --- N[/coach/] --- T[Trainer portal<br/>+ encrypted storage]
  end
  B <-->|WebSocket proxy| DG[(Deepgram)]
  C --> L
  D --> M
  E --> N
  S --> AI[(Claude API / Groq)]
```

1. **Capture** - two audio streams (system audio = interviewer, microphone = student), screen snapshots on change,
   and the active editor's text (Windows UI Automation).
2. **Speech-to-text** - 16 kHz mono streamed to Deepgram through the server (or Groq Whisper / local faster-whisper).
3. **Listener** - classifies each utterance (new question, follow-up, small talk ...), tracks pauses, rounds and
   conversation memory, and matches prepared answers.
4. **Answer agent** - streams a draft line and the full answer in parallel and manages the quick buttons.
5. **Coach** - sub-questions, stuck moments, coding help and background test runs.
6. **Panel** - the always-on-top PRACTICE SESSION window.
7. **Server** - holds every provider key; the desktop app never talks to an AI provider directly.

## How it stays fast

| Stage | Technique |
|---|---|
| Speech | 16 kHz mono streaming, end-of-speech signals; pause measured from when speech actually stopped |
| Listener | small model with thinking off, compact context (recent turns + running summary), screen sent as text |
| Answer | draft starts on the first 4-word partial and is kept unless the question changes; draft line and full answer stream in parallel |
| Ready answers | prepared / predicted answers matched (paraphrases, Hinglish) inside the Listener's existing call - no extra AI call |
| Network | persistent keep-alive connections, prompt caching of system prompt + profile, cache warmed at session start |
| Panel | first word drawn immediately, then at most one redraw every 40 ms |

In the automated end-to-end test (real server, simulated AI model) the first answer word appears about
**0.75 s after the interviewer stops speaking**. Measure a real session with
`python tools\latency_report.py <session log>`.

## Tech stack

| Area | Technology |
|---|---|
| Desktop | Python 3.10+, PyQt6, PyAudioWPatch (WASAPI loopback), mss, pywinauto, pynput |
| Server | FastAPI, Uvicorn, WebSockets, Pydantic |
| AI | Anthropic Claude API (prompt caching, structured outputs, streaming), Groq (OpenAI-compatible) |
| Speech | Deepgram streaming (Nova-3 multilingual), Groq Whisper, faster-whisper (local) |
| Search | BM25 over preparation documents |
| Storage and security | SQLite, Fernet encryption, Windows DPAPI |
| Packaging | PyInstaller, Inno Setup, code signing |
| Testing | unittest (199 tests), GitHub Actions |

## Getting started

### Prerequisites
- Windows 10 / 11, Python 3.10+
- An [Anthropic](https://console.anthropic.com/) API key (or a [Groq](https://console.groq.com/) key for testing)
- A [Deepgram](https://console.deepgram.com/) API key for live speech-to-text
- Headphones are recommended (prevents the student's mic from hearing the interviewer)

### Quick start (one click)

```bat
git clone https://github.com/YOUR_GITHUB_USERNAME/hikaro-interview-simulator.git
cd hikaro-interview-simulator
START_HERE.bat
```

`START_HERE.bat` creates a virtual environment, installs everything, asks for the API keys once (stored only in
`listener_server/.env`), starts the server and opens a menu. Full guide: **[HOW_TO_RUN.md](HOW_TO_RUN.md)**.

### Manual setup

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt -r listener_server\requirements.txt
copy .env.example .env
copy listener_server\.env.example listener_server\.env
```

Put the provider keys in `listener_server\.env` only, set a long random `TRAINER_ADMIN_TOKEN`, then:

```bat
listener_server\run_server.bat
run.bat
```

Installer for students: see [packaging/README.md](packaging/README.md).

## Usage

The `START_HERE.bat` menu:

| # | Option |
|---|---|
| 1 | Start a practice session (one button, no code to type) |
| 2 / 3 | Mock interview (AI questions) / mock with real questions from the question bank |
| 4 | Prepare my profile (resume, role, level, job description, GitHub, documents) |
| 5 | Tailor my resume for a job |
| 6 | Interview check (server, keys, speed, screen, speakers, echo, microphone) |
| 7 / 8 | Question bank / export my last session |
| 9-12 | Quick AI test, trainer portal, settings, exit |

### Hotkeys

| Key | Action |
|---|---|
| Ctrl+Shift+A | Answer the latest question now |
| Ctrl+Shift+S | Screenshot, then solve the problem on screen |
| Ctrl+Shift+H | Hide / show the panel (recorded in the session log) |
| Ctrl+Shift+1 ... 5 | Quick buttons 1-5 |
| Ctrl+Enter | Send a private chat request ("make it shorter") |
| F8 / F9 / F10 | Fresh answer / stronger retry / shorter |

## Configuration

Settings live in two files (copied from the `.example` files). The settings menu (option 11) changes the common ones
without editing files. Full list: **[docs/CONFIGURATION.md](docs/CONFIGURATION.md)**.

| File | Setting | Default | Meaning |
|---|---|---|---|
| `listener_server/.env` | `AI_PROVIDER` | `claude` | `claude` or `groq` |
| `listener_server/.env` | `ANTHROPIC_API_KEY`, `DEEPGRAM_API_KEY`, `GROQ_API_KEY` | - | provider keys (server only) |
| `listener_server/.env` | `ANSWER_MODEL` | `claude-opus-5-5` | model for full answers and coaching |
| `listener_server/.env` | `TRAINER_ADMIN_TOKEN` | - | secret for the trainer portal |
| `.env` | `LISTENER_API_URL` | `http://127.0.0.1:8765` | where the desktop finds the server |
| `.env` | `STT_PROVIDER` | `deepgram` | `deepgram`, `groq` or `whisper` (local) |
| `.env` | `LISTENER_SILENCE_MS` | `700` | pause before the answer is revealed |
| `.env` | `QUICK_PRELOAD` | `on` | prepare the top quick button in the background |

## Project structure

```text
hikaro-interview-simulator/
├── capture/          # audio, screen and input capture; session runner (main.py); encrypted logs
├── stt/              # speech-to-text: Deepgram streaming, Groq Whisper, local faster-whisper, TTS
├── listener/         # AI Listener: question state, pauses, echo filter, conversation memory
├── answer/           # Answer agent: streaming client, ready answers, quick buttons, BM25 search
├── coach/            # Coach: sub-questions, stuck help, coding help, typing hints, hotkeys
├── code_testing/     # background Python / SQL test runner
├── screen_context/   # screen understanding and active-editor reader
├── panel/            # PyQt6 windows: practice panel, start window, mock interview, question bank
├── listener_server/  # FastAPI server: AI endpoints, speech proxy, practice features
├── prep/             # profile preparation: documents, GitHub repos, question bank
├── trainer/          # trainer portal API, encrypted storage, desktop client
├── static/           # trainer portal web page
├── tools/            # START_HERE menu, interview check, latency report, replay, log decrypt
├── packaging/        # PyInstaller spec, Inno Setup installer, build script
├── tests/            # 199 automated tests
└── docs/             # screenshots and configuration reference
```

## Testing

```bat
.venv\Scripts\python -m unittest discover -s tests -t .
```

199 tests cover the speech pipeline, Listener, answer drafting and ready answers, quick buttons, coach and code
runner, panel layout, trainer APIs, encrypted storage, exports, and an **end-to-end latency test** that runs the
real server with a simulated AI model. AI providers and Windows devices are mocked, so the suite also runs on Linux
(GitHub Actions runs it on every push).

## Privacy and security

- **Provider keys stay on the server**; the desktop uses only the server URL and an optional service token.
- **Stays on the student PC:** audio (WAV) and screen images; the session log is encrypted (Fernet, key protected by Windows DPAPI).
- **Uploaded to the trainer after the session:** the text event log (transcripts, answers, hints, editor text).
  Key presses are not recorded in password / login / payment windows.
- **Sent to the AI provider during the session:** transcript context, compact profile facts, editor text, and a
  downscaled screenshot only when the screen text is not enough.
- Only public GitHub repositories are read for preparation; their code is never executed.
- Server-side profiles and logs are encrypted at rest.

See [SECURITY.md](SECURITY.md) to report a vulnerability.

## Limitations

- Windows only (WASAPI audio, UI Automation, DPAPI).
- The code runner uses a temporary folder and a timeout; it is **not a security sandbox** - run it on a practice PC.
- Code execution supports Python and SQLite SQL; Excel formulas are coached but not run.
- Editor reading is best-effort and depends on the editor's UI Automation support.
- Group-discussion speaker separation needs Deepgram (not available with local whisper).

## Roadmap

- [ ] Real sandbox for the code runner (container / restricted process)
- [ ] More languages in the code runner (Java, C++, JavaScript)
- [ ] macOS support
- [ ] Progress view for students across sessions
- [ ] Hosted trainer portal with multiple trainers

## Contributing

Contributions are welcome - see [CONTRIBUTING.md](CONTRIBUTING.md) and the
[Code of Conduct](CODE_OF_CONDUCT.md). Please open an issue before a large change.

## License

Released under the [MIT License](LICENSE).

## Author

**Omkar Raj**

- GitHub: [@YOUR_GITHUB_USERNAME](https://github.com/YOUR_GITHUB_USERNAME)
- LinkedIn: [your LinkedIn profile](https://www.linkedin.com/in/YOUR_LINKEDIN)

If this project helped you, consider giving it a ⭐.
