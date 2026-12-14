r"""Interview Check: one run, everything green before a practice session.

  python tools\interview_check.py        (START_HERE.bat -> Interview check)

Checks: AI server and keys, prepared profile, AI answer speed (time to first word), screen reading,
and on Windows the real audio path: a test sentence is spoken through the speakers and must be
transcribed from system audio; if the microphone also hears it, you are using speakers (echo) and
should wear headphones; then you say a sentence to check the microphone.
"""
import json, os, shutil, subprocess, sys, tempfile, threading, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
URL = os.getenv('LISTENER_API_URL', 'http://127.0.0.1:8765').rstrip('/')
TEST_SENTENCE = 'This is a practice audio check. Can you hear me clearly?'
TEST_WORDS = {'practice', 'audio', 'check', 'hear', 'clearly'}
OK, WARN, FAIL = 'OK', 'WARN', 'FAIL'


def _get(path, timeout=5):
    with urllib.request.urlopen(URL + path, timeout=timeout) as r: return json.loads(r.read().decode())


def _post(path, payload, timeout=30):
    req = urllib.request.Request(URL + path, data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'}, method='POST')
    return urllib.request.urlopen(req, timeout=timeout)


def check_server():
    try: info = _get('/health')
    except Exception as exc: return FAIL, f'AI server not running ({exc.__class__.__name__}). Start START_HERE.bat.', None
    stt = os.getenv('STT_PROVIDER', 'deepgram')
    problems = []
    if not info.get('configured'): problems.append('AI key missing')
    if stt == 'deepgram' and not info.get('deepgram_configured'): problems.append('Deepgram key missing')
    if stt == 'groq' and not info.get('groq_configured', info.get('provider') == 'groq'): problems.append('Groq key missing')
    name = 'Claude' if info.get('provider') == 'claude' else 'Groq'
    if problems: return FAIL, f'{name} server running, but: ' + ', '.join(problems) + ' (START_HERE -> Settings).', info
    return OK, f"{name} ({info.get('answer_model') or info.get('main_model')}), speech-to-text: {stt}.", info


def check_profile():
    try: p = _get('/practice/profile')
    except Exception as exc: return WARN, f'Could not read the profile ({exc.__class__.__name__}).'
    if not p.get('prepared'): return WARN, 'No profile yet: START_HERE -> Prepare my profile (resume, JD, projects).'
    return OK, f"{p.get('role') or 'role not set'} · {p.get('prepared_question_count', 0)} prepared answers · {p.get('repository_count', 0)} project(s) · {len(p.get('documents') or [])} document(s)."


def check_answer_speed(question='What is a primary key in SQL?', warn_ms=2000, fail_ms=5000):
    started = time.monotonic(); first = None; text = ''
    try:
        with _post('/answer/stream', {'question': question, 'classification': {'speech_type': 'new_question', 'difficulty': 'easy'}, 'context': {}}, timeout=60) as r:
            for raw in r:
                line = raw.decode('utf-8', errors='replace').strip()
                if not line.startswith('data:') or line[5:].strip() == '[DONE]': continue
                packet = json.loads(line[5:].strip())
                if packet.get('type') in ('text', 'draft'):
                    if first is None: first = int((time.monotonic() - started) * 1000)
                    if packet['type'] == 'text': text += packet.get('text', '')
                elif packet.get('type') == 'error': return FAIL, 'AI error: ' + packet.get('message', '')[:200]
    except Exception as exc:
        return FAIL, f'AI request failed: {exc}'
    if first is None: return FAIL, 'The AI returned no answer.'
    status = OK if first <= warn_ms else WARN if first <= fail_ms else FAIL
    return status, f'First word after {first} ms' + ('' if status == OK else ' (slow - check the internet connection or choose a faster setting)') + (f'. "{text.strip().splitlines()[0][:70]}"' if text.strip() else '')


def check_screen():
    try:
        import mss
        from PIL import Image
        from answer.payload import screen_attachment
        folder = tempfile.mkdtemp(prefix='check_'); path = os.path.join(folder, 'screen.jpg')
        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[1]); Image.frombytes('RGB', shot.size, shot.rgb).save(path, 'JPEG', quality=80)
        attachment = screen_attachment(path); shutil.rmtree(folder, ignore_errors=True)
        with _post('/screen/describe', {'screen': attachment, 'window': {'title': 'Interview check'}}, timeout=40) as r: result = json.loads(r.read().decode())
    except Exception as exc:
        return FAIL, f'Screen reading failed: {exc}'
    if result.get('metrics') is None and not result.get('screen_context'):
        return WARN, 'Screen reading is off for this AI provider (Groq has no production image model).'
    return OK, 'Screen read: ' + (result.get('screen_context') or 'nothing interview-related on screen right now')[:90]


def speak(sentence):
    """Speak through the default speakers with Windows' built-in voice."""
    from stt.tts import speak as say
    say(sentence)


def level_of(pcm16):
    """Peak level (0..1) of 16-bit PCM audio."""
    try:
        import numpy as np
        a = np.frombuffer(pcm16, dtype=np.int16)
        return float(np.abs(a).max()) / 32768.0 if len(a) else 0.0
    except Exception:
        return 0.0


