"""One-click helper used by START_HERE.bat: setup, settings, server start, menu.

No manual .env editing:
  * first run: choose the AI and enter the API keys once;
  * Settings: change the AI provider, the speech-to-text provider, any single API key, or answer
    quality vs cost; check every key online; the AI server restarts by itself to apply changes;
  * starts the AI server in its own window and waits until it is ready;
  * creates a practice session code automatically and runs the quick test or a practice session.
"""
import json, os, secrets, subprocess, sys, time, urllib.error, urllib.request, webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_DIR = os.path.join(ROOT, 'listener_server')
SERVER_ENV = os.path.join(SERVER_DIR, '.env')
APP_ENV = os.path.join(ROOT, '.env')
URL = 'http://127.0.0.1:8765'
PY = sys.executable

KEYS = {  # name: (label, prefix, where to get it)
    'ANTHROPIC_API_KEY': ('Anthropic (Claude) API key', 'sk-ant-', 'https://platform.claude.com -> API keys'),
    'DEEPGRAM_API_KEY': ('Deepgram API key', '', 'https://console.deepgram.com -> API Keys'),
    'GROQ_API_KEY': ('Groq API key', 'gsk_', 'https://console.groq.com -> API Keys'),
}
QUALITY = {  # preset: (label, server settings)
    'best': ('Best + fastest: Claude Opus 5.5 fast mode (highest cost)',
             {'ANSWER_MODEL': 'claude-opus-5-5', 'COACH_MODEL': 'claude-opus-5-5', 'CLAUDE_FAST_MODE': 'true'}),
    'balanced': ('Balanced: Claude Sonnet 5.5 (about half the cost)',
                 {'ANSWER_MODEL': 'claude-sonnet-5-5', 'COACH_MODEL': 'claude-sonnet-5-5', 'CLAUDE_FAST_MODE': 'false'}),
    'cheap': ('Cheapest for testing: Claude Haiku 5.5 (lowest cost, simpler answers)',
              {'ANSWER_MODEL': 'claude-haiku-5-5', 'COACH_MODEL': 'claude-haiku-5-5', 'CLAUDE_FAST_MODE': 'false'}),
}


# ---------- .env helpers ----------
def read_env(path):
    values = {}
    if os.path.exists(path):
        for line in open(path, encoding='utf-8'):
            if '=' in line and not line.lstrip().startswith('#'):
                k, v = line.split('=', 1); values[k.strip()] = v.strip()
    return values


def set_env(path, updates):
    """Set KEY=value lines in a .env file (replace existing keys, append new ones)."""
    lines = open(path, encoding='utf-8').read().splitlines() if os.path.exists(path) else []
    done = set(); out = []
    for line in lines:
        key = line.split('=', 1)[0].strip() if '=' in line and not line.lstrip().startswith('#') else None
        if key in updates: out.append(f'{key}={updates[key]}'); done.add(key)
        else: out.append(line)
    out += [f'{k}={v}' for k, v in updates.items() if k not in done]
    with open(path, 'w', encoding='utf-8') as f: f.write('\n'.join(out) + '\n')


def ensure_env_files():
    for target, example in ((SERVER_ENV, os.path.join(SERVER_DIR, '.env.example')), (APP_ENV, os.path.join(ROOT, '.env.example'))):
        if not os.path.exists(target) and os.path.exists(example):
            with open(example, encoding='utf-8') as src, open(target, 'w', encoding='utf-8') as dst: dst.write(src.read())
    server = read_env(SERVER_ENV)
    token = server.get('TRAINER_ADMIN_TOKEN', '')
    if not token or token.startswith('replace-'): set_env(SERVER_ENV, {'TRAINER_ADMIN_TOKEN': secrets.token_urlsafe(24)})


def mask(value):
    value = (value or '').strip()
    if not value or value.startswith('your_'): return 'not set'
    return value[:7] + '…' + value[-4:] if len(value) > 14 else 'set'


