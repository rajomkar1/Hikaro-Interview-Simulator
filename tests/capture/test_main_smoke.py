"""Runs the real launcher (capture/main.py) end-to-end with Windows-only devices stubbed.

This catches crashes in the wiring between the capture, speech, listener, answer, coach and trainer parts (e.g. misspelled callbacks) that
unit tests of the individual agents cannot see.
"""
import os, sys, tempfile, types, unittest, pathlib
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[2]
CAPTURE = str(ROOT / 'capture')


class _Thread:
    def __init__(self, *a, **k): pass
    def start(self): pass
    def stop(self): pass
    def join(self, timeout=None): pass


class _Screen(_Thread):
    def latest_snapshot(self): return {'path': None, 'window': {'title': 'Editor'}, 'timestamp_ms': 0}


class _Inputs(_Thread):
    def __init__(self, log): self.m = _Thread(); self.k = _Thread()


class _Understanding(_Thread):
    def latest(self): return {}


class _Config:
    def __init__(self): self.vocabulary = []
    @classmethod
    def from_env(cls): return cls()
    def validate(self): pass


def _stub_modules():
    screen = types.ModuleType('screen')
    screen.ScreenCapture = _Screen; screen.set_dpi_aware = lambda: None
    screen.active_window = lambda: {'title': '', 'process': '', 'dpi': 96}
    understanding = types.ModuleType('screen_context.understanding'); understanding.ScreenUnderstanding = _Understanding
    inputs = types.ModuleType('input_events'); inputs.InputCapture = _Inputs
    audio = types.ModuleType('audio'); audio.start_audio = lambda log, out: (types.SimpleNamespace(terminate=lambda: None), [_Thread(), _Thread()])
    stt_manager = types.ModuleType('stt.stt_manager'); stt_manager.STTManager = _Thread
    stt_config = types.ModuleType('stt.config'); stt_config.STTConfig = _Config
    hotkeys = types.ModuleType('coach.hotkeys'); hotkeys.PracticeHotkeys = _Thread
    reader = types.ModuleType('screen_context.code_reader'); reader.CodeContextReader = _Thread
    return {'screen': screen, 'input_events': inputs, 'audio': audio, 'stt.stt_manager': stt_manager,
            'stt.config': stt_config, 'coach.hotkeys': hotkeys, 'screen_context.code_reader': reader,
            'screen_context.understanding': understanding,
            'PyQt6': None}  # forces the "panel unavailable" path (no display in CI)


class LauncherSmokeTest(unittest.TestCase):
    def test_full_pipeline_starts_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory() as out:
            argv = ['main.py', '--code', 'TEST-0001', '--out', out, '--stt', '--listener', '--answer', '--coach']
            env = {'TRAINER_API_URL': '', 'LISTENER_SILENCE_MS': '700'}
            stops_immediately = lambda sig, handler: handler()  # simulate Ctrl+C as soon as it is installed
            with patch.dict(sys.modules, _stub_modules()), patch.object(sys, 'argv', argv), \
                    patch.dict(os.environ, env), patch('signal.signal', stops_immediately), \
                    patch('builtins.print'):
                sys.path.insert(0, CAPTURE)
                try:
                    sys.modules.pop('main', None); sys.modules.pop('session_log', None)
                    import main as launcher
                    result = launcher.main()
                finally:
                    sys.path.remove(CAPTURE)
                    sys.modules.pop('main', None)
            self.assertIsNone(result)
            sessions = [p for p in pathlib.Path(out).iterdir() if p.is_dir()]
            self.assertEqual(len(sessions), 1)
            log_file = sessions[0] / 'events.jsonl.gz.enc'
            self.assertTrue(log_file.exists())
            self.assertFalse((sessions[0] / 'events.jsonl.enc').exists())  # no leftover line file
            raw = log_file.read_bytes()
            self.assertNotIn(b'session_start', raw)                       # encrypted at rest
            from capture.session_log import read_session_log
            types_ = [e['type'] for e in read_session_log(str(log_file), out)]
            self.assertEqual(types_[0], 'session_start'); self.assertEqual(types_[-1], 'session_end')


if __name__ == '__main__':
    unittest.main()