def heard(texts, words=TEST_WORDS, minimum=2):
    joined = ' '.join(texts).lower()
    return sum(1 for w in words if w in joined) >= minimum


def check_audio(say_seconds=6, ask=input):
    """Windows only: speakers -> system audio transcript, echo into the microphone, and the microphone."""
    if os.name != 'nt': return [(WARN, 'Audio check runs on Windows only.')]
    sys.path.insert(0, os.path.join(ROOT, 'capture'))
    try:
        from dotenv import load_dotenv; load_dotenv(os.path.join(ROOT, '.env'))
        from session_log import SessionLog
        from audio import start_audio
        from stt.config import STTConfig
        from stt.stt_manager import STTManager
    except Exception as exc:
        return [(FAIL, f'Audio modules not available: {exc}')]
    folder = tempfile.mkdtemp(prefix='interview_check_')
    log = SessionLog(folder, 'CHECK'); texts = {'interviewer': [], 'candidate': []}; lock = threading.Lock()
    def on_text(ev):
        if ev.get('marker') or not ev.get('text'): return
        with lock: texts[ev['speaker']].append(ev['text'])
    results = []
    try:
        cfg = STTConfig.from_env(); cfg.validate()
        pa, streams = start_audio(log, os.path.join(folder, 'audio'))
        stt = STTManager(streams, log, cfg, callback=on_text)
        peak = {'value': 0.0, 'measure': False}
        for inp in stt.inputs:
            if inp.speaker != 'candidate': continue
            original = inp.get_chunk
            def measured(timeout=0.15, _orig=original):
                item = _orig(timeout)
                if item and peak['measure']: peak['value'] = max(peak['value'], level_of(item[1]))
                return item
            inp.get_chunk = measured
        stt.start()
        time.sleep(2.0)                                        # let the speech-to-text connections open
        print('  Playing a test sentence through your speakers / headphones (keep the volume up)...')
        speak(TEST_SENTENCE); time.sleep(3.0)
        with lock: system_heard, mic_heard = list(texts['interviewer']), list(texts['candidate'])
        if heard(system_heard): results.append((OK, f'Other side (system audio) heard: "{" ".join(system_heard)[:80]}"'))
        else: results.append((FAIL, 'The test sentence was not transcribed from system audio. Is the volume muted, or the wrong output device selected?'))
        if heard(mic_heard): results.append((WARN, 'Echo: your MICROPHONE also heard the speakers. Wear headphones (the app filters echo, but headphones are reliable).'))
        else: results.append((OK, 'No echo: the microphone did not pick up the speakers.'))
        with lock: texts['candidate'].clear()
        ask(f'  Now say a sentence into your microphone, e.g. "My name is ... and I work with Python". Press Enter, then speak for {say_seconds} s: ')
        peak['measure'] = True; time.sleep(say_seconds + 2); peak['measure'] = False
        level = int(peak['value'] * 100)
        if level < 3: results.append((FAIL, f'Microphone level {level}% - almost silent. Check the input device / mute in Windows sound settings.'))
        elif level < 12: results.append((WARN, f'Microphone level {level}% - quiet. Speak closer or raise the input volume.'))
        else: results.append((OK, f'Microphone level {level}%.'))
        with lock: mic = list(texts['candidate'])
        if mic: results.append((OK, f'Microphone heard you: "{" ".join(mic)[:80]}"'))
        else: results.append((FAIL, 'Nothing was transcribed from the microphone. Check the input device and level in Windows sound settings.'))
        stt.stop(); stt.join(timeout=10)
        for s in streams: s.stop()
        for s in streams: s.join(timeout=5)
        pa.terminate()
    except Exception as exc:
        results.append((FAIL, f'Audio check failed: {exc}'))
    finally:
        try: log.close()
        except Exception: pass
        shutil.rmtree(folder, ignore_errors=True)
    return results


def main(ask=input):
    try:
        from dotenv import load_dotenv; load_dotenv(os.path.join(ROOT, '.env'))
    except ImportError: pass
    print('\n=== Interview check ===')
    rows = []
    status, msg, info = check_server(); rows.append(('AI server + keys', status, msg))
    if info is not None:
        rows.append(('Profile', *check_profile()))
        print('  Testing AI answer speed...'); rows.append(('AI answer speed', *check_answer_speed()))
        print('  Testing screen reading...'); rows.append(('Screen reading', *check_screen()))
        for status, msg in check_audio(ask=ask): rows.append(('Audio', status, msg))
    print()
    for name, status, msg in rows:
        print(f'  [{status:4s}] {name:17s} {msg}')
    bad = [r for r in rows if r[1] == FAIL]; warn = [r for r in rows if r[1] == WARN]
    print('\n  ' + ('All green - ready to practise.' if not bad and not warn else f'{len(bad)} problem(s), {len(warn)} warning(s) - see above.'))
    print('  Hotkeys: Ctrl+Shift+A answer now · Ctrl+Shift+S solve screen · Ctrl+Shift+H hide/show · Ctrl+Enter send chat · F8/F9/F10')
    return rows


if __name__ == '__main__':
    main()
