"""Best-effort active-editor context reader using Windows UI Automation, OCR fallback optional.
It never types, clicks, or modifies the candidate's computer.

Cursor line is found, in order of reliability:
  1. the editor's UI Automation TextPattern selection (caret position -> line number),
  2. a status-bar style label such as "Ln 10, Col 5" / "Line 10, Column 5" (VS Code, Notepad,
     Notepad++, Visual Studio, JetBrains "10:5"),
  3. the window title.
The panel shows a window of lines around the cursor (cursor -2 .. cursor +8).
"""
import os, re, threading, time

LINES_BEFORE = 2
LINES_AFTER = 8
MAX_ALL_LINES = 3000          # full file kept in memory for "what does line N do?" jumps
MAX_STATUS_ELEMENTS = 600     # bound the UI Automation walk so large editors stay cheap
OCR_MIN_INTERVAL = 4.0        # full-screen OCR is expensive; never run it more often than this

_CURSOR_PATTERNS = [
    re.compile(r'\bLn\s*(\d+)\s*,?\s*Col\s*\d+', re.I),
    re.compile(r'\bLine\s*(\d+)\s*,?\s*(?:Col|Column)\s*\d+', re.I),
    re.compile(r'\bLn\s*:?\s*(\d+)\b', re.I),
    re.compile(r'^\s*(\d+)\s*:\s*\d+\s*$'),            # JetBrains status bar "10:5"
]


# Read the editor only when a coding window is active (saves UI Automation / OCR CPU otherwise).
EDITOR_PROCESSES = {'code.exe', 'code - insiders.exe', 'cursor.exe', 'devenv.exe', 'pycharm64.exe', 'pycharm.exe', 'idea64.exe',
                    'idea.exe', 'webstorm64.exe', 'datagrip64.exe', 'notepad++.exe', 'notepad.exe', 'sublime_text.exe',
                    'atom.exe', 'spyder.exe', 'jupyter-lab.exe', 'excel.exe', 'ssms.exe', 'mysqlworkbench.exe',
                    'windowsterminal.exe', 'cmd.exe', 'powershell.exe', 'pwsh.exe', 'python.exe', 'idle.exe'}
BROWSER_PROCESSES = {'chrome.exe', 'msedge.exe', 'firefox.exe', 'brave.exe', 'opera.exe'}
CODING_SITE_WORDS = ('leetcode', 'hackerrank', 'codility', 'coderpad', 'codesignal', 'hackerearth', 'replit', 'colab', 'jupyter',
                     'github.dev', 'vscode.dev', 'codesandbox', 'stackblitz', 'onecompiler', 'programiz', 'sql', 'excel',
                     'google sheets', 'notebook', 'interview', 'code')


def is_coding_window(window):
    if not window: return True
    process = (window.get('process') or '').lower(); title = (window.get('title') or '').lower()
    if os.getenv('CODE_READER_ALL_WINDOWS', 'false').lower() == 'true': return True
    if title.startswith('practice session'): return False
    if process in EDITOR_PROCESSES: return True
    return process in BROWSER_PROCESSES and any(word in title for word in CODING_SITE_WORDS)


def cursor_line_from_texts(texts):
    """Return the first cursor line number found in status-bar/title style strings."""
    for text in texts:
        if not text: continue
        for pattern in _CURSOR_PATTERNS:
            m = pattern.search(text)
            if m:
                value = int(m.group(1))
                if value > 0: return value
    return None


def window_around(lines, cursor_line, before=LINES_BEFORE, after=LINES_AFTER, fallback=30):
    """(line_start, line_end, visible_text) for the lines around the cursor (1-based, inclusive)."""
    if not lines: return 1, 0, ''
    if cursor_line and 1 <= cursor_line <= len(lines):
        start = max(1, cursor_line - before); end = min(len(lines), cursor_line + after)
    else:
        start = max(1, len(lines) - fallback + 1); end = len(lines)
    return start, end, '\n'.join(lines[start - 1:end])


def caret_line_from_prefix(prefix_text):
    """Line number of the caret given all document text before it."""
    return prefix_text.count('\n') + 1


