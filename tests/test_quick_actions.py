"""Quick buttons: catalogue, per-question recommendations, smart extras, pre-load, tabs, hotkeys, log export."""
import json, os, sys, threading, time, types, unittest
from unittest.mock import patch


class Resp:
    def __init__(self, lines, delay=0.0): self.lines = lines; self.delay = delay
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def __iter__(self):
        for line in self.lines:
            if self.delay: time.sleep(self.delay)
            yield line
    def read(self): return b''.join(self.lines)


def sse(*texts):
    return [f'data: {json.dumps({"type": "text", "text": t})}\n'.encode() for t in texts] + [b'data: [DONE]\n']


class CatalogueTests(unittest.TestCase):
    def test_categories_and_recommendations(self):
        from answer import actions as a
        self.assertEqual(a.category({'round_type': 'HR'}, 'Tell me about yourself'), 'hr')
        self.assertEqual(a.category({'round_type': 'technical'}, 'Write a function to reverse a string'), 'coding')
        self.assertEqual(a.category({'round_type': 'technical'}, 'Write a SQL query to find the second highest salary'), 'sql')
        self.assertEqual(a.category({'round_type': 'technical', 'topic_source': 'project'}, 'Why did you pick Redis?'), 'project')
        self.assertEqual(a.category({'round_type': 'technical'}, 'What is polymorphism?'), 'concept')
        self.assertEqual(a.recommend({'round_type': 'technical'}, 'What is polymorphism?'), ['real_example', 'code_example', 'technical'])
        # the Listener's AI pick wins; invalid / fixed ids are ignored and the rest is filled from the category
        self.assertEqual(a.recommend({'round_type': 'HR'}, 'Tell me about yourself', ['confident', 'simple', 'bogus']), ['confident', 'star', 'personal'])
        for ids in a.RECOMMENDED.values(): self.assertTrue(all(i in a.ACTIONS for i in ids))

    def test_every_instruction_keeps_answers_short(self):
        from answer import actions as a
        for aid, (label, instruction) in a.ACTIONS.items():
            self.assertTrue(label and len(label) <= 24, aid)
            self.assertRegex(instruction, r'(2-5|2-3|1-2|at most \d+|one line each|12 short lines)', aid)

    def test_buttons_fixed_recommended_and_smart_extras(self):
        from answer import actions as a
        cl = {'round_type': 'technical', 'suggested_actions': ['compare']}
        pred = [{'question': 'How would you choose the columns for a composite index on a big table?', 'answer': 'I look at the WHERE clause first.'}]
        b = a.buttons(cl, 'What is an index?', 'An index is like a B-tree lookup.', 'Beginner', ['PostgreSQL'], pred)
        ids = [x['id'] for x in b]
        self.assertEqual(ids[:2], ['simple', 'detail']); self.assertEqual(ids[2], 'compare'); self.assertEqual(len(ids), 7)
        self.assertEqual(ids[5], 'term:b-tree'); self.assertEqual(b[5]['label'], 'What is b-tree?')   # not 'index': that was asked
        self.assertTrue(b[6]['label'].startswith('Q: ') and b[6]['label'].endswith('…')); self.assertEqual(b[6]['answer'], pred[0]['answer'])
        # term button only for Beginner level; no predicted question -> no extra
        self.assertEqual(len(a.buttons(cl, 'What is an index?', 'An index is like a B-tree.', 'Advanced')), 5)
        self.assertIsNone(a.hard_term('I like teamwork'))
        self.assertEqual(a.hard_term('We used FastAPI with JWT', ['FastAPI']), 'FastAPI')
        self.assertEqual(a.hard_term('We used FastAPI with JWT', ['FastAPI'], 'Why FastAPI?'), 'jwt')


