"""Typing-stall detection for coding/practical rounds.

When the student has been typing in the editor and then stops for a short time (default 2.5 s),
the Coach is asked for a short typing hint (next word / next action / Run / Ctrl+S). Hints are
rate-limited and only fire again after the student has typed something new, so a student who is
simply thinking is not flooded with hints.
"""
import hashlib, os, threading, time


def _env_float(name, default):
    try: return float(os.getenv(name, default))
    except ValueError: return float(default)


class TypingStallWatcher:
    def __init__(self, on_stall, is_coding_active, stall_seconds=None, cooldown_seconds=None, clock=time.monotonic):
        self.on_stall = on_stall; self.is_coding_active = is_coding_active; self.clock = clock
        self.stall_seconds = stall_seconds if stall_seconds is not None else _env_float('COACH_TYPING_STALL_SECONDS', 2.5)
        self.cooldown_seconds = cooldown_seconds if cooldown_seconds is not None else _env_float('COACH_TYPING_COOLDOWN_SECONDS', 15)
        self._lock = threading.Lock(); self._last_digest = None; self._last_change = None
        self._typed_since_hint = False; self._last_hint = None; self._latest = None
        self._stop = threading.Event(); self._thread = None

    def on_editor_context(self, data):
        """Feed every editor-context update (from the code reader)."""
        text = (data or {}).get('text') or ''
        if not text or (data or {}).get('method') not in ('uia', 'ocr'): return
        digest = hashlib.sha1(text.encode('utf8', errors='ignore')).hexdigest()
        with self._lock:
            if digest != self._last_digest:
                first = self._last_digest is None
                self._last_digest = digest; self._latest = data
                if not first:  # the first snapshot is not "typing"
                    self._last_change = self.clock(); self._typed_since_hint = True

    def check(self):
        """Fire at most one hint when typing has stalled; returns True if a hint was requested."""
        with self._lock:
            if not (self._typed_since_hint and self._last_change is not None): return False
            now = self.clock()
            if now - self._last_change < self.stall_seconds: return False
            if self._last_hint is not None and now - self._last_hint < self.cooldown_seconds: return False
            latest = self._latest
        try:
            if not self.is_coding_active(): return False
        except Exception:
            return False
        with self._lock: self._typed_since_hint = False; self._last_hint = now
        try: self.on_stall(latest)
        except Exception: pass
        return True

    def start(self, interval=0.5):
        def loop():
            while not self._stop.wait(interval): self.check()
        self._thread = threading.Thread(target=loop, daemon=True, name='TypingStallWatcher'); self._thread.start()

    def stop(self): self._stop.set()

    def join(self, timeout=None):
        if self._thread: self._thread.join(timeout)
