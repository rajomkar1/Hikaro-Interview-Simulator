"""Start window: one button starts a PRACTICE SESSION (no code to type), plus "Prepare my profile".

It states plainly what is recorded, uploaded and sent to the AI before anything starts.
"""
import re, threading
from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtWidgets import (QApplication, QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QMessageBox,
                             QPlainTextEdit, QFileDialog, QListWidget, QFormLayout, QComboBox)

CODE_PATTERN = re.compile(r'^[A-Z0-9]{4}-[A-Z0-9]{4}$')
NOTICE = ('<b>This is a practice session.</b> The panel never controls your mouse or keyboard.<br>'
          '<b>Recorded on this PC (encrypted):</b> both sides\' audio, screen images, transcripts, key presses (hidden in '
          'password/login/payment windows), mouse events and the AI help shown.<br>'
          '<b>Sent to the AI service:</b> transcript context, your profile, editor text and a reduced screenshot when the screen matters.<br>'
          '<b>Uploaded to your trainer afterwards:</b> the text event log only (no audio, no screen images).')
STYLE = ('QDialog{background:#0f131a;color:#eef2f7;font-family:"Segoe UI";font-size:13px;} QLabel{color:#e2e8f0;} '
         'QLabel#title{color:#ffcc66;font-size:18px;font-weight:800;letter-spacing:1px;} QLabel#muted{color:#8f9bb0;font-size:12px;} '
         'QLineEdit,QPlainTextEdit,QListWidget{background:#1a212c;border:1px solid #2c3646;border-radius:8px;padding:6px;color:#eef2f7;} '
         'QPushButton{background:#1f2733;color:#c9d4e3;border:1px solid #2c3646;border-radius:8px;padding:8px 14px;font-weight:600;} '
         'QPushButton:hover{background:#273242;} QPushButton#primary{background:#2563eb;color:white;border:0;font-size:15px;padding:12px 18px;} '
         'QPushButton#primary:hover{background:#1d4ed8;}')


def normalise_code(text):
    code = re.sub(r'[^A-Za-z0-9]', '', text or '').upper()
    return code[:4] + '-' + code[4:8] if len(code) == 8 else (text or '').strip().upper()


def _app():
    return QApplication.instance() or QApplication([])


class _Bridge(QObject):
    done = pyqtSignal(object)