class ListenerSchemaTests(unittest.TestCase):
    def test_listener_picks_buttons_in_the_same_call(self):
        import listener_server.app as app_mod
        from answer import actions as a
        schema = app_mod.LISTENER_SCHEMA
        self.assertIn('suggested_actions', schema['required'])
        self.assertEqual(schema['properties']['suggested_actions']['items']['enum'], a.RECOMMENDABLE)
        self.assertIn('suggested_actions', app_mod.LISTENER_SYSTEM)
        from listener.agent import ListenerAgent
        agent = ListenerAgent(types.SimpleNamespace(now_ms=lambda: 0, log=lambda *x, **k: None), classifier=None, update_interval=0)
        self.assertEqual(agent._normalize({'speech_type': 'new_question', 'suggested_actions': ['dry_run', 'edge_cases', 'line_by_line', 'x']})['suggested_actions'],
                         ['dry_run', 'edge_cases', 'line_by_line'])
        self.assertEqual(agent._normalize({'speech_type': 'new_question'})['suggested_actions'], [])

    def test_prompts_ask_for_short_answers(self):
        import listener_server.app as app_mod
        self.assertIn('never more than 6', app_mod.ANSWER_SYSTEM); self.assertIn('2-5 spoken lines', app_mod.CHAT_RULES)
        self.assertIn('simpler, never longer', app_mod.ANSWER_SYSTEM); self.assertNotIn('bullet explanation', app_mod.ANSWER_SYSTEM)


class AgentActionTests(unittest.TestCase):
    def make(self, level='Beginner', preload=True):
        from answer.client import AnswerAgent
        self.sent = []; self.shown = []; self.logged = []
        def fake(req, timeout=None):
            body = json.loads(req.data); self.sent.append((req.full_url, body))
            if req.full_url.endswith('/answer/stream'): return Resp(sse('An index is a sorted lookup, like a B-tree.\n', 'It makes reads fast.'))
            return Resp(sse('Result for ', body['instruction'].split(']')[0].strip('[')), delay=0.01)
        self.patch = patch('urllib.request.urlopen', fake); self.patch.start(); self.addCleanup(self.patch.stop)
        log = types.SimpleNamespace(log=lambda kind, **kw: self.logged.append((kind, kw)))
        a = AnswerAgent(callback=lambda k, v: self.shown.append((k, v)), context_provider=lambda: {'experience_level': level}, log=log)
        a.preload = preload; a.gate.mode = 'off'
        return a

    def wait(self, cond, timeout=3):
        end = time.time() + timeout
        while time.time() < end and not cond(): time.sleep(0.01)
        self.assertTrue(cond())

    def ask(self, a, qid='q1', text='What is an index in PostgreSQL?'):
        a.start_question({'question_id': qid, 'text': text, 'classification': {'speech_type': 'new_question', 'round_type': 'technical',
                          'suggested_actions': ['compare', 'real_example', 'code_example']}}, show=True, final=True)
        a._worker.join(3)

    def test_buttons_sent_then_refreshed_with_term_and_top_button_preloaded(self):
        a = self.make()
        self.ask(a)
        actions = [v for k, v in self.shown if k == 'actions']
        self.assertEqual([b['id'] for b in actions[0]['buttons']][:5], ['simple', 'detail', 'compare', 'real_example', 'code_example'])
        self.assertIn('term:b-tree', [b['id'] for b in actions[-1]['buttons']])            # after the answer: "What is B-tree?"
        self.wait(lambda: ('q1', 'compare') in a._results and a._results[('q1', 'compare')]['done'])
        self.assertTrue(any(u.endswith('/answer/chat') and b['instruction'].startswith('[Compare]') for u, b in self.sent))
        self.assertFalse([v for k, v in self.shown if k == 'tab'])                           # pre-load is silent
        a.run_action_index(2)                                                                # Ctrl+Shift+3 -> instant
        tab = [v for k, v in self.shown if k == 'tab'][-1]
        self.assertEqual((tab['id'], tab['done'], tab['active']), ('compare', True, True)); self.assertIn('Result for Compare', tab['text'])
        self.assertEqual(sum(1 for u, b in self.sent if b.get('instruction', '').startswith('[Compare]')), 1)   # not asked twice
        self.assertTrue(any(k == 'answer_action' and kw['preloaded'] and kw['instant'] for k, kw in self.logged))

    def test_click_streams_into_a_tab_with_current_answer(self):
        a = self.make(preload=False)
        self.ask(a)
        a.run_action('simple').join(3)
        tabs = [v for k, v in self.shown if k == 'tab' and v['id'] == 'simple']
        self.assertFalse(tabs[0]['done']); self.assertTrue(tabs[-1]['done']); self.assertEqual(tabs[-1]['text'], 'Result for Explain simply')
        body = [b for u, b in self.sent if u.endswith('/answer/chat')][-1]
        self.assertIn('It makes reads fast.', body['current_answer']); self.assertIn('2-5 short spoken lines', body['instruction'])
        self.assertTrue(any(k == 'answer_action_completed' and kw['action'] == 'simple' for k, kw in self.logged))
        self.assertIsNone(a.run_action_index(9))

    def test_predicted_button_is_instant_and_new_question_resets(self):
        a = self.make(preload=False)
        self.ask(a)
        a._predicted_for['q1'] = [{'question': 'How do you choose index columns?', 'answer': 'I check the WHERE clause first.'}]
        a._refresh_buttons('q1')
        pid = [b for b in a._buttons if b['id'].startswith('predicted:')][0]['id']
        self.assertIsNone(a.run_action(pid))
        self.assertEqual([v for k, v in self.shown if k == 'tab'][-1]['text'], 'I check the WHERE clause first.')
        self.ask(a, 'q2', 'Tell me about a conflict in your team')
        self.assertEqual(a._results, {}); self.assertIsNone(a._active_action)
        self.assertEqual([b['id'] for b in a._buttons][2:5], ['compare', 'real_example', 'code_example'])

    def test_new_question_cancels_a_running_button(self):
        a = self.make(preload=False)
        self.ask(a)
        thread = a.run_action('detail')
        self.ask(a, 'q2', 'Explain normalization in databases')
        thread.join(3)
        self.assertNotIn(('q1', 'detail'), a._results)
        self.assertFalse([v for k, v in self.shown if k == 'tab' and v['question_id'] == 'q1' and v['done']])


