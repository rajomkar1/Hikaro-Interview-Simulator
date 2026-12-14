"""Background screen understanding, independent of the Listener.

Screen capture never waits for the AI, and the Listener never sends images: this service watches the
latest screenshot and, when the screen has settled (1 s without a new frame) after a change, asks
the server once for a short description and the exact problem statement. To keep cost and CPU low it
describes at most every 10 s unless the active window changed (e.g. Zoom -> editor), and never the
practice panel itself. Agents read latest() - plain text - on every call for free.
"""
import json, os, re, threading, time, urllib.request

SETTLE_SECONDS = 1.0
MIN_INTERVAL_SECONDS = 10.0      # same window
MIN_ANY_INTERVAL_SECONDS = 4.0   # even when the window changes (alt-tabbing must not flood the AI)
# Our own windows are never described: the practice panel, the launcher console and the server console.
OWN_WINDOW_MARKERS = ('PRACTICE SESSION', 'AI Interview Practice', 'START_HERE', 'uvicorn', 'interview-simulator')


class ServerScreenDescriber:
    def __init__(self, endpoint=None, timeout=25):
        self.endpoint = (endpoint or os.getenv('LISTENER_API_URL', 'http://127.0.0.1:8765')).rstrip('/'); self.timeout = timeout

    def __call__(self, attachment, window):
        from answer.net import urlopen_retry
        headers = {'Content-Type': 'application/json'}
        if os.getenv('LISTENER_SERVER_TOKEN'): headers['Authorization'] = 'Bearer ' + os.getenv('LISTENER_SERVER_TOKEN', '')
        body = json.dumps({'screen': attachment, 'window': window}, ensure_ascii=False).encode()
        make = lambda: urllib.request.Request(self.endpoint + '/screen/describe', data=body, headers=headers, method='POST')
        with urlopen_retry(make, timeout=self.timeout, attempts=2) as r:
            return json.loads(r.read().decode())


def _is_practice_panel(window):
    title = ((window or {}).get('title') or '')
    return any(marker.lower() in title.lower() for marker in OWN_WINDOW_MARKERS)


def _problem_key(text):
    return ' '.join(re.findall(r'[a-z0-9]+', (text or '').lower()))[:400]


class ScreenUnderstanding:
    def __init__(self, snapshot_provider, describer=None, log=None, settle_seconds=SETTLE_SECONDS,
                 min_interval=MIN_INTERVAL_SECONDS, clock=time.monotonic, attachment=None, on_new_problem=None,
                 min_any_interval=MIN_ANY_INTERVAL_SECONDS):
        self.snapshot_provider = snapshot_provider; self.describer = describer or ServerScreenDescriber()
        self.log = log; self.settle_seconds = settle_seconds; self.min_interval = min_interval; self.clock = clock
        if attachment is None:
            from answer.payload import screen_attachment as attachment
        self.attachment = attachment
        self._lock = threading.Lock(); self._latest = {}
        self._seen_path = None; self._seen_at = 0.0; self._described_path = None; self._described_window = None; self._last_call = None
        self._busy = False; self._stop = threading.Event(); self._thread = None
        self.on_new_problem = on_new_problem; self.min_any_interval = min_any_interval
        self._problem = {}; self._problem_keys = set()

    def latest(self):
        with self._lock: return dict(self._latest)

    def coding_problem(self):
        """The last coding problem seen (sticky across tab switches): statement, test cases, starter code."""
        with self._lock: return dict(self._problem)

    def tick(self):
        """One check (called every 0.5 s by the thread; also used by tests). Returns True if it described."""
        snap = self.snapshot_provider() or {}
        path = snap.get('path'); window = snap.get('window') or {}
        if not path or self._busy or _is_practice_panel(window): return False
        now = self.clock()
        if path != self._seen_path:
            self._seen_path = path; self._seen_at = now; return False
        if path == self._described_path or now - self._seen_at < self.settle_seconds: return False
        window_key = (window.get('title'), window.get('process'))
        if self._last_call is not None and now - self._last_call < self.min_any_interval: return False
        if window_key == self._described_window and self._last_call is not None and now - self._last_call < self.min_interval:
            return False
        self._describe(path, window, window_key, now)
        return True

    def _describe(self, path, window, window_key, now):
        self._busy = True; self._last_call = now
        try:
            attachment = self.attachment(path)
            if not attachment: return
            result = self.describer(attachment, {k: window.get(k) for k in ('title', 'process')}) or {}
            info = {'screen_context': (result.get('screen_context') or '').strip() if result.get('relevant', True) else '',
                    'problem_statement': (result.get('problem_statement') or '').strip(), 'window': window,
                    'screen_file': path, 'described_at': now}
            new_problem = None
            if result.get('is_coding_problem') and info['problem_statement']:
                problem = {'problem_statement': info['problem_statement'], 'test_cases': result.get('test_cases') or [],
                           'starter_code': result.get('starter_code') or '', 'language': result.get('language') or 'unknown'}
                key = _problem_key(info['problem_statement'])
                with self._lock:
                    if problem['test_cases'] or not self._problem.get('test_cases') or key not in self._problem_keys:
                        self._problem = problem
                if key not in self._problem_keys:
                    self._problem_keys.add(key); new_problem = problem
            with self._lock: self._latest = info
            self._described_path = path; self._described_window = window_key
            if self.log:
                self.log.log('screen_described', screen_file=os.path.basename(path), screen_context=info['screen_context'],
                             problem_statement=info['problem_statement'])
                if result.get('metrics'): self.log.log('ai_call', **result['metrics'])
                if new_problem: self.log.log('coding_problem_detected', **{k: v for k, v in new_problem.items() if k != 'starter_code'})
            if new_problem and self.on_new_problem:
                try: self.on_new_problem(new_problem)
                except Exception as exc:
                    if self.log: self.log.log('coding_problem_callback_error', error=str(exc))
        except Exception as exc:
            if self.log: self.log.log('screen_describe_error', error=str(exc))
        finally:
            self._busy = False

    def start(self, interval=0.5):
        def loop():
            while not self._stop.wait(interval): self.tick()
        self._thread = threading.Thread(target=loop, daemon=True, name='ScreenUnderstanding'); self._thread.start()

    def stop(self): self._stop.set()

    def join(self, timeout=None):
        if self._thread: self._thread.join(timeout)