def has_key(name):
    value = read_env(SERVER_ENV).get(name, '').strip()
    prefix = KEYS[name][1]
    return bool(value) and not value.startswith('your_') and (not prefix or value.startswith(prefix))


# ---------- settings ----------
def current():
    server, app = read_env(SERVER_ENV), read_env(APP_ENV)
    quality = next((k for k, (_, v) in QUALITY.items() if server.get('ANSWER_MODEL') == v['ANSWER_MODEL']), 'best')
    return {'ai': server.get('AI_PROVIDER', 'claude') or 'claude', 'stt': app.get('STT_PROVIDER', 'deepgram') or 'deepgram',
            'quality': quality, 'keys': {k: mask(server.get(k)) for k in KEYS}}


def needed_keys(ai=None, stt=None):
    c = current(); ai = ai or c['ai']; stt = stt or c['stt']
    need = []
    if ai == 'claude': need.append('ANTHROPIC_API_KEY')
    if ai == 'groq' or stt == 'groq': need.append('GROQ_API_KEY')
    if stt == 'deepgram': need.append('DEEPGRAM_API_KEY')
    return need


def missing_keys():
    return [k for k in needed_keys() if not has_key(k)]


def set_key(name, ask=input):
    label, prefix, where = KEYS[name]
    print(f'\nPaste your {label} (from {where}).' + (f' It starts with {prefix}' if prefix else ''))
    key = ask(f'{label}: ').strip().strip('"').strip()
    if not key: print('Not changed.'); return False
    if prefix and not key.startswith(prefix):
        print(f'That does not look like a {label} (it should start with {prefix}). Not changed.'); return False
    set_env(SERVER_ENV, {name: key}); print('Saved.')
    return True


def set_ai(ai):
    set_env(SERVER_ENV, {'AI_PROVIDER': ai})
    set_env(APP_ENV, {'ANSWER_PREDICTION': 'auto' if ai == 'claude' else 'off'})


def set_stt(stt):
    updates = {'STT_PROVIDER': stt}
    if stt == 'deepgram': updates['STT_PROXY_URL'] = 'ws://127.0.0.1:8765/stt/stream'
    set_env(APP_ENV, updates)


def set_quality(preset):
    set_env(SERVER_ENV, QUALITY[preset][1])


def check_key(name, value=None, timeout=10):
    """Free online check of one key. Returns (ok, message)."""
    value = value if value is not None else read_env(SERVER_ENV).get(name, '')
    if not value or value.startswith('your_'): return False, 'not set'
    if name == 'ANTHROPIC_API_KEY':
        req = urllib.request.Request('https://api.anthropic.com/v1/models', headers={'x-api-key': value, 'anthropic-version': '2023-06-01'})
    elif name == 'DEEPGRAM_API_KEY':
        req = urllib.request.Request('https://api.deepgram.com/v1/projects', headers={'Authorization': 'Token ' + value})
    else:
        req = urllib.request.Request('https://api.groq.com/openai/v1/models', headers={'Authorization': 'Bearer ' + value, 'User-Agent': 'interview-practice-assistant'})
    try:
        with urllib.request.urlopen(req, timeout=timeout): return True, 'works'
    except urllib.error.HTTPError as exc:
        return False, {401: 'rejected (wrong or revoked key)', 403: 'not allowed (check the key permissions)'}.get(exc.code, f'error {exc.code}')
    except Exception as exc:
        return False, f'could not connect ({exc.__class__.__name__}) - check the internet connection'


def first_run(ask=input):
    """Quick wizard when nothing is configured yet."""
    print('\nWhich AI should the app use?')
    print('  1  Claude + Deepgram  - FAST, best quality (recommended, paid APIs)')
    print('  2  Groq               - free test only, slower (no live transcription)')
    choice = ask('Choose 1 or 2: ').strip()
    if choice == '1': set_ai('claude'); set_stt('deepgram')
    elif choice == '2': set_ai('groq'); set_stt('groq')
    else: print('Please type 1 or 2.'); return False
    for name in needed_keys():
        if not has_key(name) and not set_key(name, ask): return False
    set_env(APP_ENV, {'PRACTICE_SETUP_DONE': 'yes'})
    return True


