# How to run (and test with a Groq API key)

## The simple way (Windows)
1. Install **Python 3.12** from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"**.
2. Get the API keys for the fast setup (both are paid, pay-as-you-go):
   * **Anthropic (Claude)**: https://platform.claude.com -> add a little credit -> **API keys** -> create (starts with `sk-ant-`).
   * **Deepgram (live transcription)**: https://console.deepgram.com -> **API Keys** -> create.
   (Only want a free trial run? Choose Groq instead; it works but is much slower.)
3. Double-click **`START_HERE.bat`**.
   * The first time, it installs everything (5-10 minutes), asks **1 Claude + Deepgram** or **2 Groq**, and asks for the keys once.
   * It starts the AI server by itself (a second window opens; leave it open).
4. Choose from the menu:
   * **Practise:** 1 Start practice session (one click) · 2 Mock interview (the AI interviewer speaks each question,
     you answer by voice or typing, then get feedback and a better answer) · 3 Mock interview with the questions you
     were really asked.
   * **Prepare:** 4 Prepare my profile (resume, role, **my level: Beginner / Intermediate / Advanced**, job description,
     instructions, GitHub projects, documents) · 5 Tailor my resume to the job + "gaps to prepare for" ·
     6 Interview check (AI, screen, speakers, microphone level, echo). Aim for all green.
   * **Review:** 7 Question bank (every question asked + the answer to practise, and a mock with them) ·
     8 Export my last session (Markdown + a printable page: "Save as PDF").
   * 9 Quick AI test · 10 Trainer portal (logs, AI notes, export) · 11 Settings · 12 Exit.

**During a session**

| Key | Action |
|---|---|
| Ctrl+Shift+A | Answer the latest question now |
| Ctrl+Shift+S | Screenshot -> solve the coding/technical problem on screen (approach, code, tests run) |
| Ctrl+Shift+H | Hide / show the practice panel (recorded in the session log) |
| Ctrl+Shift+1 … 5 | Quick buttons 1-5 under the answer (Explain simply, More detail, 3 recommended) |
| Ctrl+Enter | In the panel: send the typed chat ("make it shorter"), or answer now if the box is empty |
| F8 / F9 / F10 | Stuck - fresh answer / stronger retry / shorter |

