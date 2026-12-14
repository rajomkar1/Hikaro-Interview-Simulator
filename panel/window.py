"""Visible, responsive PRACTICE SESSION panel (the only student-facing screen).

Layouts (by panel width):
  small  (< 440 px): only the CURRENT card - the Coach card while temporary help is active,
                     otherwise the answer - limited to the next 2-3 unspoken lines.
  medium (< 760 px): current card with the code view underneath.
  large  (>= 760 px): answer and supporting cards (Coach / code view / code check) side by side.

Temporary Coach cards (sub-question, stuck, start-with, error) collapse automatically when the
interview moves on; the code view then returns to the student's current cursor position.
Typing hints are shown as a single "NEXT" line, never replacing the main coding card.
Coding help is shown in layers: approach, code (monospace), test results (pass/fail with
got vs expected), edge cases and complexity.
Quick buttons (1-5 also as Ctrl+Shift+1..5) sit above the chat box: 2 fixed + 3 recommended per
question + smart extras; each result opens as a tab next to 'Answer' inside the answer card.
"""
import html, re
from PyQt6.QtCore import Qt, pyqtSignal, QObject, QTimer, QRect, QSize, QPoint
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit, QFrame, QPushButton, QScrollArea, QSizePolicy, QLineEdit, QApplication, QLayout, QTabBar
from PyQt6.QtGui import QFont, QKeySequence, QShortcut

SMALL_WIDTH = 440
LARGE_WIDTH = 760
SMALL_ANSWER_LINES = 3
HINT_SECONDS = 20
RENDER_MS = 40   # streaming answer redraw interval (first word is drawn immediately)
MONO = "Consolas,'Cascadia Mono','Courier New',monospace"
CODE_STYLE = f"font-family:{MONO};font-size:13px;white-space:pre"  # keeps indentation
# Coach cards that belong to one moment and collapse when the interview moves on.
TEMPORARY_TYPES = {'sub_question', 'stuck', 'not_started', 'error', 'system_error'}
CARD_TITLES = {'sub_question': 'SUB-QUESTION', 'stuck': 'NEXT POINT', 'not_started': 'START WITH',
               'coding': 'CODING HELP', 'code_repair': 'CODING HELP', 'error': 'ERROR FIX',
               'system_design': 'SYSTEM DESIGN', 'group_discussion': 'GROUP DISCUSSION',
               'system_error': 'STATUS'}

# Colours
BG = '#0f131a'; CARD = '#1a212c'; BORDER = '#2c3646'; TEXT = '#eef2f7'; MUTED = '#8f9bb0'
ACCENT = '#ffcc66'; GREEN = '#5bd69a'; RED = '#ff7b7b'; BLUE = '#6fb4ff'; AMBER = '#ffb547'
STATUS_COLOURS = [(('unavailable', 'failed', 'lost', 'error', 'declined'), RED),
                  (('retry', 'reconnect', 'connection'), AMBER),
                  (('ready', 'passed'), GREEN),
                  (('thinking', 'answering', 'preparing', 'checking', 'detected', 'coach'), BLUE)]


def layout_mode(width):
    if width < SMALL_WIDTH: return 'small'
    if width < LARGE_WIDTH: return 'medium'
    return 'large'


def status_colour(text):
    low = (text or '').lower()
    for words, colour in STATUS_COLOURS:
        if any(w in low for w in words): return colour
    return MUTED


def _norm(text):
    return re.sub(r'[^a-z0-9 ]', ' ', (text or '').lower()).strip()


def spoken_flags(answer_text, candidate_text, threshold=0.48):
    """Which answer lines the student has already spoken (word overlap)."""
    lines = [x for x in (answer_text or '').splitlines() if x.strip()]
    spoken = set(_norm(candidate_text).split())
    flags = []
    for line in lines:
        words = set(_norm(line).split())
        flags.append(bool(spoken) and len(words & spoken) / max(1, len(words)) >= threshold)
    return lines, flags