def configure(ask=input, force=False):
    """Make sure the app is set up. Returns True when every needed key is present."""
    ensure_env_files()
    if not force and read_env(APP_ENV).get('PRACTICE_SETUP_DONE') == 'yes' and not missing_keys(): return True
    if force or read_env(APP_ENV).get('PRACTICE_SETUP_DONE') != 'yes': return first_run(ask)
    for name in missing_keys():
        print(f'\nThe current setup needs the {KEYS[name][0]}.')
        if not set_key(name, ask): return False
    return True


def chosen_provider():
    return current()['ai'] if os.path.exists(SERVER_ENV) else ''


def show_settings():
    c = current()
    print('\nCurrent setup')
    print(f"  AI:              {'Claude' if c['ai'] == 'claude' else 'Groq (test)'}" + (f"  -  {QUALITY[c['quality']][0]}" if c['ai'] == 'claude' else ''))
    print(f"  Speech-to-text:  {'Deepgram (live, fast)' if c['stt'] == 'deepgram' else 'Groq Whisper (per sentence, slower)'}")
    for name, (label, _, _) in KEYS.items():
        used = ' (in use)' if name in needed_keys() else ''
        print(f"  {label + ':':30s} {c['keys'][name]}{used}")
    missing = missing_keys()
    if missing: print('  Missing for this setup: ' + ', '.join(KEYS[k][0] for k in missing))


def settings_menu(ask=input):
    """Returns True if anything changed (the server is then restarted by the caller)."""
    changed = False
    while True:
        show_settings()
        print('\n  1  AI provider (Claude / Groq)')
        print('  2  Speech-to-text (Deepgram / Groq)')
        print('  3  Change Anthropic (Claude) key')
        print('  4  Change Deepgram key')
        print('  5  Change Groq key')
        print('  6  Answer quality vs cost (Claude)')
        print('  7  Check all keys online')
        print('  8  Back (applies the changes)')
        choice = ask('\nChoose 1-8: ').strip()
        if choice == '1':
            pick = ask('  1 Claude (recommended)   2 Groq (free test): ').strip()
            if pick in ('1', '2'): set_ai('claude' if pick == '1' else 'groq'); changed = True
        elif choice == '2':
            pick = ask('  1 Deepgram (live, fast - recommended)   2 Groq Whisper (slower): ').strip()
            if pick in ('1', '2'): set_stt('deepgram' if pick == '1' else 'groq'); changed = True
        elif choice in ('3', '4', '5'):
            changed = set_key(['ANTHROPIC_API_KEY', 'DEEPGRAM_API_KEY', 'GROQ_API_KEY'][int(choice) - 3], ask) or changed
        elif choice == '6':
            for i, (k, (label, _)) in enumerate(QUALITY.items(), 1): print(f'  {i} {label}')
            pick = ask('  Choose 1-3: ').strip()
            if pick in ('1', '2', '3'): set_quality(list(QUALITY)[int(pick) - 1]); changed = True
        elif choice == '7':
            print('\nChecking keys (free, no tokens used)...')
            for name in KEYS:
                if read_env(SERVER_ENV).get(name, '').strip() and not read_env(SERVER_ENV).get(name, '').startswith('your_'):
                    ok, msg = check_key(name)
                    print(f"  {'OK ' if ok else 'BAD'}  {KEYS[name][0]}: {msg}")
        elif choice in ('8', '', 'b'):
            missing = missing_keys()
            if missing:
                print('Still missing: ' + ', '.join(KEYS[k][0] for k in missing) + '. Add it before going back.')
                continue
            return changed
        else:
            print('Please type a number from 1 to 8.')


# ---------- server ----------
def health(timeout=2):
    try:
        with urllib.request.urlopen(URL + '/health', timeout=timeout) as r: return json.loads(r.read().decode())
    except Exception:
        return None


