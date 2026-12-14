"""Coding questions: test cases from the screen -> tests run in the background -> panel shows pass/fail."""
import os, time, unittest

TWO_SUM = '''def two_sum(nums, target):
    seen = {}
    for i, n in enumerate(nums):
        if target - n in seen:
            return [seen[target - n], i]
        seen[n] = i
if __name__ == "__main__":
    print(two_sum(list(map(int, input().split())), int(input())))   # must not run / hang in the checker
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        from code_testing.runner import BackgroundCodeRunner
        self.r = BackgroundCodeRunner(timeout=3)

    def test_python_tests_pass_and_fail_with_details(self):
        x = self.r.run(TWO_SUM, 'python', [{'query': 'two_sum([2, 7, 11, 15], 9)', 'expected': '[0, 1]'},
                                           {'query': 'two_sum([3, 3], 6)', 'expected': '[1, 0]'}])
        self.assertFalse(x['ok']); self.assertEqual((x['passed'], x['total']), (1, 2)); self.assertEqual(x['message'], '1/2 tests passed.')
        failing = x['tests'][1]; self.assertFalse(failing['passed']); self.assertEqual(failing['got'], '[0, 1]')
        ok = self.r.run(TWO_SUM, 'python', [{'query': 'two_sum([3, 3], 6)', 'expected': '[0, 1]'}])
        self.assertTrue(ok['ok']); self.assertEqual(ok['message'], 'All 1 tests passed.')

    def test_errors_are_reported_not_hung(self):
        self.assertIn('failed to load', self.r.run('def f(:', 'python', [{'query': 'f()', 'expected': '1'}])['message'])
        crash = self.r.run('def f(x):\n    return 1 / x', 'python', [{'query': 'f(0)', 'expected': '0'}])
        self.assertIn('ZeroDivisionError', crash['tests'][0]['error'])
        self.assertIn('timed out', self.r.run('while True: pass', 'python', [{'query': '1', 'expected': '1'}])['message'])
        printed = self.r.run('print("hello")\ndef f():\n    return 2', 'python', [{'query': 'f()', 'expected': '2'}])
        self.assertTrue(printed['ok']); self.assertEqual(printed['stdout'], 'hello')

    def test_sql_expected_rows(self):
        code = "CREATE TABLE emp(name TEXT, salary INT); INSERT INTO emp VALUES('a', 10), ('b', 30), ('c', 20);"
        good = self.r.run(code, 'sql', [{'query': 'SELECT name FROM emp ORDER BY salary DESC LIMIT 2', 'expected': "[('b',), ('c',)]"}])
        self.assertTrue(good['ok'])
        bad = self.r.run(code, 'sql', [{'query': 'SELECT name FROM emp ORDER BY salary LIMIT 2', 'expected': "[('b',), ('c',)]"}])
        self.assertFalse(bad['ok']); self.assertEqual(bad['message'], '0/1 tests passed.')


class ScreenProblemTests(unittest.TestCase):
    def test_new_problem_triggers_once_sticky_and_own_windows_skipped(self):
        from screen_context.understanding import ScreenUnderstanding
        now = [0.0]; snap = {'path': 'a.jpg', 'window': {'title': 'Two Sum - LeetCode - Chrome', 'process': 'chrome.exe'}}; found = []
        problem = {'screen_context': 'Two Sum on LeetCode', 'problem_statement': 'Given nums and target return indices.', 'relevant': True,
                   'is_coding_problem': True, 'language': 'python', 'starter_code': 'def two_sum(nums, target):',
                   'test_cases': [{'input': 'nums = [2,7,11,15], target = 9', 'expected_output': '[0,1]'}]}
        replies = {'Two Sum - LeetCode - Chrome': problem,
                   'solution.py - VS Code': {'screen_context': 'Editor', 'problem_statement': '', 'relevant': True, 'is_coding_problem': False, 'test_cases': []}}
        s = ScreenUnderstanding(lambda: dict(snap), describer=lambda att, w: replies[w['title']], clock=lambda: now[0],
                                attachment=lambda p: {'base64': 'x'}, on_new_problem=found.append)
        s.tick(); now[0] = 2; self.assertTrue(s.tick())
        self.assertEqual(len(found), 1); self.assertEqual(found[0]['test_cases'][0]['expected_output'], '[0,1]')
        snap.update(path='b.jpg', window={'title': 'solution.py - VS Code', 'process': 'code.exe'}); now[0] = 3; s.tick(); now[0] = 7; self.assertTrue(s.tick())
        self.assertEqual(s.coding_problem()['starter_code'], 'def two_sum(nums, target):')   # sticky after switching to the editor
        snap.update(path='c.jpg', window={'title': 'Two Sum - LeetCode - Chrome', 'process': 'chrome.exe'}); now[0] = 20; s.tick(); now[0] = 30; s.tick()
        self.assertEqual(len(found), 1)                                                        # same problem: no second trigger
        snap.update(path='d.jpg', window={'title': 'AI Interview Practice', 'process': 'cmd.exe'}); now[0] = 50; s.tick(); now[0] = 60
        self.assertFalse(s.tick())                                                             # our own console is never described


class CoachCodingTests(unittest.TestCase):
    def test_duplicate_coding_requests_within_seconds_are_skipped(self):
        from coach.agent import CoachAgent
        c = CoachAgent(); sent = []
        c._call = lambda payload: sent.append(payload['type']); c._quick = lambda *a: None
        c.request('coding', 'problem from screen', {'test_cases': [{'input': '1', 'expected_output': '1'}], 'language': 'python'})
        self.assertIsNone(c.request('coding', 'can you solve this?'))     # interviewer says it a moment later
        c.request('coding', 'again', force=True)
        time.sleep(0.05); self.assertEqual(sent, ['coding', 'coding'])

    def test_screen_language_used_when_no_editor_file(self):
        from coach.agent import CoachAgent
        c = CoachAgent(context_provider=lambda: {'problem_language': 'sql'}); sent = []
        c._call = lambda payload: sent.append(payload); c._quick = lambda *a: None
        c.request('coding', 'top 2 salaries'); time.sleep(0.05)
        self.assertEqual(sent[0]['language'], 'sql')


class ServerSchemaTests(unittest.TestCase):
    def test_schemas_carry_test_cases(self):
        import listener_server.app as app
        self.assertIn('test_cases', app.SCREEN_SCHEMA['required']); self.assertIn('starter_code', app.SCREEN_SCHEMA['required'])
        self.assertIn('expected', app.COACH_SCHEMA['properties']['tests']['items']['required'])


class PanelCodingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try: from PyQt6.QtWidgets import QApplication
        except Exception as exc: raise unittest.SkipTest(f'PyQt6 unavailable: {exc}')
        cls.app = QApplication.instance() or QApplication([])

    def test_coding_card_shows_code_and_tests(self):
        from panel.window import PracticePanel, status_colour, GREEN, RED, BLUE, MUTED
        p = PracticePanel('T'); p.resize(900, 700); p.show(); self.app.processEvents()
        test = {'ok': False, 'message': '1/2 tests passed.', 'tests': [{'call': 'f(1)', 'passed': True, 'got': '1', 'expected': '1'},
                                                                        {'call': 'f(2)', 'passed': False, 'got': '3', 'expected': '2'}]}
        p.set_coach({'show': True, 'request_type': 'coding', 'text': 'Use recursion.', 'code': 'def f(x):\n    return x', 'test_result': test})
        self.app.processEvents()
        text = p.coach_text.toPlainText()
        self.assertIn('def f(x):', text); self.assertIn('    return x', text); self.assertIn('f(2)', text); self.assertIn('expected 2', text)
        self.assertIn('1/2 tests passed', p.code_text.toPlainText()); self.assertTrue(p.code_card.isVisible())
        self.assertEqual((status_colour('Answer ready'), status_colour('Code check failed'), status_colour('Thinking…'), status_colour('Listening…')),
                         (GREEN, RED, BLUE, MUTED))
        p.set_coach({'show': True, 'request_type': 'coding', 'text': 'Quick idea', 'preview': True})
        self.assertIn('full solution coming', p.coach_title.text())


if __name__ == '__main__':
    unittest.main()