def _section(label, body_html, colour=MUTED):
    return (f'<div style="margin-top:9px;color:{colour};font-size:11px;font-weight:700;letter-spacing:1px">{html.escape(label)}</div>'
            f'<div style="margin-top:2px">{body_html}</div>')


def _code_block(code):
    return (f'<table width="100%" cellpadding="8" style="background:#0b0f15;border:1px solid {BORDER};margin-top:3px"><tr><td>'
            f'<pre style="margin:0;font-family:{MONO};font-size:13px;color:#d7e3f4;white-space:pre-wrap">{html.escape(code)}</pre></td></tr></table>')


def tests_html(test):
    """Pass/fail list for a background code check."""
    if not test: return ''
    tests = test.get('tests') or []
    colour = GREEN if test.get('ok') else RED
    head = f'<div style="color:{colour};font-weight:700">{"✓" if test.get("ok") else "✗"} {html.escape(test.get("message", ""))}</div>'
    rows = []
    for t in tests[:8]:
        ok = t.get('passed')
        detail = f'got {html.escape(str(t.get("got", "")))}'
        if t.get('expected'): detail += f' · expected {html.escape(str(t["expected"]))}'
        if t.get('error'): detail = html.escape(t['error'])
        rows.append(f'<div style="font-family:{MONO};font-size:12px;color:{GREEN if ok else RED}">{"✓" if ok else "✗"} {html.escape(t.get("call", ""))}'
                    + ('' if ok else f'<span style="color:{MUTED}"> → {detail}</span>') + '</div>')
    extra = ''
    if not test.get('ok') and not tests and (test.get('stderr') or '').strip():
        extra = f'<div style="font-family:{MONO};font-size:12px;color:{MUTED}">{html.escape(test["stderr"].strip().splitlines()[-1])}</div>'
    return head + ''.join(rows) + extra


def action_html(text):
    """A quick-button result: first line bold, ``` fenced code as a code block."""
    parts = []; code = None
    for i, line in enumerate((text or '').splitlines()):
        if line.strip().startswith('```'):
            if code is None: code = []
            else: parts.append(_code_block('\n'.join(code))); code = None
            continue
        if code is not None: code.append(line); continue
        if not line.strip(): continue
        style = 'font-size:16px;font-weight:800;' if not parts else ''
        parts.append(f'<p style="margin:0 0 7px 0;{style}">{html.escape(line.replace("**", ""))}</p>')
    if code: parts.append(_code_block('\n'.join(code)))
    return '<div style="font-size:15px;line-height:150%">' + (''.join(parts) or f'<p style="color:{MUTED}">Thinking…</p>') + '</div>'


class FlowLayout(QLayout):
    """Buttons that wrap onto the next line when the panel is narrow."""
    def __init__(self, parent=None, spacing=6):
        super().__init__(parent); self._items = []; self._spacing = spacing; self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item): self._items.append(item)
    def count(self): return len(self._items)
    def itemAt(self, i): return self._items[i] if 0 <= i < len(self._items) else None
    def takeAt(self, i): return self._items.pop(i) if 0 <= i < len(self._items) else None
    def expandingDirections(self): return Qt.Orientation(0)
    def hasHeightForWidth(self): return True
    def heightForWidth(self, width): return self._place(QRect(0, 0, width, 0), apply=False)
    def setGeometry(self, rect): super().setGeometry(rect); self._place(rect, apply=True)
    def sizeHint(self): return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items: size = size.expandedTo(item.minimumSize())
        return size

    def _place(self, rect, apply):
        x, y, line = rect.x(), rect.y(), 0
        for item in self._items:
            hint = item.sizeHint()
            if x + hint.width() > rect.right() + 1 and line > 0:
                x = rect.x(); y += line + self._spacing; line = 0
            if apply: item.setGeometry(QRect(QPoint(x, y), hint))
            x += hint.width() + self._spacing; line = max(line, hint.height())
        return y + line - rect.y()


