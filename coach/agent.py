"""Coach Agent: sub-question, stuck, coding, errors and hotkey actions."""
import json, os, threading, time, urllib.request, urllib.error
from answer.payload import compact_context, screen_attachment
from answer.net import urlopen_retry, describe_error
SCREEN_TYPES={'coding','error','system_design','group_discussion','code_repair','quick_approach'}
LAYERED_TYPES={'coding','system_design'}
CODING_DEDUP_SECONDS=20
try:GD_COOLDOWN_SECONDS=float(os.getenv('COACH_GD_COOLDOWN_SECONDS','12'))
except ValueError:GD_COOLDOWN_SECONDS=12.0
from dotenv import load_dotenv
load_dotenv()

class CoachAgent:
    def __init__(self,callback=None,endpoint=None,context_provider=None,log=None,runner=None):
        self.endpoint=(endpoint or os.getenv('LISTENER_API_URL','http://127.0.0.1:8765')).rstrip('/')
        self.callback=callback; self.context_provider=context_provider; self.log=log; self.runner=runner
        self._lock=threading.RLock(); self._qid=None; self._main_question=''; self._answer_active=False; self._last_candidate=''; self._last_code=''; self._last_language='python'; self._last_speech_type=''; self._handled_subquestions=set()
        self._jobs=set(); self._last_coding_time=None; self._last_gd_time=None; self._last_coding_request=None
    def on_listener_event(self,event):
        kind=event.get('event')
        if kind in ('question_partial','question_committed','question_ready'):
            classification=event.get('classification') or {}
            speech=classification.get('speech_type','')
            with self._lock:
                self._qid=event.get('question_id')
                self._last_speech_type=speech or self._last_speech_type
                if speech!='sub_question' and event.get('text'):self._main_question=event.get('text')
            if kind=='question_ready': self._answer_active=True
            if kind=='question_committed' and speech=='sub_question':
                key=(event.get('question_id'),event.get('text',''))
                if key not in self._handled_subquestions:
                    self._handled_subquestions.add(key);self.request('sub_question',event.get('text',''),event)
        elif kind=='question_cancelled':
            with self._lock: self._answer_active=False
        elif kind in ('candidate_partial','candidate_turn'):
            with self._lock: self._last_candidate=event.get('text','')
        elif kind=='interviewer_interruption':
            with self._lock:
                speech=self._last_speech_type;key=(event.get('question_id'),event.get('text',''))
            if speech=='sub_question' and key not in self._handled_subquestions:
                self._handled_subquestions.add(key);self.request('sub_question',event.get('text',''),event)
        elif kind=='candidate_stuck':
            self.request('stuck',event.get('text',''),event)
        elif kind=='candidate_not_started':
            self.request('not_started',event.get('text',''),event)
        elif kind in ('interviewer_instruction','interviewer_small_talk'):
            pass
    def coding_active(self,window_seconds=900):
        """True while a coding/practical task is in progress (recent coding or error help)."""
        with self._lock:last=self._last_coding_time
        return last is not None and time.monotonic()-last<window_seconds
    def request(self,kind,text='',event=None,force=False,strong=False,short=False):
        now=time.monotonic()
        with self._lock:
            if kind=='coding' and not force and self._last_coding_request is not None and now-self._last_coding_request<CODING_DEDUP_SECONDS:
                # The screen and the interviewer often trigger the same coding problem within seconds.
                if self.log:self.log.log('coach_coding_duplicate_skipped',text=text[:200])
                return None
            if kind=='coding':self._last_coding_request=now
            if kind in ('coding','error','code_repair'):self._last_coding_time=now
            if kind=='group_discussion' and not force:
                # Group discussions produce many statements; suggest a new point at most every GD_COOLDOWN s.
                if self._last_gd_time is not None and now-self._last_gd_time<GD_COOLDOWN_SECONDS:return None
                self._last_gd_time=now
        context=self.context_provider() if self.context_provider else {}
        with self._lock:
            qid=self._qid; main=self._main_question; candidate=self._last_candidate; code=self._last_code; language=self._last_language
        code_context=context.get('code_context') or {}
        ext=(code_context.get('file_name') or '').lower().rsplit('.',1)[-1]
        inferred={'py':'python','sql':'sql','js':'javascript','jsx':'javascript','ts':'javascript','tsx':'javascript','xlsx':'excel','xls':'excel'}.get(ext,language)
        screen_language=((event or {}).get('language') or context.get('problem_language') or '').lower()
        if not ext and screen_language in ('python','sql','javascript'):inferred=screen_language
        payload={'type':kind,'text':text,'main_question':main,'candidate_text':candidate,'question_id':qid,'listener_event':event or {},'context':compact_context(context),'force':force,'strong':strong,'short':short,'code':code_context.get('text') or code,'language':inferred}
        # Screenshots only where the screen matters (coding, errors, whiteboard); downscaled JPEG.
        if kind in SCREEN_TYPES or force or strong:
            attachment=screen_attachment((event or {}).get('screen_file') or context.get('screen_file'))
            if attachment:payload['screen']=attachment
        progress={'full_done':False}
        if kind in LAYERED_TYPES and not (force or strong or short):
            # Layer 1 within ~1 s: a one-line approach from the fast model while the full answer is prepared.
            quick={**payload,'type':'quick_approach','screen':payload.get('screen')}
            threading.Thread(target=self._quick,args=(quick,kind,progress),daemon=True,name='CoachQuick').start()
        payload['_progress']=progress
        th=threading.Thread(target=self._call,args=(payload,),daemon=True,name='CoachAgent')
        with self._lock:
            self._jobs={j for j in self._jobs if j.is_alive()};self._jobs.add(th)
        th.start();return th
    def set_code_context(self,code,language='python'):
        with self._lock:self._last_code=code or '';self._last_language=language or 'python'
    def _is_stale(self,payload):
        # Sub-question/stuck hints belong to one question; drop them if the interviewer moved on.
        if payload.get('type') not in ('sub_question','stuck','not_started','typing_hint'):return False
        with self._lock:return bool(payload.get('question_id') and self._qid and payload.get('question_id')!=self._qid)
    def _quick(self,payload,kind,progress):
        try:
            result=self._call_sync(payload)
            if progress.get('full_done') or not result.get('show',True):return
            line=result.get('approach') or result.get('text') or ''
            if not line:return
            self._notify('coach',{'show':True,'request_type':kind,'text':line,'approach':'','preview':True})
            if self.log:self.log.log('coach_quick_approach',question_id=payload.get('question_id'),text=line)
        except Exception as exc:
            if self.log:self.log.log('coach_quick_error',error=str(exc))
    def _call(self,payload):
        progress=payload.pop('_progress',None) or {}
        try:
            result=self._call_sync(payload)
            progress['full_done']=True
            result['request_type']=payload.get('type')
            if payload.get('type')=='typing_hint' and not (result.get('show',True) and (result.get('typing_hint') or result.get('text'))):
                if self.log:self.log.log('coach_typing_hint_skipped',question_id=payload.get('question_id'))
                return
            if self._is_stale(payload):
                if self.log:self.log.log('coach_result_stale',question_id=payload.get('question_id'),coach_type=payload.get('type'))
                return
            code=result.get('code') or ''
            # Display the answer/approach immediately; code checks run in the background.
            self._notify('coach',result)
            test=None
            if code and self.runner and result.get('language') in ('python','sql'):
                self._notify('status','Checking code…')
                test=self.runner.run(code,result.get('language'),result.get('tests') or [])
                result['test_result']=test
                if not test.get('ok'):
                    repair_payload={**payload,'type':'code_repair','code':code,'language':result.get('language'),'test_result':test,'screen':None}
                    try:result2=self._call_sync(repair_payload)
                    except Exception as exc:
                        result2=None
                        if self.log:self.log.log('coach_repair_error',error=str(exc))
                    if result2:result2['request_type']=payload.get('type')
                    if result2 and result2.get('code'):
                        test2=self.runner.run(result2['code'],result2.get('language') or result.get('language'),result2.get('tests') or [])
                        result2['test_result']=test2;result2['updated_after_test']=True
                        if test2.get('ok'):result=result2
            if test:
                self._notify('coach',result)
                self._notify('status','Code check passed' if (result.get('test_result') or {}).get('ok') else 'Code check failed')
            if self.log:self.log.log('coach_result',question_id=payload.get('question_id'),coach_type=payload.get('type'),result=result)
        except Exception as exc:
            self._notify('coach_error','Coach unavailable: '+str(exc))
            if self.log:self.log.log('coach_error',error=str(exc),coach_type=payload.get('type'))
    def _call_sync(self,payload):
        headers={'Content-Type':'application/json'};token=os.getenv('LISTENER_SERVER_TOKEN','')
        if token:headers['Authorization']='Bearer '+token
        body=json.dumps(payload,ensure_ascii=False).encode()
        make=lambda:urllib.request.Request(self.endpoint+'/coach',data=body,headers=headers,method='POST')
        on_retry=lambda attempt,exc:self._notify('status','Connection problem – retrying…')
        try:
            with urlopen_retry(make,timeout=75,attempts=3,on_retry=on_retry) as r:result=json.loads(r.read().decode())
            if self.log and isinstance(result,dict) and result.get('metrics'):self.log.log('ai_call',question_id=payload.get('question_id'),**result['metrics'])
            return result
        except urllib.error.HTTPError as e:
            raise RuntimeError(describe_error(e,'Coach server')) from e
    def _notify(self,kind,value):
        if self.callback:
            try:self.callback(kind,value)
            except Exception:pass
