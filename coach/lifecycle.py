"""When temporary Coach cards (sub-question, stuck, start-with, error) should collapse.

Rule: after the interruption is handled and the interview moves on, the
temporary card collapses automatically and the code view returns to the student's current context.

"Moves on" means one of:
  * the student answered (a final candidate turn) and the interviewer then speaks again
    (acknowledgement, statement, instruction or a new question), or
  * a new main question / cancelled question arrives (the answer card is reset anyway).
A coding/system-design/group-discussion card is not temporary and stays until the next question.
"""
TEMPORARY_TYPES = {'sub_question', 'stuck', 'not_started', 'error', 'system_error'}
INTERVIEWER_MOVED_ON = {'interviewer_small_talk', 'interviewer_statement', 'interviewer_instruction'}


class TemporaryCardTracker:
    def __init__(self, collapse):
        self.collapse = collapse; self.active = False; self.candidate_answered = False

    def on_coach_shown(self, result):
        kind = (result or {}).get('request_type') or ''
        if kind == 'typing_hint' or not (result or {}).get('show', True): return
        self.active = kind in TEMPORARY_TYPES
        self.candidate_answered = False

    def on_listener_event(self, event):
        if not self.active: return
        kind = event.get('event')
        speech = (event.get('classification') or {}).get('speech_type')
        if kind == 'candidate_turn':
            self.candidate_answered = True
        elif kind in INTERVIEWER_MOVED_ON and self.candidate_answered:
            self._fire()
        elif kind == 'question_committed' and speech not in ('sub_question',):
            if self.candidate_answered or speech == 'new_question': self._fire()
        elif kind == 'question_cancelled':
            self._fire()

    def _fire(self):
        self.active = False; self.candidate_answered = False
        try: self.collapse()
        except Exception: pass
