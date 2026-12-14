"""Global practice hotkeys (work while another window - Zoom, the editor - is focused).

  Ctrl+Shift+A  answer the latest question now          (HOTKEY_ANSWER)
  Ctrl+Shift+S  screenshot -> solve what is on screen     (HOTKEY_SOLVE)
  Ctrl+Shift+H  hide / show the practice panel           (HOTKEY_TOGGLE)
  Ctrl+Shift+1..5  quick buttons 1-5 on the panel        (HOTKEY_ACTION1..5)
  F8 / F9 / F10 stuck (fresh answer) / stronger retry / shorter
Ctrl+Enter (send typed chat, or answer now) works inside the panel when it is focused.
Key combos use pynput's format, e.g. HOTKEY_SOLVE=<ctrl>+<alt>+s.
"""
import os
from pynput import keyboard

DEFAULT_COMBOS = {'answer': '<ctrl>+<shift>+a', 'solve': '<ctrl>+<shift>+s', 'toggle': '<ctrl>+<shift>+h',
                  **{f'action{i}': f'<ctrl>+<shift>+{i}' for i in range(1, 6)}}


def combos():
    return {name: os.getenv('HOTKEY_' + name.upper(), default).strip() or default for name, default in DEFAULT_COMBOS.items()}


class PracticeHotkeys:
    def __init__(self, on_f8, on_f9, on_f10, on_answer=None, on_solve=None, on_toggle=None, on_action=None):
        self.callbacks = {keyboard.Key.f8: on_f8, keyboard.Key.f9: on_f9, keyboard.Key.f10: on_f10}
        actions = {'answer': on_answer, 'solve': on_solve, 'toggle': on_toggle}
        if on_action:   # on_action(index) for quick buttons 1-5 (index 0-4)
            actions.update({f'action{i}': (lambda n=i - 1: on_action(n)) for i in range(1, 6)})
        self.combo_map = {combo: self._safe(actions[name]) for name, combo in combos().items() if actions.get(name)}
        self.listener = None; self.combo_listener = None

    @staticmethod
    def _safe(callback):
        def run():
            try: callback()
            except Exception: pass
        return run

    def start(self):
        self.listener = keyboard.Listener(on_press=self._press); self.listener.start()
        if self.combo_map:
            self.combo_listener = keyboard.GlobalHotKeys(self.combo_map); self.combo_listener.start()

    def _press(self, key):
        callback = self.callbacks.get(key)
        if callback:
            try: callback()
            except Exception: pass

    def stop(self):
        if self.listener: self.listener.stop()
        if self.combo_listener: self.combo_listener.stop()