**Quick buttons** (above the chat box, change with every question): `1 Explain simply` and `2 More detail` are always
there; `3-5` are recommended for this question (concept: real-life example / code example / technical; project:
example from my project / why I chose it / challenges; HR: STAR / personal / more confident; coding: line by line /
dry run / edge cases; SQL, system design and group discussion have their own). Amber extras: `What is <term>?`
(Beginner level) and `Q: <likely next question>` with its answer ready. Each result opens as a tab next to
**Answer**; button 3 is prepared in the background, so it usually opens instantly. Every answer stays 2-5 short lines.
You rarely need to click: a new question always switches back to **Answer** by itself, and when the interviewer
asks for a button out loud ("give me a code example of this", "iska code example dikhao", "compare it", "explain in
simple words"), the app answers by itself - instantly when that button was already prepared.

5. **Settings (menu 11)** - change anything without editing files:
   AI provider (Claude / Groq), speech-to-text (Deepgram / Groq), the Anthropic, Deepgram or Groq key on its own,
   answer quality vs cost (Opus fast / Sonnet / Haiku), and **Check all keys online** (free). When you go back,
   the AI server restarts by itself with the new settings.

**Use headphones.** With speakers, the microphone also hears the interviewer. The app filters that echo out of the
student transcript, but headphones are more reliable, especially when you and the interviewer talk at the same time.

**Coding rounds:** open the problem (LeetCode, HackerRank, an editor...). When a coding problem appears on screen, the app reads the statement, the example test cases and the starter code, shows a one-line approach within about a second, then the full solution, and runs it against the test cases in the background (✓/✗ with got vs expected). Python and SQL are executed; other languages are explained but not run.

That's all. The rest of this page is the manual way and background details.

---

There are two parts:

* **Server** (`listener_server`): holds the AI keys, talks to the AI, hosts the trainer portal. Runs on any PC (Windows, Mac or Linux).
* **Student app** (`capture/main.py`, started with `run.bat`): captures audio and screen and shows the practice panel. **Windows only.**

You can test the AI pipeline **without the Windows app** using the replay tool (Part A), then run a full practice session on Windows (Part B).

Install **Python 3.11 or 3.12 (64-bit)** and tick "Add python.exe to PATH". The commands below are for Windows Command Prompt; on Mac/Linux use `source .venv/bin/activate` instead of `.venv\Scripts\activate`.

---

## Step 0 - Get a Groq API key
1. Sign in at https://console.groq.com and open **API Keys**, then **Create API Key**.
2. Copy the key (starts with `gsk_`). Keep it private: it only goes into `listener_server\.env` on the server, never into the student app.

## Step 1 - Start the server with Groq
Open a Command Prompt in the extracted `interview-simulator` folder:
```bat
cd listener_server
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
notepad .env
```
In `.env` set:
```
AI_PROVIDER=groq
GROQ_API_KEY=gsk_...your key...
TRAINER_ADMIN_TOKEN=any-long-random-text
```
Start it (leave this window open):
```bat
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```
Check http://127.0.0.1:8765/health in a browser: it should show `"provider": "groq"` and `"configured": true`.
(Next time, just run `listener_server\run_server.bat`.)

## Part A - Test the AI pipeline without capture (any PC)
Open a **second** Command Prompt in the `interview-simulator` folder:
```bat
python -m venv .venv-test
.venv-test\Scripts\activate
pip install python-dotenv numpy cryptography
set ANSWER_PREDICTION=off
python tools\replay_session.py --script tests\data\replay_example.json --tail 15
```
This replays a short mock interview (a technical question, an "okay nice", a follow-up and "tell me about yourself") through the real Listener and Answer agents and the server. It prints the latency summary at the end:
`first_word_after_speech_end_ms` is the time from the interviewer stopping to the first answer word.
Add `--coach` to include Coach requests, and `--context practice_context.json` to use a prepared profile.
You can write your own script in the same JSON format.

## Part B - Full practice session (Windows)
1. In the `interview-simulator` folder run `run.bat` once. It installs the student app and creates `.env`.
   Close the start window, then edit `.env`:
   ```
   STT_PROVIDER=groq
   ANSWER_PREDICTION=off
   ```
   (`STT_PROVIDER=groq` sends each finished utterance to Groq Whisper through your server, so no Deepgram key is needed.)
2. Open http://127.0.0.1:8765/trainer, enter your `TRAINER_ADMIN_TOKEN`, and click **Create session code**.
   Optional: fill in role, JD and a short background, then **Prepare candidate**. With Groq, keep inputs small: preparing with GitHub repositories is likely to exceed Groq's per-minute token limit.
3. Run `run.bat` again, type the session code in the start window and press **Start practice session**.
4. **Wear headphones.** The interviewer's voice is your PC's speaker audio (Zoom/Meet, or a mock-interview video playing on the PC); the student's voice is the microphone.
5. Close the panel to end the session. The encrypted log is saved under `sessions\` and uploaded to the trainer portal.
6. Latency report for that session:
   ```bat
   .venv\Scripts\python tools\latency_report.py sessions\<date>_<code>\events.jsonl.gz.enc
   ```

## What to expect with Groq (testing, not the final setup)
| | Groq test setup | Planned setup (Claude + Deepgram) |
|---|---|---|
| Speech-to-text | One request per finished utterance, so no partial transcripts. The answer starts after the interviewer finishes; expect roughly 1.5-3 s to the first word | Live partial transcripts; the answer is usually ready at the 0.7 s pause |
| Rate limits | Low: Groq's plan page lists about 30 requests and 8K tokens per minute for gpt-oss models, and 20 requests per minute for Whisper. Keep sessions short; the server waits and retries on 429 | Much higher |
| Screen understanding | Off, unless you set `GROQ_VISION_MODEL` to a Groq vision model (currently preview models only) | On |
| Prompt caching, fast mode, cache warm-up | Not available (silently skipped) | On |
| Answer quality | gpt-oss models; quality differs from Claude | Claude Opus/Sonnet/Haiku 5.5 |
| Cost | Whisper bills each request as at least 10 s | |

If you hit rate limits, also set `LISTENER_MIN_PARTIAL_WORDS=999` in the student `.env` (classify final questions only).
To switch to the recommended Claude + Deepgram setup later: set `AI_PROVIDER=claude` and `ANTHROPIC_API_KEY` (and `DEEPGRAM_API_KEY`) in `listener_server\.env`, and `STT_PROVIDER=deepgram` in the student `.env`.

## Troubleshooting
* `/health` shows `"configured": false`: `GROQ_API_KEY` is missing in `listener_server\.env`. Restart the server after editing.
* `Groq API error 401`: the key is wrong. `429`: rate limit reached; wait a minute or shorten the session.
* `Trainer session validation failed`: the server is not running, or the session code is wrong or expired.
* No interviewer transcript: the interviewer must play through the default speakers/headphones (Windows sound settings).
* Run the tests: `pip install -r requirements.txt -r listener_server\requirements.txt` then `python -m unittest discover -s tests -t .`