class SpokenFollowUpTests(AgentActionTests):
    """The interviewer asks for a button out loud: no click, and no new AI call when it is already prepared."""
    def follow(self, a, qid, text, speech='follow_up'):
        a.start_question({'question_id': qid, 'text': text, 'classification': {'speech_type': speech, 'round_type': 'technical'}}, show=True, final=True)

    def test_prepared_button_becomes_the_answer_instantly(self):
        a = self.make()
        self.ask(a)                                                     # preloads 'compare'
        self.wait(lambda: ('q1', 'compare') in a._results and a._results[('q1', 'compare')]['done'])
        streams = len([u for u, b in self.sent if u.endswith('/answer/stream')])
        self.follow(a, 'q2', 'What is the difference, compare it for me')
        answers = [v for k, v in self.shown if k == 'answer']
        self.assertEqual(answers[-1], 'Result for Compare'); self.assertEqual(a._source, 'button')
        self.assertEqual(len([u for u, b in self.sent if u.endswith('/answer/stream')]), streams)   # no new answer call
        self.assertTrue(any(k == 'button_answer_hit' and kw['ready'] for k, kw in self.logged))
        self.wait(lambda: ('q2', 'real_example') in a._results)       # the follow-up gets its own buttons + preload

    def test_running_preload_streams_into_the_answer(self):
        a = self.make(preload=False)
        self.ask(a)
        a.run_action('code_example', visible=False)                      # still streaming (slow fake)
        self.follow(a, 'q2', 'iska code example dikhao')
        self.assertEqual(a._source, 'button'); self.assertFalse(a._generated)
        self.wait(lambda: a._generated)
        self.assertEqual([v for k, v in self.shown if k == 'answer'][-1], 'Result for Code example')
        self.assertEqual([v for k, v in self.shown if k == 'status'][-1], 'Answer ready')
        self.assertFalse([v for k, v in self.shown if k == 'tab'])         # shown as the answer, not as a tab
        a.on_listener_event({'event': 'question_ready', 'question_id': 'q2'})
        self.assertEqual(len([u for u, b in self.sent if u.endswith('/answer/stream')]), 1)

    def test_new_topic_and_unprepared_buttons_get_a_live_answer(self):
        a = self.make()
        self.ask(a)
        self.wait(lambda: ('q1', 'compare') in a._results and a._results[('q1', 'compare')]['done'])
        self.follow(a, 'q2', 'Give me a code example of polymorphism', speech='new_question')
        self.assertEqual(a._source, 'live'); a._worker.join(3)
        self.follow(a, 'q3', 'Can you explain it in simple words')   # 'simple' was never prepared -> live
        self.assertEqual(a._source, 'live'); a._worker.join(3)

    def test_follow_ups_are_not_answered_from_the_word_cache(self):
        a = self.make(preload=False)
        self.ask(a); self.follow(a, 'q2', 'Can you give an example'); a._worker.join(3)
        self.ask(a, 'q3', 'What is normalization in databases?')
        n = len([u for u, b in self.sent if u.endswith('/answer/stream')])
        self.follow(a, 'q4', 'Can you give an example')
        self.assertEqual(a._source, 'live'); a._worker.join(3)
        self.assertEqual(len([u for u, b in self.sent if u.endswith('/answer/stream')]), n + 1)

    def test_short_spoken_follow_up_starts_before_four_words(self):
        a = self.make()
        self.ask(a)
        self.wait(lambda: ('q1', 'compare') in a._results and a._results[('q1', 'compare')]['done'])
        a.on_listener_event({'event': 'question_partial', 'question_id': 'q2', 'text': 'compare them', 'classification': {'speech_type': 'follow_up'}})
        self.assertEqual((a._qid, a._source), ('q2', 'button'))

    def test_false_start_keeps_the_previous_answer(self):
        a = self.make()
        self.ask(a)
        self.wait(lambda: ('q1', 'compare') in a._results and a._results[('q1', 'compare')]['done'])
        self.follow(a, 'h1', 'What a great project that was', speech='new_question'); a._worker.join(3)
        a.cancel('h1')
        self.follow(a, 'q2', 'Can you compare it')
        self.assertEqual(a._source, 'button')