def stop_server(wait_seconds=10):
    """Stop the AI server on port 8765 (one started by this tool or left open earlier)."""
    try:
        import psutil
    except ImportError:
        return False
    stopped = False
    for proc in psutil.process_iter(['cmdline']):
        cmd = ' '.join(proc.info.get('cmdline') or [])
        if 'uvicorn' in cmd and 'app:app' in cmd and '8765' in cmd:
            try: proc.terminate(); stopped = True
            except Exception: pass
    for _ in range(wait_seconds * 4):
        if not health(timeout=0.5): break
        time.sleep(0.25)
    return stopped


def start_server(wait_seconds=60, restart=False):
    info = health()
    if info and not restart and info.get('provider') == current()['ai']: return info
    if info:
        print('Restarting the AI server with the new settings ...' if restart else 'Restarting the AI server (its settings were different) ...')
        if not stop_server() and health():
            print('Could not stop the old server window. Close it (Ctrl+C), then choose the option again.'); return None
    print('Starting the AI server in a new window ...')
    cmd = [PY, '-m', 'uvicorn', 'app:app', '--host', '127.0.0.1', '--port', '8765']
    flags = getattr(subprocess, 'CREATE_NEW_CONSOLE', 0)
    subprocess.Popen(cmd, cwd=SERVER_DIR, creationflags=flags)
    for _ in range(wait_seconds * 2):
        time.sleep(0.5)
        info = health()
        if info: return info
    print('The server did not start. Look at the server window for the error.')
    return None


def describe_server(info):
    if not info: return
    if info.get('provider') == 'claude':
        print(f"AI server ready: Claude ({info.get('answer_model')}).")
    else:
        print(f"AI server ready: Groq test mode ({info.get('main_model')}).")
    if current()['stt'] == 'deepgram':
        print('Speech-to-text: Deepgram live.' if info.get('deepgram_configured') else 'Deepgram key missing - choose 4 (Settings).')
    else:
        print('Speech-to-text: Groq Whisper (per sentence, slower). For live speed choose Deepgram in Settings.')


def new_session_code():
    token = read_env(SERVER_ENV).get('TRAINER_ADMIN_TOKEN', '')
    body = json.dumps({'candidate_name': 'Test student', 'role': 'Practice', 'expiry_hours': 24}).encode()
    req = urllib.request.Request(URL + '/trainer/api/sessions', data=body, method='POST',
                                 headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token})
    with urllib.request.urlopen(req, timeout=10) as r: return json.loads(r.read().decode())['code']


# ---------- actions ----------
def quick_test():
    print('\nQuick AI test: a short mock interview is played through the AI (no microphone needed).')
    print('This takes about 40 seconds ...\n')
    script = os.path.join(ROOT, 'tests', 'data', 'replay_example.json')
    subprocess.call([PY, os.path.join(ROOT, 'tools', 'replay_session.py'), '--script', script, '--tail', '15',
                     '--out', os.path.join(ROOT, 'sessions_replay')], cwd=ROOT, env=dict(os.environ))
    print('\nKey number: first_word_after_speech_end_ms = time from the interviewer stopping to the first answer word.')


def practice_session():
    if os.name != 'nt':
        print('The practice session (microphone, speaker audio, panel) works on Windows only.'); return
    print('\nStarting a practice session. The panel will open.')
    print('Use HEADPHONES: with speakers, the microphone also hears the interviewer.')
    print('Hotkeys: Ctrl+Shift+A answer now · Ctrl+Shift+S solve screen · Ctrl+Shift+H hide/show · Ctrl+Enter send chat')
    print('Close the panel to finish.\n')
    subprocess.call([PY, os.path.join(ROOT, 'capture', 'main.py'), '--auto', '--stt', '--listener', '--answer', '--coach'], cwd=ROOT)


def prepare_profile():
    print('\nOpening "Prepare my profile" (resume, job description, GitHub projects, documents)...')
    subprocess.call([PY, '-m', 'panel.start_dialog', 'prepare'], cwd=ROOT)


