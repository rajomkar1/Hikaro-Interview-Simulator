import unittest, sys, types
from unittest import mock
from screen_context.code_reader import CodeContextReader, cursor_line_from_texts, window_around, caret_line_from_prefix

DOC = '\n'.join('line ' + str(i) for i in range(1, 30))


class ElementInfo:
    def __init__(self, ctype): self.control_type = ctype; self.process_id = 123


class FakeElement:
    def __init__(self, ctype='Document', value=DOC, text=''):
        self.element_info = ElementInfo(ctype); self._value = value; self._text = text
    def get_value(self):
        if self._value is None: raise RuntimeError('no value pattern')
        return self._value
    def window_text(self): return self._text
    def descendants(self, control_type=None): return []


class FakeWindow:
    def __init__(self, title, extra=()):
        self.title = title; self.elements = [FakeElement()] + list(extra)
    def window_text(self): return self.title
    def descendants(self, control_type=None):
        return [e for e in self.elements if control_type is None or e.element_info.control_type == control_type]


def read_with(window):
    fake = types.ModuleType('pywinauto')
    fake.Desktop = lambda backend: types.SimpleNamespace(get_active=lambda: window)
    with mock.patch.dict(sys.modules, {'pywinauto': fake}):
        return CodeContextReader().read_active()


class CodeReaderTests(unittest.TestCase):
    def test_uia_extracts_cursor_window_from_title(self):
        x = read_with(FakeWindow('demo.py - VS Code Ln 10'))
        self.assertEqual(x['method'], 'uia'); self.assertEqual(x['cursor_line'], 10)
        self.assertIn('line 10', x['text']); self.assertEqual(x['line_start'], 8); self.assertEqual(x['line_end'], 18)
        self.assertEqual(len(x['all_lines']), 29)

    def test_cursor_from_vscode_status_bar_button(self):
        status = FakeElement('Button', value=None, text='Ln 20, Col 4')
        x = read_with(FakeWindow('demo.py - project - Visual Studio Code', [status]))
        self.assertEqual(x['cursor_line'], 20); self.assertEqual(x['cursor_source'], 'status_bar')
        self.assertEqual((x['line_start'], x['line_end']), (18, 28))

    def test_latest_omits_full_file(self):
        r = CodeContextReader(); r._latest = {'text': 'a', 'all_lines': ['a']}
        self.assertNotIn('all_lines', r.latest())

    def test_helpers(self):
        self.assertEqual(cursor_line_from_texts(['', 'Line 7, Column 2']), 7)
        self.assertEqual(cursor_line_from_texts(['12:5']), 12)
        self.assertIsNone(cursor_line_from_texts(['Python 3.12', 'UTF-8']))
        self.assertEqual(window_around(['a'] * 100, 50)[:2], (48, 58))
        self.assertEqual(window_around(['a'] * 5, 1)[:2], (1, 5))
        self.assertEqual(window_around(['a'] * 50, None)[:2], (21, 50))
        self.assertEqual(caret_line_from_prefix('x\ny\nz'), 3)


if __name__ == '__main__':
    unittest.main()
