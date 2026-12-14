# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for the student desktop app (Windows). Build with packaging\build_windows.bat.
# One-folder build: starts faster than one-file and is less likely to be flagged by antivirus.
import os
ROOT = os.path.abspath(os.path.join(SPECPATH, '..'))

hidden = [
    'pyaudiowpatch', 'pynput.keyboard._win32', 'pynput.mouse._win32', 'pywinauto', 'comtypes', 'comtypes.stream',
    'PyQt6.sip', 'cryptography', 'websockets', 'websockets.asyncio.client', 'websockets.legacy.client', 'psutil', 'mss', 'PIL',
    'answer.client', 'answer.payload', 'answer.net', 'coach.agent', 'coach.hotkeys', 'coach.typing', 'coach.lifecycle',
    'listener.agent', 'listener.classifier', 'listener.memory', 'stt.stt_manager', 'stt.config', 'stt.deepgram_client',
    'stt.transcript', 'stt.audio_input', 'stt.whisper_local', 'panel.window', 'panel.start_dialog',
    'screen_context.code_reader', 'code_testing.runner', 'trainer.client', 'screen', 'audio', 'input_events',
    'session_log', 'local_crypto', 'answer.rag', 'answer.matching', 'stt.tts', 'stt.groq_stt', 'panel.mock_window', 'panel.question_bank',
    'coach.lifecycle', 'coach.typing', 'screen_context.understanding',
]
# Server-side code and heavy unused packages are not part of the student app.
excludes = ['fastapi', 'uvicorn', 'starlette', 'pypdf', 'docx', 'listener_server', 'prep', 'trainer.router',
            'trainer.storage', 'tkinter', 'matplotlib']

a = Analysis([os.path.join(ROOT, 'capture', 'main.py')],
             pathex=[ROOT, os.path.join(ROOT, 'capture')],
             hiddenimports=hidden, excludes=excludes, noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='HikaroInterviewSimulator',
          console=False,            # windowed app: start window + panel; errors are shown as dialogs
          disable_windowed_traceback=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name='HikaroInterviewSimulator')
