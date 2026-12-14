"""Session log: one master clock + crash-safe JSON-lines writer, encrypted at rest.

During the session every event line is written (and flushed every ~2 s) as its own encrypted
token in events.jsonl.enc, so a crash loses at most a couple of seconds and nothing is stored in
plain text. On close the log becomes a single encrypted, compressed file events.jsonl.gz.enc.
With LOCAL_LOG_ENCRYPTION=false (or without the `cryptography` package) the previous plain
events.jsonl -> events.jsonl.gz behaviour is used.
"""
import gzip, json, os, queue, shutil, threading, time
from datetime import datetime, timezone


class SessionLog:
    def __init__(self, out_dir: str, session_code: str):
        self.session_code = session_code
        self.start_wall = datetime.now(timezone.utc)
        self._t0 = time.monotonic()
        stamp = self.start_wall.strftime("%Y%m%d_%H%M%S")
        self.dir = os.path.join(out_dir, f"{stamp}_{session_code}")
        os.makedirs(self.dir, exist_ok=True)
        self._fernet = None; self.encryption_note = None
        try:
            from local_crypto import encryption_enabled, load_or_create_key
        except ImportError:
            from capture.local_crypto import encryption_enabled, load_or_create_key
        if encryption_enabled():
            try: self._fernet = load_or_create_key(out_dir)
            except Exception as exc: self.encryption_note = f"local log encryption unavailable: {exc}"
        self.encrypted = self._fernet is not None
        self.path = os.path.join(self.dir, "events.jsonl.enc" if self.encrypted else "events.jsonl")
        self.final_path = None
        self._q: "queue.Queue[dict | None]" = queue.Queue()
        self._thread = threading.Thread(target=self._writer, daemon=True)
        self._thread.start()
        self.log("session_start", code=session_code, wall=self.start_wall.isoformat(), log_encrypted=self.encrypted)
        if self.encryption_note: self.log("log_encryption_warning", message=self.encryption_note)

    def now_ms(self) -> int:
        """Master clock: ms since session start. Every module uses this."""
        return int((time.monotonic() - self._t0) * 1000)

    def log(self, type_: str, **data):
        self._q.put({"t": self.now_ms(), "type": type_, **data})

    def _line(self, ev):
        line = json.dumps(ev, ensure_ascii=False)
        if self._fernet: return self._fernet.encrypt(line.encode("utf-8")).decode("ascii") + "\n"
        return line + "\n"

    def _writer(self):
        # Line-buffered, flushed every ~2 s: survives crashes.
        with open(self.path, "a", encoding="utf-8") as f:
            last_flush = time.monotonic()
            while True:
                try:
                    ev = self._q.get(timeout=0.5)
                except queue.Empty:
                    ev = ...
                if ev is None:
                    break
                if ev is not ...:
                    f.write(self._line(ev))
                if time.monotonic() - last_flush > 2:
                    f.flush(); os.fsync(f.fileno()); last_flush = time.monotonic()
            f.flush()

    def plain_lines(self):
        """Decrypted JSONL bytes of the live/stopped log file."""
        with open(self.path, "rb") as f: raw = f.read()
        if not self._fernet: return raw
        return b"".join(self._fernet.decrypt(token) + b"\n" for token in raw.splitlines() if token.strip())

    def close(self):
        self.log("session_end")
        self._q.put(None)
        self._thread.join()
        if self._fernet:
            compressed = gzip.compress(self.plain_lines())
            self.final_path = os.path.join(self.dir, "events.jsonl.gz.enc")
            with open(self.final_path, "wb") as f: f.write(self._fernet.encrypt(compressed))
        else:
            self.final_path = self.path + ".gz"
            with open(self.path, "rb") as src, gzip.open(self.final_path, "wb") as dst:
                shutil.copyfileobj(src, dst)
        os.remove(self.path)

    def upload_bytes(self):
        """Gzip JSONL for the trainer upload (the server encrypts its own copy at rest)."""
        with open(self.final_path, "rb") as f: data = f.read()
        return self._fernet.decrypt(data) if self._fernet else data


def read_session_log(path, sessions_dir=None):
    """Decrypt/decompress a saved log (events.jsonl.gz.enc, events.jsonl.enc or events.jsonl.gz) to events."""
    try: from local_crypto import load_or_create_key
    except ImportError: from capture.local_crypto import load_or_create_key
    with open(path, "rb") as f: data = f.read()
    if path.endswith(".enc"):
        fernet = load_or_create_key(sessions_dir or os.path.dirname(os.path.dirname(os.path.abspath(path))))
        if path.endswith(".gz.enc"): data = gzip.decompress(fernet.decrypt(data))
        else: data = b"".join(fernet.decrypt(t) + b"\n" for t in data.splitlines() if t.strip())
    elif path.endswith(".gz"):
        data = gzip.decompress(data)
    return [json.loads(line) for line in data.decode("utf-8", errors="replace").splitlines() if line.strip()]
