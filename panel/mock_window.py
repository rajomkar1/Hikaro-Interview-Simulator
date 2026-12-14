"""Mock interview: an AI interviewer asks one question at a time (spoken with Windows' voice), the student
answers out loud (live transcript) or by typing, then gets short feedback and a better answer to learn from.

  python -m panel.mock_window            AI questions based on your profile (role, resume, projects, JD)
  python -m panel.mock_window --real     questions you were actually asked in earlier sessions (question bank)

The session is recorded like any practice session and uploaded to the trainer (with AI notes).
"""
import argparse, os, sys, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (ROOT, os.path.join(ROOT, 'capture')):
    if path not in sys.path: sys.path.insert(0, path)


class MockController:
    """Interview logic without any UI (also used by tests)."""
    def __init__(self, client, log=None, total=8, questions=(), code=None):
        self.client, self.log, self.total, self.questions, self.code = client, log, total, list(questions), code
        self.history = []; self.question = ''; self.done = False

    def start(self):
        result = self.client.mock_turn([], self.questions, self.total)
        self.question = result.get('question', ''); self.done = result.get('done', False) or not self.question
        if self.log: self.log.log('mock_started', total=self.total, from_real_questions=bool(self.questions))
        return self.question

    def submit(self, answer):
        """Send the answer to the current question; returns {'feedback','better_answer','question','done'}."""
        answer = (answer or '').strip()
        self.history.append({'question': self.question, 'answer': answer})
        result = self.client.mock_turn(self.history, self.questions, self.total)
        if self.log: self.log.log('mock_turn', question=self.question, answer=answer, feedback=result.get('feedback', ''),
                                  better_answer=result.get('better_answer', ''))
        self.question = result.get('question', ''); self.done = result.get('done', False) or not self.question
        return result


class VoiceAnswers:
    """Microphone -> live transcript of the student's answer (Windows; uses the app's speech-to-text)."""
    def __init__(self, log, on_text):
        self.log, self.on_text = log, on_text; self.muted = True; self.stt = None; self.streams = []; self.pa = None

    def start(self, folder):
        from audio import start_audio
        from stt.config import STTConfig
        from stt.stt_manager import STTManager
        cfg = STTConfig.from_env(); cfg.validate()
        self.pa, self.streams = start_audio(self.log, os.path.join(folder, 'audio'))
        def on_event(ev):
            if ev.get('marker') or self.muted or ev.get('speaker') != 'candidate' or not ev.get('is_final'): return
            self.on_text(ev.get('text', ''))
        self.stt = STTManager(self.streams, self.log, cfg, callback=on_event); self.stt.start()

    def stop(self):
        try:
            if self.stt: self.stt.stop(); self.stt.join(timeout=10)
            for s in self.streams: s.stop()
            for s in self.streams: s.join(timeout=5)
            if self.pa: self.pa.terminate()
        except Exception: pass