def _open(path):
    try:
        if os.name == 'nt': os.startfile(path)
        else: webbrowser.open('file://' + path)
    except Exception: pass


def mock_interview(real=False):
    print('\nOpening the mock interview window. Questions are read out loud; answer by speaking or typing.')
    subprocess.call([PY, '-m', 'panel.mock_window'] + (['--real'] if real else []), cwd=ROOT)


def question_bank():
    subprocess.call([PY, '-m', 'panel.question_bank'], cwd=ROOT)


def tailor_resume():
    sys.path.insert(0, ROOT)
    from trainer.client import TrainerClient
    print('\nTailoring your resume to the job (from your profile). This takes about a minute...')
    try: md = TrainerClient(URL).tailor_resume()['markdown']
    except Exception as exc: print(f'Could not tailor: {exc}'); return
    path = os.path.join(ROOT, 'my_tailored_resume.md')
    with open(path, 'w', encoding='utf-8') as f: f.write(md)
    print(f'Saved: {path}  (includes "Gaps to prepare for" at the end)'); _open(path)


def latest_session_code():
    folder = os.path.join(ROOT, 'sessions')
    names = sorted(n for n in (os.listdir(folder) if os.path.isdir(folder) else []) if os.path.isdir(os.path.join(folder, n)) and '_' in n)
    return (names[-1].split('_', 2)[-1], os.path.join(folder, names[-1])) if names else (None, None)


def export_last_session():
    sys.path.insert(0, ROOT)
    from trainer.client import TrainerClient
    code, folder = latest_session_code()
    if not code: print('No session found yet.'); return
    client = TrainerClient(URL)
    try:
        md = client.export_session(code, 'md'); page = client.export_session(code, 'html')
    except Exception as exc: print(f'Could not export {code}: {exc}'); return
    md_path = os.path.join(folder, f'session_{code}.md'); html_path = os.path.join(folder, f'session_{code}.html')
    with open(md_path, 'w', encoding='utf-8') as f: f.write(md)
    with open(html_path, 'w', encoding='utf-8') as f: f.write(page)
    print(f'Exported:\n  {md_path}\n  {html_path}  (opens in the browser: "Save as PDF / Print")'); _open(html_path)


def interview_check():
    subprocess.call([PY, os.path.join(ROOT, 'tools', 'interview_check.py')], cwd=ROOT)


def menu():
    print('=' * 56); print('   AI Interview Practice'); print('=' * 56)
    if not configure(): return
    info = start_server(); describe_server(info)
    if not info: return
    actions = {'1': practice_session, '2': mock_interview, '3': lambda: mock_interview(real=True), '4': prepare_profile,
               '5': tailor_resume, '6': interview_check, '7': question_bank, '8': export_last_session, '9': quick_test,
               '10': lambda: webbrowser.open(URL + '/trainer')}
    while True:
        print('\n  --- Practise ---')
        print('   1  Start practice session')
        print('   2  Mock interview (AI interviewer speaks, you answer, feedback)')
        print('   3  Mock interview with questions you were really asked')
        print('  --- Prepare ---')
        print('   4  Prepare my profile (resume, job, projects, documents, my level)')
        print('   5  Tailor my resume to the job + gaps to prepare for')
        print('   6  Interview check (AI, screen, speakers, microphone, echo)')
        print('  --- Review ---')
        print('   7  Question bank (all questions asked + answers to practise)')
        print('   8  Export my last session (Markdown + printable PDF)')
        print('   9  Quick AI test     10  Trainer portal     11  Settings     12  Exit')
        choice = input('\nChoose 1-12: ').strip()
        if choice == '12' or choice.lower() in ('q', 'exit'): return
        try:
            if choice == '11':
                if settings_menu(): describe_server(start_server(restart=True))
                continue
            action = actions.get(choice)
            if not action: print('Please type a number from 1 to 12.'); continue
            action()
        except Exception as exc:
            print(f'\nSomething went wrong: {exc}')


if __name__ == '__main__':
    menu()
