# Configuration reference

Hikaro Interview Simulator reads two settings files. Create them by copying the examples:

```bat
copy .env.example .env
copy listener_server\.env.example listener_server\.env
```

The **settings menu** (`START_HERE.bat` -> option 11) changes the provider, keys and model choice without editing files.

> Provider API keys go **only** in `listener_server/.env` (the server). The desktop `.env` never holds keys.

## Server - `listener_server/.env`

| Setting | Default | Meaning |
|---|---|---|
| `AI_PROVIDER` | `claude` | AI provider: claude (default, recommended) or groq (testing with a Groq API key) |
| **Groq (only when AI_PROVIDER=groq, or when the desktop uses STT_PROVIDER=groq)** | | |
| `GROQ_API_KEY` | `-` | Groq API key |
| `GROQ_FAST_MODEL` | `openai/gpt-oss-20b` | Groq model for the Listener and draft line |
| `GROQ_MAIN_MODEL` | `openai/gpt-oss-120b` | Groq model for full answers and coaching |
| `GROQ_VISION_MODEL` | `-` | Image model for screen understanding (Groq's vision models are preview models; empty = screen off) |
| `GROQ_STT_MODEL` | `whisper-large-v3-turbo` | Groq Whisper model for STT_PROVIDER=groq |
| `GROQ_MAX_OUTPUT_TOKENS` | `2048` | Groq rate limits are low; replies are capped to keep requests small |
| `ANTHROPIC_API_KEY` | `your_anthropic_key_here` | Anthropic API key |
| `DEEPGRAM_API_KEY` | `your_deepgram_key_here` | Deepgram API key (live speech-to-text) |
| `LISTENER_SERVER_TOKEN` | `-` | Shared service token; set the same value in the desktop .env for a remote server |
| `LISTENER_MODEL` | `claude-haiku-5-5` | Default models: Haiku 5.5 for classification + the first line, Opus 5.5 (fast mode) for the full answer and Coach. Sonnet 5.5 (claude-sonnet-5-5) is the cheaper option. |
| `ANSWER_FAST_MODEL` | `claude-haiku-5-5` | Model for the first (draft) answer line |
| `ANSWER_MODEL` | `claude-opus-5-5` | Model for the full answer and quick buttons |
| `ANSWER_STRONG_MODEL` | `claude-opus-5-5` | Model for F9 stronger retry |
| `COACH_MODEL` | `claude-opus-5-5` | Model for coaching and coding help |
| `COACH_STRONG_MODEL` | `claude-opus-5-5` | Model for stronger coaching retries |
| `EFFORT_EASY` | `low` | Thinking depth (these models always think; effort controls how much). It adapts automatically to the Listener's live difficulty judgement for each question, in any round. F9 retries think harder. |
| `EFFORT_MEDIUM` | `low` | Thinking effort for medium questions |
| `EFFORT_HARD` | `medium` | Thinking effort for hard questions |
| `EFFORT_TRAP` | `medium` | Thinking effort for trap questions |
| `STRONG_EFFORT` | `high` | Thinking effort for F9 retries |
| `CODING_EFFORT` | `medium` | Thinking effort for coding help |
| `SCREEN_MODEL` | `claude-haiku-5-5` | Background screen understanding (one short description when the screen settles) |
| `CLAUDE_CACHE_TTL` | `1h` | Prompt-cache lifetime for system prompt + candidate profile: 1h (a session pays the cache write once) or 5m |
| `CLAUDE_FAST_MODE` | `true` | Opus 5.5 fast mode (about 2.5x faster output, premium price). Falls back to standard speed on its rate limit. |
| `CLAUDE_REFUSAL_FALLBACKS` | `true` | Server-side refusal fallbacks on Opus 5.5 / Sonnet 5.5 |
| `CLAUDE_OVERLOAD_FALLBACK_MODEL` | `claude-sonnet-5-5` | Used for the last retry when the main model is overloaded (503/529) |
| `PREP_MODEL` | `claude-sonnet-5-5` | Pre-session preparation |
| `PREP_EFFORT` | `medium` | Thinking effort for profile preparation |
| `PREP_TIMEOUT_SECONDS` | `300` | Per-request timeout for preparation calls (seconds) |
| `TRAINER_ADMIN_TOKEN` | `replace-with-a-long-random-token` | Trainer portal. Set a long random secret before exposing the server. |
| `TRAINER_ENCRYPTION_KEY` | `-` | Optional persistent encryption key; if omitted, a local key file is generated on first run. (optional, commented out) |
| `TRAINER_DB_PATH` | `../trainer/trainer.sqlite3` | Trainer database file |
| `TRAINER_ENCRYPTION_KEY_FILE` | `../trainer/storage.key` | Generated encryption key file (back it up) |

## Desktop app - `.env`

| Setting | Default | Meaning |
|---|---|---|
| `LISTENER_API_URL` | `http://127.0.0.1:8765` | Desktop connects to your own server; provider keys are NOT stored here. |
| `LISTENER_SERVER_TOKEN` | `-` | Optional shared service token for a remotely hosted server |
| `STT_PROXY_URL` | `ws://127.0.0.1:8765/stt/stream` | Server WebSocket for live speech-to-text |
| `STT_MODEL` | `nova-3` | Deepgram model |
| `STT_LANGUAGE` | `multi` | Multilingual English/Hindi/Hinglish transcription |
| `STT_INTERIM_RESULTS` | `true` | Live partial transcripts (needed for early answers) |
| `STT_PUNCTUATION` | `true` | Add punctuation |
| `STT_SMART_FORMAT` | `true` | Format numbers, dates etc. |
| `STT_ENDPOINTING_MS` | `300` | Silence (ms) that ends a spoken segment |
| `STT_RECONNECT_MAX_SECONDS` | `20` | Longest wait between reconnect attempts |
| `STT_RECONNECT_ATTEMPTS` | `0` | 0 means retry indefinitely |
| `STT_CUSTOM_VOCAB` | `Python;PostgreSQL;PyTorch;scikit-learn` | Add project/JD vocabulary separated by semicolons |
| `TRAINER_API_URL` | `http://127.0.0.1:8765` | Trainer portal and pre-session context fetch/upload |
| `LISTENER_SILENCE_MS` | `700` | Silence (ms) after the interviewer stops before the answer is revealed |
| **Listener timing** | | |
| `LISTENER_NO_START_MS` | `5000` | Silence (ms) after a question before "start with" help appears if the student has not begun |
| `LISTENER_STUCK_PAUSE_MS` | `2700` | Pause (ms) mid-answer before the Coach checks whether the student is stuck |
| **Speech-to-text extras** | | |
| `STT_PROVIDER` | `deepgram` | deepgram (cloud streaming via the server proxy), whisper (local faster-whisper; pip install -r requirements-whisper.txt) or groq (Groq Whisper via the server, needs GROQ_API_KEY in listener_server/.env; no live partial transcripts) |
| `STT_DIARIZE` | `true` | Separate voices on the interviewer stream (group discussions) |
| `STT_LOW_CONFIDENCE` | `0.65` | Below this recognition confidence the panel suggests: Ask "Sorry, could you please repeat that?" |
| `STT_WHISPER_MODEL` | `small` | Local whisper settings (only when STT_PROVIDER=whisper) |
| `STT_WHISPER_DEVICE` | `auto` | auto / cpu / cuda |
| `STT_WHISPER_COMPUTE_TYPE` | `int8` | Precision for local whisper (int8 is fastest on CPU) |
| `STT_WHISPER_INTERIM` | `false` | Partial results from local whisper (slower PCs: false) |
| **Coach** | | |
| `COACH_TYPING_STALL_SECONDS` | `2.5` | Typing hint after this many seconds of no typing in a coding round, at most once per cooldown |
| `COACH_TYPING_COOLDOWN_SECONDS` | `15` | Minimum seconds between typing hints |
| `COACH_GD_COOLDOWN_SECONDS` | `12` | Group discussion: suggest a new point at most every N seconds |
| `PRACTICE_PYTHON` | `-` | Python used for background code checks (needed for the packaged .exe if python is not on PATH) |
| **Local session log** | | |
| `LOCAL_LOG_ENCRYPTION` | `true` | Encrypt the session log on this PC (key protected by Windows DPAPI) |
| **Real-time speed** | | |
| `STT_DOWNSAMPLE` | `true` | Send 16 kHz mono to speech-to-text (6x less upload than 48 kHz stereo; same accuracy for speech) |
| `STT_UTTERANCE_END_MS` | `1000` | Deepgram end-of-speech signal after this much silence (used to time the pause precisely) |
| `ANSWER_PREDICTION` | `auto` | Follow-up prediction: auto (keeps running only while its answers get used) \| on \| off |
| `QUICK_PRELOAD` | `on` | Quick buttons: prepare the top recommended button in the background after each answer (on/off) |
| `HOTKEY_ACTION1` | `-` | Hotkeys for quick buttons 1-5 (pynput format), default <ctrl>+<shift>+1 ... 5 (optional, commented out) |
| `CODE_READER_ALL_WINDOWS` | `false` | Read the editor only in coding windows (editors, terminals, coding sites). true = always read |
| `LISTENER_MIN_PARTIAL_WORDS` | `3` | Minimum words before a partial question is classified (999 = classify final questions only; saves requests on rate-limited providers such as Groq) |
| `ECHO_FILTER` | `true` | Ignore "student" speech that is really the interviewer heard through the speakers (use headphones if possible) |

## Hotkeys

Hotkeys use the pynput format and can be changed in the desktop `.env`:
`HOTKEY_ANSWER` (default `<ctrl>+<shift>+a`), `HOTKEY_SOLVE` (`<ctrl>+<shift>+s`), `HOTKEY_TOGGLE` (`<ctrl>+<shift>+h`),
`HOTKEY_ACTION1` ... `HOTKEY_ACTION5` (`<ctrl>+<shift>+1` ... `5`).