class FitTextEdit(QTextEdit):
    """Read-only text box that grows to fit its whole content (no inner scrollbar, nothing cut off).
    The panel's own scroll area scrolls when everything together is taller than the window."""
    def __init__(self, minimum=40):
        super().__init__(); self.minimum = minimum
        self.setReadOnly(True); self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().documentLayout().documentSizeChanged.connect(self._fit)
        self.setFixedHeight(minimum)

    def _fit(self, *_):
        height = int(self.document().size().height()) + self.frameWidth() * 2 + 6
        self.setFixedHeight(max(self.minimum, height))

    def resizeEvent(self, event):
        super().resizeEvent(event); self._fit()


class PanelSignals(QObject):
    answer = pyqtSignal(str); status = pyqtSignal(str); coach = pyqtSignal(dict); clear = pyqtSignal(dict)
    error = pyqtSignal(str); code = pyqtSignal(str); question = pyqtSignal(str); live_code = pyqtSignal(dict)
    candidate = pyqtSignal(str); collapse = pyqtSignal(); toggle = pyqtSignal(); capture_mode = pyqtSignal(bool)
    actions = pyqtSignal(dict); tab = pyqtSignal(dict)   # quick buttons for the question / a button's result


class PracticePanel(QWidget):
    closed = pyqtSignal()
    chat_submitted = pyqtSignal(str)        # private chat text typed by the student
    answer_now_requested = pyqtSignal()     # Ctrl+Enter with an empty chat box
    action_requested = pyqtSignal(str)      # a quick button (or its tab) was clicked
    answer_tab_selected = pyqtSignal()      # back to the main 'Answer' tab

    def __init__(self, session_code='PRACTICE'):
        super().__init__(); self.signals = PanelSignals(); self.session_code = session_code
        # State used by resize/render handlers must exist before the window is first shown.
        self._coach_data = {}; self._coach_active = False; self._live_data = {}
        self._candidate_text = ''; self._answer_text = ''; self._test_text = ''; self._test = None
        self._qid = None; self._buttons = []; self._tabs = {}; self._tab_ids = ['answer']; self._active_tab = 'answer'; self._tab_sync = False
        self._last_render = 0.0; self._render_timer = QTimer(); self._render_timer.setSingleShot(True); self._render_timer.timeout.connect(self._render_now)
        self.setWindowTitle(f'PRACTICE SESSION {session_code} - Hikaro Interview Simulator')
        # Normal, visible window: always on top and listed in the taskbar (no Tool flag).
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumSize(300, 220); self.resize(560, 620)
        self.setStyleSheet(
            f'QWidget{{background:{BG};color:{TEXT};font-family:"Segoe UI";font-size:13px;}} '
            f'QFrame#card{{background:{CARD};border:1px solid {BORDER};border-radius:12px;}} '
            f'QFrame#question{{background:#141c27;border-left:3px solid {BLUE};border-radius:6px;}} '
            f'QLabel#practice{{color:{ACCENT};font-weight:800;letter-spacing:1px;}} '
            f'QLabel#hint{{background:#2b2617;color:#ffe08a;border:1px solid #5a4a1c;border-radius:8px;padding:6px 10px;font-weight:600;}} '
            f'QTextEdit{{background:{CARD};border:0;color:{TEXT};font-size:15px;selection-background-color:#33507a;}} '
            f'QPushButton{{background:#1f2733;color:#c9d4e3;border:1px solid {BORDER};border-radius:8px;padding:7px 10px;font-weight:600;}} '
            f'QPushButton:hover{{background:#273242;border-color:#3d4b60;}} '
            f'QScrollBar:vertical{{background:transparent;width:8px;}} QScrollBar::handle:vertical{{background:#33405a;border-radius:4px;}} '
            f'QScrollBar:horizontal{{background:transparent;height:8px;}} QScrollBar::handle:horizontal{{background:#33405a;border-radius:4px;}} '
            f'QScrollBar::add-line,QScrollBar::sub-line{{width:0;height:0;}}')
        outer = QVBoxLayout(self); outer.setContentsMargins(12, 10, 12, 10); outer.setSpacing(8)
        top = QHBoxLayout()
        title = QLabel('PRACTICE SESSION'); title.setObjectName('practice'); title.setFont(QFont('Segoe UI', 10, QFont.Weight.Bold))
        code = QLabel(session_code); code.setStyleSheet(f'color:{MUTED};font-size:11px;')
        top.addWidget(title); top.addWidget(code); top.addStretch()
        self.status_label = QLabel('Listening…'); top.addWidget(self.status_label); outer.addLayout(top)
        self.set_status('Listening…')
        qframe = QFrame(); qframe.setObjectName('question'); ql = QVBoxLayout(qframe); ql.setContentsMargins(10, 6, 10, 7); ql.setSpacing(1)
        qlabel = QLabel('INTERVIEWER'); qlabel.setStyleSheet(f'color:{BLUE};font-size:10px;font-weight:800;letter-spacing:1px;background:transparent;')
        self.question = QLabel('Waiting for the interviewer…'); self.question.setWordWrap(True)
        self.question.setStyleSheet(f'color:{TEXT};font-size:14px;font-weight:600;background:transparent;')
        ql.addWidget(qlabel); ql.addWidget(self.question); outer.addWidget(qframe)
        self.hint_label = QLabel(''); self.hint_label.setObjectName('hint'); self.hint_label.setWordWrap(True); self.hint_label.hide(); outer.addWidget(self.hint_label)
        self._hint_timer = QTimer(self); self._hint_timer.setSingleShot(True); self._hint_timer.timeout.connect(self.clear_hint)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame); outer.addWidget(scroll, 1); self.scroll = scroll
        content = QWidget(); self.content_layout = QVBoxLayout(content); self.content_layout.setContentsMargins(0, 0, 0, 0); self.content_layout.setSpacing(8); scroll.setWidget(content)
        self.cards_layout = QHBoxLayout(); self.cards_layout.setSpacing(8); self.content_layout.addLayout(self.cards_layout)
        self.main_col = QVBoxLayout(); self.side_col = QVBoxLayout(); self.main_col.setSpacing(8); self.side_col.setSpacing(8)
        self.cards_layout.addLayout(self.main_col, 3); self.cards_layout.addLayout(self.side_col, 2)
        self.answer_card = self._card('ANSWER'); self.answer = FitTextEdit(110)
        self.tabs = QTabBar(); self.tabs.setExpanding(False); self.tabs.setDrawBase(False); self.tabs.addTab('Answer'); self.tabs.hide()
        self.tabs.setStyleSheet(f'QTabBar::tab{{background:#1f2733;color:{MUTED};border:1px solid {BORDER};border-bottom:0;border-top-left-radius:7px;'
                                f'border-top-right-radius:7px;padding:4px 10px;margin-right:3px;font-size:12px;font-weight:600;}} '
                                f'QTabBar::tab:selected{{background:#2a3546;color:{ACCENT};}}')
        self.tabs.currentChanged.connect(self._tab_clicked)
        self.answer_card.layout().addWidget(self.tabs); self.answer_card.layout().addWidget(self.answer); self.main_col.addWidget(self.answer_card)
        self.coach_card = self._card('COACH', colour=GREEN); self.coach_title = self.coach_card.layout().itemAt(0).widget()
        self.coach_text = FitTextEdit(80)
        self.coach_card.layout().addWidget(self.coach_text); self.main_col.addWidget(self.coach_card); self.coach_card.hide()
        self.live_card = self._card('YOUR EDITOR'); self.live_title = self.live_card.layout().itemAt(0).widget()
        self.live_code = QTextEdit(); self.live_code.setReadOnly(True); self.live_code.setMinimumHeight(150); self.live_code.setMaximumHeight(300)
        self.live_code.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self.live_card.layout().addWidget(self.live_code); self.side_col.addWidget(self.live_card); self.live_card.hide()
        self.code_card = self._card('CODE CHECK'); self.code_text = FitTextEdit(50)
        self.code_card.layout().addWidget(self.code_text); self.side_col.addWidget(self.code_card); self.code_card.hide()
        self.main_col.addStretch(1); self.side_col.addStretch(1)   # cards stack from the top
        self.chips_box = QWidget(); self.chips = FlowLayout(self.chips_box); self.chips_box.hide(); outer.addWidget(self.chips_box)
        chat = QHBoxLayout(); chat.setSpacing(6)
        self.chat_input = QLineEdit(); self.chat_input.setPlaceholderText('Ask the AI privately… e.g. "make it shorter"  (Ctrl+Enter)')
        self.chat_input.setStyleSheet(f'background:{CARD};border:1px solid {BORDER};border-radius:8px;padding:7px 10px;color:{TEXT};')
        self.chat_input.returnPressed.connect(self._submit_chat)
        send = QPushButton('Send'); send.clicked.connect(self._submit_chat)
        chat.addWidget(self.chat_input, 1); chat.addWidget(send); outer.addLayout(chat)
        for keys in ('Ctrl+Return', 'Ctrl+Enter'):
            QShortcut(QKeySequence(keys), self).activated.connect(self._ctrl_enter)
        self.on_visibility = None   # callback(visible) - hide/show is recorded in the session log
        buttons = QHBoxLayout(); buttons.setSpacing(6)
        self.btn_short = QPushButton('F10 · Shorter'); self.btn_retry = QPushButton('F9 · Retry'); self.btn_stuck = QPushButton('F8 · Stuck')
        buttons.addWidget(self.btn_short); buttons.addWidget(self.btn_retry); buttons.addWidget(self.btn_stuck); outer.addLayout(buttons)
        s = self.signals
        s.answer.connect(self.set_answer); s.status.connect(self.set_status); s.coach.connect(self.set_coach); s.clear.connect(self.clear_question)
        s.error.connect(self.set_error); s.code.connect(self.set_code); s.question.connect(self.update_question); s.live_code.connect(self.set_live_code)
        s.candidate.connect(self.set_candidate); s.collapse.connect(self.collapse_coach)
        s.toggle.connect(self.toggle_visibility); s.capture_mode.connect(self.set_capture_mode)
        s.actions.connect(self.set_actions); s.tab.connect(self.set_tab)

    # ---------- quick buttons and result tabs ----------
    def set_actions(self, data):
        data = data or {}
        if data.get('question_id') != self._qid: self._reset_tabs(); self._qid = data.get('question_id')
        self._buttons = list(data.get('buttons') or [])
        while self.chips.count():
            widget = self.chips.takeAt(0).widget()
            if widget: widget.deleteLater()
        for i, button in enumerate(self._buttons):
            label = (f'{i + 1} · ' if i < 5 else '') + button['label']
            chip = QPushButton(label); chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip(f'Ctrl+Shift+{i + 1}' if i < 5 else button['label'])
            fixed = i < 2; extra = button['id'].startswith(('term:', 'predicted:'))
            colour = MUTED if fixed else (AMBER if extra else BLUE)
            chip.setStyleSheet(f'QPushButton{{background:#18202b;color:{colour};border:1px solid {BORDER};border-radius:13px;padding:4px 11px;font-size:12px;font-weight:600;}} '
                               f'QPushButton:hover{{background:#243044;border-color:{colour};}}')
            chip.clicked.connect(lambda _=False, a=button['id']: self.action_requested.emit(a))
            self.chips.addWidget(chip)
        self.chips_box.setVisible(bool(self._buttons))

    def set_tab(self, data):
        data = data or {}
        if data.get('question_id') != self._qid: return
        tid = data['id']
        if tid not in self._tabs:
            self._tab_ids.append(tid); self._tab_sync = True
            self.tabs.addTab(data.get('label') or tid); self._tab_sync = False
        self._tabs[tid] = {'label': data.get('label') or tid, 'text': data.get('text') or '', 'done': data.get('done')}
        self.tabs.setTabText(self._tab_ids.index(tid), data.get('label', tid) + ('' if data.get('done') else ' …'))
        self.tabs.show()
        if data.get('active'): self._select_tab(tid)
        if self._active_tab == tid: self._render_soon()

    def _select_tab(self, tid):
        self._active_tab = tid if tid in self._tab_ids else 'answer'
        self._tab_sync = True; self.tabs.setCurrentIndex(self._tab_ids.index(self._active_tab)); self._tab_sync = False
        self._render_answer()

    def _tab_clicked(self, index):
        if self._tab_sync or not (0 <= index < len(self._tab_ids)): return
        self._active_tab = self._tab_ids[index]; self._render_answer()
        if self._active_tab == 'answer': self.answer_tab_selected.emit()
        else: self.action_requested.emit(self._active_tab)

    def _reset_tabs(self):
        self._tab_sync = True
        while self.tabs.count() > 1: self.tabs.removeTab(1)
        self.tabs.setCurrentIndex(0); self._tab_sync = False
        self._tabs = {}; self._tab_ids = ['answer']; self._active_tab = 'answer'; self.tabs.hide()

    # ---------- chat, hide/show, screenshot ----------
    def _submit_chat(self):
        text = self.chat_input.text().strip()
        if not text: return
        self.chat_input.clear(); self.chat_submitted.emit(text)

    def _ctrl_enter(self):
        if self.chat_input.text().strip(): self._submit_chat()
        else: self.answer_now_requested.emit()

    def toggle_visibility(self):
        visible = not self.isVisible()
        if visible: self.showNormal(); self.raise_(); self.activateWindow()
        else: self.hide()
        if self.on_visibility:
            try: self.on_visibility(visible)
            except Exception: pass

    def set_capture_mode(self, on):
        """See-through for a split second so the panel does not cover the problem in a screenshot."""
        self.setWindowOpacity(0.0 if on else 1.0)
        QApplication.processEvents()

    def _card(self, title, colour=MUTED):
        frame = QFrame(); frame.setObjectName('card'); layout = QVBoxLayout(frame); layout.setContentsMargins(12, 9, 12, 10); layout.setSpacing(4)
        label = QLabel(title); label.setStyleSheet(f'color:{colour};font-size:11px;font-weight:800;letter-spacing:1px;background:transparent;')
        label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)  # titles never absorb spare height
        layout.addWidget(label); return frame

    # ---------- layout ----------
    def mode(self): return layout_mode(self.width())

    def _apply_layout(self):
        mode = self.mode()
        self.cards_layout.setDirection(QHBoxLayout.Direction.LeftToRight if mode == 'large' else QHBoxLayout.Direction.TopToBottom)
        if mode == 'small':
            # Only the current card: temporary help replaces the answer while it is active.
            self.coach_card.setVisible(self._coach_active)
            self.answer_card.setVisible(not self._coach_active)
            self.live_card.hide(); self.code_card.hide()
        else:
            self.answer_card.setVisible(bool(self._answer_text) or not self._coach_active)
            self.coach_card.setVisible(self._coach_active)
            self.live_card.setVisible(bool((self._live_data or {}).get('text')))
            self.code_card.setVisible(bool(self._test_text))
        self._render_answer(); self._render_coach()

    def resizeEvent(self, event):
        super().resizeEvent(event); self._apply_layout()

    # ---------- answer ----------
    def set_answer(self, text):
        self._answer_text = text or ''
        if self.mode() != 'small' and not self.answer_card.isVisible(): self._apply_layout()
        self._render_soon()

    def _render_soon(self):
        """Streaming text arrives word by word: draw the first word at once, then at most every RENDER_MS
        (one layout per frame instead of one per word - smoother and lighter on slow laptops)."""
        import time as _t
        now = _t.monotonic()
        if self._render_timer.isActive(): return
        wait = RENDER_MS / 1000 - (now - self._last_render)
        if wait <= 0: self._render_now()
        else: self._render_timer.start(int(wait * 1000) + 1)

    def _render_now(self):
        import time as _t
        self._last_render = _t.monotonic(); self._render_answer()

    def set_candidate(self, text): self._candidate_text = text or ''; self._render_soon()

    def _render_answer(self):
        if self._active_tab != 'answer' and self._active_tab in self._tabs:
            self.answer.setHtml(action_html(self._tabs[self._active_tab]['text'])); return
        lines, done = spoken_flags(self._answer_text, self._candidate_text)
        next_idx = next((i for i, v in enumerate(done) if not v), None)
        indexes = range(len(lines))
        if self.mode() == 'small' and lines:
            start = next_idx if next_idx is not None else max(0, len(lines) - SMALL_ANSWER_LINES)
            indexes = range(start, min(len(lines), start + SMALL_ANSWER_LINES))
        parts = []
        for i in indexes:
            safe = html.escape(lines[i].replace('**', ''))
            headline = 'font-size:17px;font-weight:800;' if i == 0 else ''     # first line = the direct one-line answer
            if done[i]: parts.append(f'<p style="margin:0 0 7px 0;color:#66728a;text-decoration:line-through;{headline}">{safe}</p>')
            elif i == next_idx: parts.append(f'<p style="margin:0 0 7px 0;color:#ffe08a;font-weight:700;{headline}">{safe}</p>')
            else: parts.append(f'<p style="margin:0 0 7px 0;{headline}">{safe}</p>')
        if not parts:
            parts = [f'<p style="color:{MUTED}">The answer appears here as soon as the interviewer asks a question.</p>']
        self.answer.setHtml('<div style="font-size:16px;line-height:150%">' + ''.join(parts) + '</div>')

    # ---------- coach ----------
    def set_coach(self, data):
        data = data or {}
        if not data.get('show', True): return
        kind = data.get('request_type') or data.get('kind') or ''
        if kind == 'typing_hint':
            self.show_hint(data.get('typing_hint') or data.get('text') or ''); return
        self._coach_data = data; self._coach_active = True
        test = data.get('test_result')
        if test:
            self._test = test
            self._test_text = ('PASS: ' if test.get('ok') else 'FAIL: ') + test.get('message', '')
            self.code_text.setHtml(tests_html(test))
        if data.get('typing_hint'): self.show_hint(data['typing_hint'])
        self._render_live_code(); self._apply_layout()
        if data.get('code') or data.get('test_result'):
            QTimer.singleShot(0, self.grow_to_fit)
            QTimer.singleShot(50, lambda: self.scroll.ensureWidgetVisible(self.coach_card, 0, 0))   # bring the coding card into view

    def grow_to_fit(self):
        """Coding help arrived: make the panel big enough to show it (up to 92% of the screen); never shrink a
        size the student chose. Anything still taller scrolls inside the panel."""
        screen = self.screen().availableGeometry() if self.screen() else None
        if screen is None: return
        width = max(self.width(), min(int(screen.width() * 0.62), 1000))
        content = self.content_layout.sizeHint().height() + 190          # header, question, chat and buttons
        height = max(self.height(), min(int(screen.height() * 0.92), content))
        if (width, height) != (self.width(), self.height()):
            self.resize(width, height)
            top = max(screen.top(), min(self.y(), screen.bottom() - height)); self.move(min(self.x(), screen.right() - width), top)

    def _render_coach(self):
        data = self._coach_data or {}
        if not data: return
        kind = data.get('request_type') or data.get('kind') or ''
        title = CARD_TITLES.get(kind, 'COACH')
        if data.get('preview'): title += '  ·  full solution coming…'
        self.coach_title.setText(title)
        small = self.mode() == 'small'
        parts = []
        if data.get('text'): parts.append(f'<div style="font-size:15px;line-height:145%">{html.escape(data["text"]).replace(chr(10), "<br>")}</div>')
        if data.get('return_to_main'):
            parts.append(_section('RETURN TO MAIN ANSWER', f'<div style="color:#ffe08a;font-weight:600">{html.escape(data["return_to_main"])}</div>', AMBER))
        if data.get('approach') and data.get('approach') != data.get('text'):
            parts.append(_section('APPROACH', html.escape(data['approach']), BLUE))
        if data.get('code') and not small:
            parts.append(_section('CODE', _code_block(data['code']), BLUE))
        if data.get('test_result') and not small:
            parts.append(_section('TESTS', tests_html(data['test_result']), BLUE))
        if not small:
            if data.get('edge_cases'): parts.append(_section('EDGE CASES', html.escape(data['edge_cases'])))
            if data.get('complexity'): parts.append(_section('COMPLEXITY', html.escape(data['complexity'])))
        if data.get('target_line'): parts.append(_section('LINE', str(data['target_line'])))
        self.coach_text.setHtml('<div>' + ''.join(parts) + '</div>')

    def collapse_coach(self, force=False):
        """Hide temporary help; the code view returns to the student's cursor position."""
        kind = (self._coach_data or {}).get('request_type') or (self._coach_data or {}).get('kind') or ''
        if not force and self._coach_data and kind not in TEMPORARY_TYPES: return
        self._coach_active = False; self._coach_data = {}
        self.coach_text.clear(); self._render_live_code(); self._apply_layout()

    def show_hint(self, text):
        if not text: return
        self.hint_label.setText('NEXT: ' + text); self.hint_label.show(); self._hint_timer.start(HINT_SECONDS * 1000)

    def clear_hint(self): self.hint_label.clear(); self.hint_label.hide()

    # ---------- other ----------
    def clear_question(self, data):
        if data.get('text'): self.question.setText(data.get('text'))
        if data.get('question_id') != self._qid: self._reset_tabs(); self._qid = data.get('question_id')
        elif data.get('text'): self._reset_tabs()   # same question restarted (retry / shorter)
        self._candidate_text = ''; self._answer_text = ''; self._test_text = ''; self._test = None
        self._render_timer.stop(); self._last_render = 0.0   # the new answer's first word is drawn at once
        self.answer.clear(); self.code_text.clear(); self.clear_hint(); self.set_status('Listening…')
        self.collapse_coach(force=True)

    def set_status(self, text):
        colour = status_colour(text)
        self.status_label.setText(f'●  {text}')
        self.status_label.setStyleSheet(f'color:{colour};background:#151c26;border:1px solid {BORDER};border-radius:10px;'
                                        'padding:3px 10px;font-size:12px;font-weight:600;')

    def set_error(self, text):
        self.set_status('AI unavailable')
        self.set_coach({'show': True, 'request_type': 'system_error', 'text': text})

    def set_code(self, text): self._test_text = text or ''; self.code_text.setPlainText(self._test_text); self._apply_layout()

    def set_live_code(self, data):
        self._live_data = data or {}; self._render_live_code(); self._apply_layout()

    def _render_live_code(self):
        data = self._live_data or {}; text = data.get('text', ''); title = data.get('window_title', '')
        self.live_title.setText('YOUR EDITOR · ' + title[:80] if title else 'YOUR EDITOR')
        target = (self._coach_data or {}).get('target_line'); cursor = data.get('cursor_line')
        start = data.get('line_start') or 1; lines = text.splitlines(); parts = []
        all_lines = data.get('all_lines') or []
        if target and all_lines and 1 <= target <= len(all_lines):
            # Interviewer asked about a specific line: jump there (target -2 .. +8).
            start = max(1, target - 2); lines = all_lines[start - 1:target + 8]
        for idx, line in enumerate(lines):
            number = start + idx; safe = html.escape(line)
            if target and number == target: parts.append(f'<div style="background:#4b4730;color:#ffe08a;font-weight:700;{CODE_STYLE}">{number:>4}: {safe}</div>')
            elif not target and cursor and number == cursor: parts.append(f'<div style="background:#22314a;color:#e6eefb;{CODE_STYLE}">{number:>4}: {safe}</div>')
            else: parts.append(f'<div style="color:#b9c4d2;{CODE_STYLE}">{number:>4}: {safe}</div>')
        self.live_code.setHtml(''.join(parts))

    def update_question(self, text): self.question.setText(text)

    def closeEvent(self, event): self.closed.emit(); event.accept()