class HotkeyTests(unittest.TestCase):
    def test_ctrl_shift_1_to_5(self):
        fake = types.ModuleType('pynput'); kb = types.SimpleNamespace(Key=types.SimpleNamespace(f8='f8', f9='f9', f10='f10'), Listener=None, GlobalHotKeys=None)
        fake.keyboard = kb; pressed = []
        with patch.dict(sys.modules, {'pynput': fake, 'pynput.keyboard': kb}):
            sys.modules.pop('coach.hotkeys', None)
            import coach.hotkeys as hk
            with patch.dict(os.environ, {'HOTKEY_ACTION5': '<ctrl>+<alt>+5'}):
                h = hk.PracticeHotkeys(lambda: 0, lambda: 0, lambda: 0, on_action=pressed.append)
            for combo in ('<ctrl>+<shift>+1', '<ctrl>+<shift>+3', '<ctrl>+<alt>+5'): h.combo_map[combo]()
            self.assertNotIn('<ctrl>+<shift>+5', h.combo_map)
        sys.modules.pop('coach.hotkeys', None)
        self.assertEqual(pressed, [0, 2, 4])


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        try: from PyQt6.QtWidgets import QApplication
        except Exception as exc: raise unittest.SkipTest(f'PyQt6 unavailable: {exc}')
        cls.app = QApplication.instance() or QApplication([])

    def test_chips_tabs_and_reset(self):
        from panel.window import PracticePanel, action_html
        p = PracticePanel('T'); p.resize(600, 640); p.show(); self.app.processEvents()
        clicked, back = [], []
        p.action_requested.connect(clicked.append); p.answer_tab_selected.connect(lambda: back.append(1))
        p.clear_question({'question_id': 'q1', 'text': 'What is an index?'})
        p.set_answer('An index is a sorted lookup.\nIt makes reads fast.')
        p.set_actions({'question_id': 'q1', 'buttons': [{'id': 'simple', 'label': 'Explain simply'}, {'id': 'detail', 'label': 'More detail'},
                                                         {'id': 'code_example', 'label': 'Code example'}, {'id': 'term:b-tree', 'label': 'What is B-tree?'}]})
        self.app.processEvents()
        chips = [p.chips.itemAt(i).widget() for i in range(p.chips.count())]
        self.assertEqual([c.text() for c in chips][:3], ['1 · Explain simply', '2 · More detail', '3 · Code example'])
        chips[2].click(); self.assertEqual(clicked, ['code_example'])
        p.set_tab({'question_id': 'q1', 'id': 'code_example', 'label': 'Code example', 'text': 'Code below\n```\nprint(1)\n```', 'done': False, 'active': True})
        self.assertTrue(p.tabs.isVisible()); self.assertEqual(p.tabs.count(), 2); self.assertEqual(p.tabs.tabText(1), 'Code example …')
        self.assertIn('print(1)', p.answer.toPlainText()); self.assertEqual(clicked, ['code_example'])   # programmatic switch: no echo
        p.set_answer('An index is a sorted lookup.\nIt makes reads fast. More.')                        # main answer keeps streaming
        self.assertIn('print(1)', p.answer.toPlainText())
        p.tabs.setCurrentIndex(0); self.assertEqual(back, [1]); self.assertIn('More.', p.answer.toPlainText())
        p.tabs.setCurrentIndex(1); self.assertEqual(clicked, ['code_example', 'code_example'])
        p.set_tab({'question_id': 'old', 'id': 'detail', 'label': 'More detail', 'text': 'x', 'done': True, 'active': True})
        self.assertEqual(p.tabs.count(), 2)                                                              # stale question ignored
        p.clear_question({'question_id': 'q2', 'text': 'Next question'})
        self.assertEqual(p.tabs.count(), 1); self.assertFalse(p.tabs.isVisible())
        self.assertIn('<pre', action_html('Line one\n```\nx = 1\n```'))
        # a new question switches back to the Answer tab by itself (no click)
        p.set_actions({'question_id': 'q2', 'buttons': [{'id': 'simple', 'label': 'Explain simply'}]})
        p.set_tab({'question_id': 'q2', 'id': 'simple', 'label': 'Explain simply', 'text': 'Simple.', 'done': True, 'active': True})
        self.assertEqual(p._active_tab, 'simple')
        p.clear_question({'question_id': 'q3', 'text': 'Third question'}); p.set_answer('Third answer.')
        self.assertEqual(p._active_tab, 'answer'); self.assertEqual(p.tabs.count(), 1); self.assertIn('Third answer.', p.answer.toPlainText())
        p.close()


class RenderThrottleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        PanelTests.setUpClass(); cls.app = PanelTests.app

    def test_first_word_now_then_one_redraw_per_frame(self):
        from panel.window import PracticePanel, RENDER_MS
        p = PracticePanel('T'); p.show(); self.app.processEvents()
        calls = []; original = p._render_answer
        p._render_answer = lambda: (calls.append(1), original())
        p.set_answer('First')
        self.assertEqual(len(calls), 1)                                   # first word immediately
        for i in range(30): p.set_answer('First ' + 'word ' * i)
        self.assertEqual(len(calls), 1)                                   # burst coalesced
        time.sleep(RENDER_MS / 1000 + 0.02); self.app.processEvents()
        self.assertEqual(len(calls), 2); self.assertIn('word word', p.answer.toPlainText())
        p.close()


class ExportTests(unittest.TestCase):
    def test_opened_buttons_are_in_the_export_but_unopened_preloads_are_not(self):
        from listener_server import practice_extras as px
        events = [{'type': 'listener_event', 'event': 'question_committed', 'text': 'What is an index?', 't': 1000,
                   'classification': {'speech_type': 'new_question'}},
                  {'type': 'answer_completed', 'answer': 'An index is a sorted lookup.', 't': 2000},
                  {'type': 'answer_action_completed', 'action': 'compare', 'label': 'Compare', 'answer': 'Index vs full scan.', 'preload': True, 't': 2500},
                  {'type': 'answer_action_completed', 'action': 'technical', 'label': 'Technical details', 'answer': 'B-tree pages.', 'preload': True, 't': 2600},
                  {'type': 'answer_action', 'action': 'compare', 'label': 'Compare', 't': 3000}]
        tl = px.timeline(events)
        self.assertEqual(tl['items'][0]['help'], [{'kind': 'button', 'text': 'Compare', 'answer': 'Index vs full scan.'}])
        st = px.storage
        with patch.object(st, 'get_session', lambda c: {'code': c, 'candidate_name': 'S', 'role': 'Analyst', 'created_at': ''}), \
             patch.object(st, 'read_log_events', lambda c: events), patch.object(st, 'load_notes', lambda c: ''):
            md = px.export_markdown('X')
        self.assertIn('**Quick button:** Compare', md); self.assertIn('> Index vs full scan.', md); self.assertNotIn('B-tree pages', md)


if __name__ == '__main__':
    unittest.main()


class ScreenImageTests(unittest.TestCase):
    def test_image_only_when_the_text_is_not_enough(self):
        from answer.client import needs_screen_image as need
        self.assertFalse(need({'round_type': 'technical', 'screen_context': 'VS Code open'}, {}))       # text is enough
        self.assertFalse(need({'round_type': 'practical'}, {'saved_problem': 'Reverse a linked list'}))
        self.assertTrue(need({'round_type': 'practical'}, {}))                                           # problem not read yet
        self.assertTrue(need({'round_type': 'technical'}, {}, 'strong'))                                 # stronger retry
