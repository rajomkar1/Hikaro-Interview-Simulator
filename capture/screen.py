"""1 fps screen capture; saves a JPEG (PNG if Pillow is missing) only when the screen changes.
Also logs the active window (title, process, monitor, DPI)."""
import ctypes, ctypes.wintypes, hashlib, os, threading, time
import mss, mss.tools, psutil

user32 = ctypes.windll.user32


def set_dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except Exception:
        user32.SetProcessDPIAware()


def active_window():
    hwnd = user32.GetForegroundWindow()
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    pid = ctypes.c_ulong()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    try:
        proc = psutil.Process(pid.value).name()
    except Exception:
        proc = "?"
    try:
        dpi = user32.GetDpiForWindow(hwnd)
    except Exception:
        dpi = 96
    center = None
    try:
        rect = ctypes.wintypes.RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            center = [(rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2]
    except Exception:
        center = None
    return {"title": buf.value, "process": proc, "dpi": dpi, "center": center}


def _monitor_for(center, monitors):
    if not center:
        return 0
    x, y = center
    for i, m in enumerate(monitors):
        if m["left"] <= x < m["left"] + m["width"] and m["top"] <= y < m["top"] + m["height"]:
            return i
    return 0


def _save_frame(img, out_dir, stem):
    """JPEG is ~5-10x smaller and much faster to write than mss's pure-Python PNG encoder."""
    try:
        from PIL import Image
        path = os.path.join(out_dir, stem + ".jpg")
        Image.frombytes("RGB", img.size, img.rgb).save(path, "JPEG", quality=85)
        return path
    except ImportError:
        path = os.path.join(out_dir, stem + ".png")
        mss.tools.to_png(img.rgb, img.size, output=path)
        return path


class ScreenCapture(threading.Thread):
    def __init__(self, log, out_dir, fps=1.0):
        super().__init__(daemon=True)
        self.log, self.out_dir, self.interval = log, out_dir, 1.0 / fps
        self._stop_event = threading.Event()
        self._latest_lock = threading.Lock()
        self._latest_snapshot = {"path": None, "window": None, "timestamp_ms": None}
        os.makedirs(out_dir, exist_ok=True)

    def run(self):
        last_hash, last_win, latest_by_monitor = {}, None, {}
        with mss.mss() as sct:
            monitors = sct.monitors[1:]
            self.log.log("monitors", list=[dict(m) for m in monitors])
            while not self._stop_event.is_set():
                t0 = time.monotonic()
                win = active_window()
                if win != last_win:
                    self.log.log("active_window", **win); last_win = win
                    with self._latest_lock: self._latest_snapshot["window"] = win
                for i, mon in enumerate(monitors):
                    img = sct.grab(mon)
                    h = hashlib.md5(img.bgra[::64]).hexdigest()  # sampled: cheap
                    if h != last_hash.get(i):
                        last_hash[i] = h
                        output_path = _save_frame(img, self.out_dir, f"m{i}_{self.log.now_ms():09d}")
                        name = os.path.basename(output_path)
                        self.log.log("screen", monitor=i, file=name)
                        latest_by_monitor[i] = (output_path, self.log.now_ms())
                # The AI should see the monitor with the active window, not whichever screen changed last
                # (the always-on-top panel itself changes constantly).
                target = _monitor_for(win.get("center"), monitors)
                chosen = latest_by_monitor.get(target) or next(iter(latest_by_monitor.values()), None)
                if chosen:
                    with self._latest_lock:
                        self._latest_snapshot.update({"path": chosen[0], "timestamp_ms": chosen[1], "window": win})
                self._stop_event.wait(max(0, self.interval - (time.monotonic() - t0)))

    def capture_now(self):
        """Fresh capture of the monitor with the active window (screenshot-solve hotkey)."""
        with mss.mss() as sct:
            monitors = sct.monitors[1:]
            win = active_window(); index = _monitor_for(win.get("center"), monitors)
            img = sct.grab(monitors[index])
            path = _save_frame(img, self.out_dir, f"m{index}_{self.log.now_ms():09d}_solve")
        self.log.log("screen", monitor=index, file=os.path.basename(path), reason="solve_hotkey")
        return path

    def latest_snapshot(self):
        with self._latest_lock: return dict(self._latest_snapshot)

    def stop(self):
        self._stop_event.set()
