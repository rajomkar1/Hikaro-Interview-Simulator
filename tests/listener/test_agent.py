import unittest
from listener.agent import ListenerAgent

class FakeLog:
    def __init__(self): self.t=0; self.events=[]
    def now_ms(self): return self.t
    def log(self, kind, **data): self.events.append({'type':kind, **data})

class MockLLM:
    def __init__(self, classifications): self.items=list(classifications); self.calls=[]
    def classify(self, text, context=None, screen=None):
        self.calls.append((text, context, screen))
        if self.items: return self.items.pop(0)
        return {"speech_type":"statement","round_type":"technical","difficulty":"medium","topic_source":"general_concept","language":"english","confidence":"high"}

def classification(speech, round="technical", diff="medium", language="english"):
    return {"speech_type":speech,"round_type":round,"difficulty":diff,"topic_source":"general_concept","language":language,"confidence":"high","reason":"contextual model result"}

class AgentTests(unittest.TestCase):
    def setUp(self):
        self.log=FakeLog(); self.events=[]
        self.mock=MockLLM([classification("new_question"),classification("new_question"),classification("follow_up"),classification("small_talk", "HR", "easy"),classification("instruction")])
        self.agent=ListenerAgent(self.log, classifier=self.mock, callback=self.events.append, silence_ms=850)
    def event(self,speaker,text,final,t):
        self.log.t=t
        return self.agent.process_now({"speaker":speaker,"text":text,"is_final":final,"timestamp_ms":t})
    def test_partial_and_final_same_question_id(self):
        self.event("interviewer","What is Python",False,100)
        qid=self.agent.snapshot()["current_question_id"]
        self.event("interviewer","What is Python?",True,200)
        self.assertEqual(self.agent.snapshot()["current_question_id"],qid)
        self.assertFalse(any(e["event"]=="question_cancelled" for e in self.events))
    def test_new_question_replaces_previous(self):
        self.event("interviewer","What is Python?",True,100)
        first=self.agent.snapshot()["current_question_id"]
        self.event("interviewer","How does a decorator work?",True,300)
        self.assertTrue(any(e["event"]=="question_cancelled" and e.get("question_id")==first for e in self.events))
    def test_candidate_turn_logged(self):
        self.event("candidate","I used pandas for cleaning.",True,400)
        self.assertEqual(self.agent.snapshot()["candidate_last_said"],"I used pandas for cleaning.")
        self.assertTrue(any(e["event"]=="candidate_turn" for e in self.events))
    def test_ai_classifies_smalltalk_and_instruction_not_answer_requests(self):
        self.mock.items=[classification("instruction")]
        self.mock.calls.clear()
        self.event("interviewer","Okay, nice.",True,50)          # recorded, AI processing skipped (user decision)
        self.event("interviewer","Please share your screen.",True,80)
        self.assertEqual([c[0] for c in self.mock.calls],["Please share your screen."])
        self.assertTrue(any(e["event"]=="acknowledgement_skipped" for e in self.events))
        self.assertTrue(any(e["event"]=="interviewer_small_talk" for e in self.events))
        self.assertIn("Okay, nice.",[t["text"] for t in self.agent.snapshot()["recent_turns"]])
        self.assertTrue(any(e["event"]=="interviewer_instruction" for e in self.events))
        self.assertFalse(any(e["event"]=="question_committed" for e in self.events))
    def test_mark_done(self):
        self.event("interviewer","What is SQL?",True,100)
        qid=self.agent.snapshot()["current_question_id"]
        self.assertTrue(self.agent.mark_question_done(qid))
        self.assertEqual(self.agent.snapshot()["question_state"],"completed")
        self.assertFalse(self.agent.mark_question_done("wrong"))
    def test_context_passed_to_ai(self):
        self.agent.set_context(project_names=["Hikaro"], job_domain_terms=["Data Science"])
        self.event("interviewer","Explain your Hikaro project.",True,100)
        self.assertEqual(self.mock.calls[-1][1]["project_names"],["Hikaro"])
    def test_ai_unavailable_does_not_fallback_to_rules(self):
        class Broken:
            def classify(self,*args): raise RuntimeError("offline")
        a=ListenerAgent(self.log,classifier=Broken(),callback=self.events.append)
        a.process_now({"speaker":"interviewer","text":"What is Python?","is_final":True,"timestamp_ms":1})
        self.assertFalse(any(e["event"]=="question_committed" for e in self.events))
        self.assertTrue(any(e["event"]=="listener_ai_error" for e in self.events))
    def test_partial_queue_coalesces_and_final_is_preserved(self):
        self.agent.on_transcript({"speaker":"interviewer","text":"What is","is_final":False,"timestamp_ms":1})
        self.agent.on_transcript({"speaker":"interviewer","text":"What is Python","is_final":False,"timestamp_ms":2})
        self.assertEqual(self.agent._q.qsize(),1)
        self.agent.on_transcript({"speaker":"interviewer","text":"What is Python?","is_final":True,"timestamp_ms":3})
        queued=self.agent._q.get_nowait()
        self.assertTrue(queued["is_final"])
    def test_silence_emits_question_ready(self):
        self.event("interviewer","What is SQL?",True,100)
        self.log.t=1000
        self.agent._heartbeat()
        self.assertTrue(any(e["event"]=="question_ready" for e in self.events))
    def test_candidate_partial_event_emitted(self):
        self.event("candidate","I think the main reason is",False,500)
        self.assertTrue(any(e["event"]=="candidate_partial" for e in self.events))
    def test_candidate_stuck_event_after_pause(self):
        self.event("interviewer","Explain SQL joins.",True,100)
        self.log.t=1000;self.agent._heartbeat()
        self.event("candidate","A join combines rows from tables.",True,1200)
        self.agent._candidate_last_activity_wall=__import__('time').monotonic()-3
        self.agent._heartbeat()
        self.assertTrue(any(e["event"]=="candidate_stuck" for e in self.events))
    def test_question_partial_continuity(self):
        self.event("interviewer","Explain decorators in",False,100)   # partials of 3+ words are classified
        qid=self.agent.snapshot()["current_question_id"]
        self.assertIsNotNone(qid)
        self.event("interviewer","Explain decorators in Python?",True,200)
        self.assertEqual(qid,self.agent.snapshot()["current_question_id"])

if __name__=='__main__': unittest.main()
