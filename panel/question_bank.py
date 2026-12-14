"""Question bank: every question you were asked (all sessions and mock interviews) in one place, with the
answer to practise and a button to run a mock interview with those real questions.

  python -m panel.question_bank
"""
import os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path: sys.path.insert(0, ROOT)


def run_window():
    from PyQt6.QtWidgets import QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QPushButton
    from panel.start_dialog import STYLE
    from panel.window import FitTextEdit
    from trainer.client import TrainerClient
    app = QApplication.instance() or QApplication([])
    client = TrainerClient()
    try: questions = client.question_bank().get('questions', [])
    except Exception as exc: questions = []; error = str(exc)
    else: error = ''
    win = QWidget(); win.setWindowTitle('Question bank - AI Interview Practice'); win.resize(900, 600)
    win.setStyleSheet(STYLE.replace('QDialog', 'QWidget'))
    lay = QVBoxLayout(win)
    title = QLabel('QUESTION BANK'); title.setObjectName('title'); lay.addWidget(title)
    info = QLabel(f'{len(questions)} question(s) you were asked. Select one to see the answer to practise.' if not error else f'Could not load: {error}')
    info.setObjectName('muted'); lay.addWidget(info)
    row = QHBoxLayout(); lay.addLayout(row, 1)
    lst = QListWidget(); row.addWidget(lst, 2)
    for q in questions: lst.addItem(f"{q['question']}   ·  asked {q['times_asked']}×, last {q['last_asked']}")
    right = QVBoxLayout(); row.addLayout(right, 3)
    heading = QLabel('ANSWER TO PRACTISE'); heading.setObjectName('muted'); right.addWidget(heading)
    answer = FitTextEdit(200); right.addWidget(answer); right.addStretch()
    def select(i):
        if 0 <= i < len(questions):
            answer.setPlainText(questions[i]['answer'] or '(No answer was saved for this question - try it in a mock interview.)')
    lst.currentRowChanged.connect(select)
    buttons = QHBoxLayout(); buttons.addStretch()
    mock = QPushButton('▶  Mock interview with these questions'); mock.setObjectName('primary'); mock.setEnabled(bool(questions))
    mock.clicked.connect(lambda: subprocess.Popen([sys.executable, '-m', 'panel.mock_window', '--real'], cwd=ROOT))
    buttons.addWidget(mock); lay.addLayout(buttons)
    if questions: lst.setCurrentRow(0)
    win.show(); app.exec()


if __name__ == '__main__':
    try:
        from dotenv import load_dotenv; load_dotenv(os.path.join(ROOT, '.env'))
    except ImportError: pass
    run_window()