class CodeContextReader:
    def __init__(self, callback=None, interval=0.8, window_provider=None):
        self.callback = callback; self.interval = interval; self.window_provider = window_provider
        self._stop = threading.Event(); self._thread = None; self._latest = {}
        self._lock = threading.Lock(); self._last_ocr_time = 0.0; self._last_ocr = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True, name='CodeContextReader'); self._thread.start()

    def stop(self): self._stop.set()

    def join(self, timeout=None):
        if self._thread: self._thread.join(timeout)

    def latest(self):
        with self._lock: data = dict(self._latest)
        data.pop('all_lines', None)  # never send the whole file to the AI by default
        return data

    def _run(self):
        last = None
        while not self._stop.wait(self.interval):
            started = time.monotonic()
            if self.window_provider:
                try:
                    if not is_coding_window(self.window_provider()): continue
                except Exception:
                    pass
            info = self.read_active()
            if info:
                comparable = {k: v for k, v in info.items() if k != 'read_ms'}
                if comparable != last:
                    last = comparable
                    with self._lock: self._latest = info
                    if self.callback:
                        try: self.callback(info)
                        except Exception: pass
            # Back off on slow machines/editors so UI Automation never hogs the CPU.
            elapsed = time.monotonic() - started
            if elapsed > self.interval: self._stop.wait(min(3.0, elapsed))

    # ----- UI Automation -----
    @staticmethod
    def _element_text(el):
        try: return el.get_value()
        except Exception:
            try: return el.window_text()
            except Exception: return ''

    @staticmethod
    def _caret_line(el):
        """Caret line via UIA TextPattern (works in Notepad, Visual Studio, many editors)."""
        try:
            iface = el.iface_text
            selection = iface.GetSelection()
            if not selection or selection.Length == 0: return None
            caret = selection.GetElement(0)
            prefix = iface.DocumentRange.Clone()
            # TextPatternRangeEndpoint: Start=0, End=1. Move prefix end to the caret's start.
            prefix.MoveEndpointByRange(1, caret, 0)
            return caret_line_from_prefix(prefix.GetText(-1) or '')
        except Exception:
            return None

    def _status_texts(self, win):
        texts = []
        try:
            for bar in win.descendants(control_type='StatusBar'):
                for el in [bar] + bar.descendants():
                    t = el.window_text()
                    if t: texts.append(t)
        except Exception:
            pass
        if not cursor_line_from_texts(texts):
            # Electron editors (VS Code) expose status items as buttons/text without a StatusBar.
            try:
                count = 0
                for ctype in ('Button', 'Text'):
                    for el in win.descendants(control_type=ctype):
                        count += 1
                        if count > MAX_STATUS_ELEMENTS: break
                        t = el.window_text()
                        if t and ('Ln' in t or 'Line' in t or ':' in t) and len(t) < 40: texts.append(t)
            except Exception:
                pass
        return texts

    def read_active(self):
        started = time.monotonic()
        try:
            from pywinauto import Desktop
            win = Desktop(backend='uia').get_active(); title = win.window_text(); proc = ''
            try: proc = win.element_info.process_id
            except Exception: pass
            best_el, full = None, ''
            for ctype in ('Document', 'Edit'):
                try: elements = win.descendants(control_type=ctype)
                except Exception: elements = []
                for el in elements:
                    value = self._element_text(el)
                    if value and len(value) > 20 and len(value) > len(full): best_el, full = el, value
            if not full: return self._ocr_fallback(title, cursor_line_from_texts([title]))
            lines = full.splitlines()
            cursor_line, source = self._caret_line(best_el), 'caret'
            if not cursor_line: cursor_line, source = cursor_line_from_texts(self._status_texts(win)), 'status_bar'
            if not cursor_line: cursor_line, source = cursor_line_from_texts([title]), 'title'
            if not cursor_line: source = 'none'
            start, end, visible = window_around(lines, cursor_line)
            return {'method': 'uia', 'window_title': title, 'process_id': proc, 'file_name': title.split(' - ')[0].lstrip('● ').strip(),
                    'cursor_line': cursor_line, 'cursor_source': source, 'line_start': start, 'line_end': end,
                    'total_lines': len(lines), 'text': visible, 'full_text_available': True,
                    'all_lines': lines[:MAX_ALL_LINES], 'read_ms': int((time.monotonic() - started) * 1000)}
        except Exception:
            return self._ocr_fallback('', None)

    def _ocr_fallback(self, title, cursor_line):
        now = time.monotonic()
        if self._last_ocr is not None and now - self._last_ocr_time < OCR_MIN_INTERVAL:
            return self._last_ocr
        self._last_ocr_time = now
        self._last_ocr = self._ocr_now(title, cursor_line)
        return self._last_ocr

    def _ocr_now(self, title, cursor_line):
        try:
            import mss, pytesseract
            from PIL import Image
            with mss.mss() as sct: shot = sct.grab(sct.monitors[0])
            img = Image.frombytes('RGB', shot.size, shot.rgb); text = pytesseract.image_to_string(img)
            return {'method': 'ocr', 'window_title': title, 'cursor_line': cursor_line, 'line_start': None, 'line_end': None, 'text': text[-5000:], 'full_text_available': False}
        except Exception as exc:
            return {'method': 'unavailable', 'window_title': title, 'cursor_line': cursor_line, 'error': str(exc)}