def run_window(real=False, total=8):
    from PyQt6.QtCore import QObject, pyqtSignal, Qt
    from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QMessageBox
    from panel.start_dialog import STYLE
    from panel.window import FitTextEdit
    from trainer.client import TrainerClient
    from session_log import SessionLog
    from stt.tts import speak

    class Bridge(QObject):
        question = pyqtSignal(str); result = pyqtSignal(dict); heard = pyqtSignal(str); status = pyqtSignal(str); failed = pyqtSignal(str)

    app = QApplication.instance() or QApplication([])
    client = TrainerClient()
    questions = []
    if real:
        try: questions = [q['question'] for q in client.question_bank().get('questions', [])][:total]
        except Exception as exc: questions = []; print('Question bank unavailable:', exc)
        if not questions:
            QMessageBox.information(None, 'Mock interview', 'No real questions recorded yet. Starting a mock with AI questions instead.')
    try: code = client.start_session(role='Mock interview')['code']
    except Exception as exc:
        QMessageBox.critical(None, 'Mock interview', f'AI server not reachable: {exc}\nStart it with START_HERE.bat.'); return
    data_dir = os.path.join(os.getenv('LOCALAPPDATA') or ROOT, 'HikaroInterviewSimulator') if getattr(sys, 'frozen', False) else ROOT
    log = SessionLog(os.path.join(data_dir, 'sessions'), code)
    ctl = MockController(client, log, total, questions, code)
    bridge = Bridge(); speaking = {'on': False}
    voice = VoiceAnswers(log, lambda text: bridge.heard.emit(text))
    if os.name == 'nt':
        try: voice.start(log.dir)
        except Exception as exc: print('Microphone unavailable, type your answers:', exc)

    win = QWidget(); win.setWindowTitle('MOCK INTERVIEW (practice) - AI Interview Practice'); win.setStyleSheet(STYLE.replace('QDialog', 'QWidget'))
    win.resize(640, 720); win.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint)
    lay = QVBoxLayout(win)
    title = QLabel('MOCK INTERVIEW'); title.setObjectName('title'); lay.addWidget(title)
    status = QLabel('Starting…'); status.setObjectName('muted'); lay.addWidget(status)
    qlabel = QLabel(''); qlabel.setWordWrap(True); qlabel.setStyleSheet('font-size:18px;font-weight:700;color:#eef2f7;padding:8px 0;'); lay.addWidget(qlabel)
    lay.addWidget(QLabel('Your answer (speak, or type here):'))
    answer = QPlainTextEdit(); answer.setFixedHeight(130); lay.addWidget(answer)
    buttons = QHBoxLayout()
    repeat = QPushButton('Repeat question'); nxt = QPushButton('Next question ▶'); nxt.setObjectName('primary'); finish = QPushButton('Finish')
    buttons.addWidget(repeat); buttons.addStretch(); buttons.addWidget(finish); buttons.addWidget(nxt); lay.addLayout(buttons)
    fb_title = QLabel('FEEDBACK'); fb_title.setObjectName('muted'); lay.addWidget(fb_title)
    feedback = FitTextEdit(40); lay.addWidget(feedback)
    better_title = QLabel('A BETTER ANSWER YOU COULD SAY'); better_title.setObjectName('muted'); lay.addWidget(better_title)
    better = FitTextEdit(60); lay.addWidget(better); lay.addStretch()

    def say(text):
        def run():
            speaking['on'] = True; voice.muted = True
            try: speak(text)
            finally:
                time.sleep(0.6); speaking['on'] = False; voice.muted = False   # ignore the speakers' own voice
                bridge.status.emit('Your turn: answer out loud, or type. Then press Next question.')
        threading.Thread(target=run, daemon=True).start()

    def show_question(q):
        qlabel.setText(q); answer.clear(); nxt.setEnabled(True)
        status.setText(f'Question {len(ctl.history) + 1} of {ctl.total if not ctl.questions else len(ctl.questions)} · listening after the question is read out')
        say(q)

    def show_result(result):
        feedback.setPlainText(result.get('feedback', '')); better.setPlainText(result.get('better_answer', ''))
        if ctl.done: end(); return
        show_question(ctl.question)

    def worker(fn, *args):
        def run():
            try:
                value = fn(*args)
                if isinstance(value, dict): bridge.result.emit(value)
                else: bridge.question.emit(value or '')
            except Exception as exc: bridge.failed.emit(str(exc))
        threading.Thread(target=run, daemon=True).start()

    def submit():
        nxt.setEnabled(False); voice.muted = True; status.setText('Checking your answer…')
        worker(ctl.submit, answer.toPlainText())

    finished = {'done': False}
    def end():
        if finished['done']: return
        finished['done'] = True; nxt.setEnabled(False); repeat.setEnabled(False)
        status.setText('Mock interview finished. Saving and sending to your trainer…'); app.processEvents()
        voice.stop(); log.close()
        try: client.upload_log(code, log.upload_bytes()); status.setText('Finished ✓ Saved and sent to your trainer (with AI notes). You can close this window.')
        except Exception as exc: status.setText(f'Finished. Upload failed ({exc}); the log is saved on this PC.')
        qlabel.setText('Well done! Review the feedback above, then try another mock.')

    bridge.question.connect(lambda q: show_question(q) if q else end())
    bridge.result.connect(show_result)
    bridge.heard.connect(lambda text: answer.setPlainText((answer.toPlainText() + ' ' + text).strip()))
    bridge.status.connect(status.setText)
    bridge.failed.connect(lambda msg: (status.setText('Error: ' + msg), nxt.setEnabled(True)))
    repeat.clicked.connect(lambda: say(qlabel.text())); nxt.clicked.connect(submit); finish.clicked.connect(end)
    win.closeEvent = lambda event: (end(), event.accept())
    win.show(); worker(ctl.start)
    app.exec()


if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--real', action='store_true'); ap.add_argument('--total', type=int, default=8)
    args = ap.parse_args()
    try:
        from dotenv import load_dotenv; load_dotenv(os.path.join(ROOT, '.env'))
    except ImportError: pass
    run_window(real=args.real, total=args.total)