class PrepareDialog(QDialog):
    """'Prepare me': resume, target role, JD, instructions, GitHub projects and prep documents."""
    def __init__(self, client):
        super().__init__(); self.client = client; self.documents = []
        self.setWindowTitle('Prepare my profile - AI Interview Practice'); self.setMinimumWidth(560); self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        title = QLabel('PREPARE MY PROFILE'); title.setObjectName('title'); layout.addWidget(title)
        info = QLabel('Done once. Every practice session then knows your resume, projects and the job, and common questions are answered instantly.')
        info.setObjectName('muted'); info.setWordWrap(True); layout.addWidget(info)
        form = QFormLayout()
        row = QHBoxLayout(); self.resume = QLineEdit(); self.resume.setPlaceholderText('PDF, DOCX or TXT'); browse = QPushButton('Browse…')
        browse.clicked.connect(self._pick_resume); row.addWidget(self.resume); row.addWidget(browse); form.addRow('Resume', row)
        self.role = QLineEdit(); self.role.setPlaceholderText('e.g. Python Developer / Data Analyst'); form.addRow('Target role', self.role)
        self.level = QComboBox(); self.level.addItems(['Beginner (new to the topics)', 'Intermediate', 'Advanced'])
        form.addRow('My level', self.level)
        self.jd = QPlainTextEdit(); self.jd.setPlaceholderText('Paste the job description'); self.jd.setFixedHeight(90); form.addRow('Job description', self.jd)
        self.instructions = QPlainTextEdit(); self.instructions.setPlaceholderText('Anything the AI should know: background, preferences, notes')
        self.instructions.setFixedHeight(60); form.addRow('Instructions', self.instructions)
        self.repos = QPlainTextEdit(); self.repos.setPlaceholderText('https://github.com/you/project (one per line, public)'); self.repos.setFixedHeight(55)
        form.addRow('GitHub projects', self.repos)
        drow = QVBoxLayout(); self.doc_list = QListWidget(); self.doc_list.setFixedHeight(60); add = QPushButton('Add documents…')
        add.clicked.connect(self._pick_docs); drow.addWidget(self.doc_list); drow.addWidget(add); form.addRow('Prep documents', drow)
        layout.addLayout(form)
        self.status = QLabel(''); self.status.setObjectName('muted'); self.status.setWordWrap(True); layout.addWidget(self.status)
        buttons = QHBoxLayout(); buttons.addStretch(); close = QPushButton('Close'); close.clicked.connect(self.reject)
        self.go = QPushButton('Prepare (1-4 min)'); self.go.setObjectName('primary'); self.go.clicked.connect(self._prepare)
        buttons.addWidget(close); buttons.addWidget(self.go); layout.addLayout(buttons)
        self.bridge = _Bridge(); self.bridge.done.connect(self._finished)

    def _pick_resume(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Choose your resume', '', 'Resume (*.pdf *.docx *.txt *.md)')
        if path: self.resume.setText(path)

    def _pick_docs(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'Choose prep documents', '', 'Documents (*.pdf *.docx *.txt *.md)')
        for p in paths:
            if p not in self.documents: self.documents.append(p); self.doc_list.addItem(p.replace('\\', '/').split('/')[-1])

    def _prepare(self):
        if not (self.resume.text().strip() or self.jd.toPlainText().strip()):
            QMessageBox.information(self, 'Prepare', 'Add at least your resume or the job description.'); return
        self.go.setEnabled(False); self.status.setText('Preparing… reading your resume, projects and the job, writing ready answers. Keep this window open.')
        args = dict(resume_path=self.resume.text().strip(), role=self.role.text().strip(), job_description=self.jd.toPlainText().strip(),
                    instructions=self.instructions.toPlainText().strip(), github_repos=self.repos.toPlainText().strip(), document_paths=list(self.documents),
                    experience_level=self.level.currentText().split(' ')[0])
        def work():
            try: self.bridge.done.emit(self.client.save_profile(**args))
            except Exception as exc: self.bridge.done.emit(exc)
        threading.Thread(target=work, daemon=True).start()

    def _finished(self, result):
        self.go.setEnabled(True)
        if isinstance(result, Exception):
            self.status.setText(f'Could not prepare: {result}'); return
        errors = result.get('repository_errors') or []
        self.status.setText(f"Ready ✓  {result.get('prepared_question_count', 0)} prepared answers, {result.get('repository_count', 0)} project(s), "
                            f"{len(result.get('documents') or [])} document(s)." + (f"  {len(errors)} repository link(s) could not be read." if errors else ''))


class StartDialog(QDialog):
    def __init__(self, client=None):
        super().__init__(); self.client = client
        self.setWindowTitle('PRACTICE SESSION - Hikaro Interview Simulator')
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setMinimumWidth(480); self.setStyleSheet(STYLE)
        layout = QVBoxLayout(self)
        title = QLabel('PRACTICE SESSION'); title.setObjectName('title'); layout.addWidget(title)
        self.profile_label = QLabel(''); self.profile_label.setWordWrap(True); layout.addWidget(self.profile_label)
        notice = QLabel(NOTICE); notice.setWordWrap(True); notice.setObjectName('muted'); layout.addWidget(notice)
        buttons = QHBoxLayout()
        prepare = QPushButton('Prepare my profile'); prepare.clicked.connect(self._prepare); buttons.addWidget(prepare); buttons.addStretch()
        start = QPushButton('▶  Start practice session'); start.setObjectName('primary'); start.setDefault(True); start.clicked.connect(self.accept)
        buttons.addWidget(start); layout.addLayout(buttons)
        self._refresh()

    def _refresh(self):
        status = {}
        try: status = self.client.profile_status() if self.client else {}
        except Exception: status = {'error': True}
        if status.get('prepared'):
            text = (f"<span style='color:#5bd69a'>● Profile ready</span> - {status.get('role') or 'role not set'}, "
                    f"{status.get('prepared_question_count', 0)} prepared answers, {status.get('repository_count', 0)} project(s), "
                    f"{len(status.get('documents') or [])} document(s).")
        elif status.get('error'):
            text = "<span style='color:#ff7b7b'>● AI server not reachable</span> - start it with START_HERE.bat."
        else:
            text = "<span style='color:#ffb547'>● No profile yet</span> - click <b>Prepare my profile</b> for answers about your own resume and projects."
        self.profile_label.setText(text)

    def _prepare(self):
        if not self.client: return
        PrepareDialog(self.client).exec(); self._refresh()


def ask_start(client=None):
    """Show the start window; True when the student pressed Start."""
    _app()
    return StartDialog(client).exec() == QDialog.DialogCode.Accepted


def run_prepare(client):
    _app(); PrepareDialog(client).exec()


def show_error(message, title='PRACTICE SESSION'):
    try:
        _app(); QMessageBox.critical(None, title, message)
    except Exception:
        pass


if __name__ == '__main__':
    # `python -m panel.start_dialog prepare` opens "Prepare my profile" on its own (used by START_HERE.bat).
    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        from dotenv import load_dotenv; load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))
    except ImportError: pass
    from trainer.client import TrainerClient
    run_prepare(TrainerClient())
