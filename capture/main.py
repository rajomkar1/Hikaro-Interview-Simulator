"""Practice capture runner. Each part is an opt-in flag; run.bat / the .exe enable them together.

Without --code the start window asks for the trainer's session code. As a packaged .exe
(PyInstaller), .env, practice_context.json and sessions/ live next to the executable.
"""
import argparse, os, signal, threading, sys, json, time
FROZEN=getattr(sys,'frozen',False)
PROJECT_ROOT=os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Installed app: Program Files is read-only for students, so per-user data (sessions, an optional
# personal .env / practice_context.json) lives in %LOCALAPPDATA%\HikaroInterviewSimulator.
DATA_DIR=os.path.join(os.getenv('LOCALAPPDATA') or PROJECT_ROOT,'HikaroInterviewSimulator') if FROZEN else PROJECT_ROOT
if PROJECT_ROOT not in sys.path:sys.path.insert(0,PROJECT_ROOT)
try:
    from dotenv import load_dotenv
    # Explicit paths work for the .exe too; earlier files win and real env vars are never overridden.
    load_dotenv(os.path.join(DATA_DIR,'.env')); load_dotenv(os.path.join(PROJECT_ROOT,'.env'))
except ImportError:
    pass
from session_log import SessionLog

ALL_FEATURES=('--stt','--listener','--answer','--coach')


def _fail(message):
    """Show start-up errors; a windowed .exe has no console, so use a dialog as well."""
    print(message)
    if FROZEN or os.getenv('PRACTICE_GUI_ERRORS')=='1':
        try:
            from panel.start_dialog import show_error
            show_error(message)
        except Exception:
            pass
    return 2

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--code',help='Existing session code (normally omitted: one button starts a new session)')
    ap.add_argument('--auto',action='store_true',help='Start a new practice session immediately, without the start window')
    ap.add_argument('--out',default=os.path.join(DATA_DIR,'sessions'))
    ap.add_argument('--stt',action='store_true',help='Enable live transcription')
    ap.add_argument('--listener',action='store_true',help='Enable the AI Listener')
    ap.add_argument('--answer',action='store_true',help='Enable the Answer Agent and visible panel')
    ap.add_argument('--coach',action='store_true',help='Enable the Coach, hotkeys and background checks')
    argv=sys.argv[1:]
    if FROZEN and not any(flag in argv for flag in ALL_FEATURES):argv=argv+list(ALL_FEATURES)  # .exe = full assistant
    args=ap.parse_args(argv)
    if not args.code:
        # One button: the student presses Start (or START_HERE starts it with --auto); the server creates the
        # session, attaches the prepared profile, and the code stays internal (it still names the trainer log).
        from trainer.client import TrainerClient
        starter=TrainerClient()
        if not args.auto:
            try:
                from panel.start_dialog import ask_start
                if not ask_start(starter):return 0
            except ImportError:
                input('Press Enter to start the practice session...')
        try:args.code=starter.start_session()['code']
        except Exception as exc:return _fail(f'Could not start a practice session: {exc}. Is the AI server running (START_HERE.bat)?')
    if (args.listener or args.answer or args.coach) and not args.stt:ap.error('Listener/Answer/Coach requires --stt')
    if (args.answer or args.coach) and not args.listener:ap.error('Answer/Coach requires --listener')

    from screen import ScreenCapture,set_dpi_aware,active_window
    from input_events import InputCapture
    from audio import start_audio
    set_dpi_aware()
    # Validate the trainer-issued code and fetch its prepared profile/question bank.
    remote_prep={};trainer_client=None
    try:
        from trainer.client import TrainerClient,flatten_prepared
        trainer_client=TrainerClient()
        if trainer_client.enabled:
            remote=trainer_client.fetch_session(args.code)
            remote_prep=flatten_prepared(remote)
            print(f"Trainer session verified: {args.code} | prepared={remote.get('prepared',False)}")
    except Exception as exc:
        return _fail(f'Trainer session validation failed: {exc}')
    stt_config=None
    if args.stt:
        from stt.config import STTConfig
        stt_config=STTConfig.from_env()
        if remote_prep.get('custom_vocab'):
            stt_config.vocabulary=list(dict.fromkeys(stt_config.vocabulary+remote_prep['custom_vocab']))
        try:stt_config.validate()
        except ValueError as exc:return _fail(f'Speech-to-text is not configured: {exc}')
    log=SessionLog(args.out,args.code)
    screen=ScreenCapture(log,os.path.join(log.dir,'screen'));screen.start()
    print(f'PRACTICE SESSION {args.code} recording -> {log.dir} (close the panel or Ctrl+C to stop)')
    print('Recorded locally: interviewer + candidate audio, screen images, transcripts, keys/mouse, AI answers.')
    print('Uploaded to the trainer after the session: the text event log (transcripts, AI answers/hints,')
    print('editor text, key presses except in password/login/payment windows). Audio and screen images stay on this PC.')
    pa,streams=start_audio(log,os.path.join(log.dir,'audio'))
    stt=None;listener=None;answer_agent=None;coach_agent=None;panel=None;hotkeys=None;app=None;code_reader=None;typing_watcher=None;screen_understanding=None
    done=threading.Event()
    if args.answer or args.coach:
        try:
            from PyQt6.QtWidgets import QApplication
            from PyQt6.QtCore import QTimer
            from panel.window import PracticePanel
            app=QApplication.instance() or QApplication(sys.argv[:1]);panel=PracticePanel(args.code);panel.closed.connect(done.set);panel.show()
            timer=QTimer();timer.timeout.connect(lambda: app.quit() if done.is_set() else None);timer.start(200)

        except Exception as exc:
            print('Practice panel unavailable:',exc);panel=None;app=None
    from coach.lifecycle import TemporaryCardTracker
    # Temporary Coach cards collapse automatically once the interview moves on.
    card_tracker=TemporaryCardTracker(collapse=lambda:panel_emit('collapse',None))
    def panel_emit(kind,value):
        if not panel:return
        sig=panel.signals
        if kind=='answer':sig.answer.emit(str(value))
        elif kind=='status':sig.status.emit(str(value))
        elif kind=='clear':sig.clear.emit(value if isinstance(value,dict) else {})
        elif kind in ('error','coach_error'):sig.error.emit(str(value))
        elif kind=='coach':
            data=value if isinstance(value,dict) else {}
            card_tracker.on_coach_shown(data);sig.coach.emit(data)
        elif kind=='code':sig.code.emit(str(value))
        elif kind=='live_code':sig.live_code.emit(value if isinstance(value,dict) else {})
        elif kind=='candidate':sig.candidate.emit(str(value))
        elif kind=='collapse':sig.collapse.emit()
        elif kind=='question':sig.question.emit(str(value))
        elif kind=='toggle':sig.toggle.emit()
        elif kind=='capture_mode':sig.capture_mode.emit(bool(value))
        elif kind=='actions':sig.actions.emit(value if isinstance(value,dict) else {})
        elif kind=='tab':sig.tab.emit(value if isinstance(value,dict) else {})
    context_file=os.path.join(DATA_DIR,'practice_context.json')
    try:
        prep_context=json.load(open(context_file,encoding='utf8')) if os.path.exists(context_file) else {}
        prep_context.update(remote_prep)
    except Exception as e:
        prep_context=dict(remote_prep);log.log('practice_context_error',error=str(e))
    listener_ref={}
    def context_provider():
        state=listener_ref['listener'].snapshot() if 'listener' in listener_ref else {}
        snap=screen.latest_snapshot()
        described=screen_understanding.latest() if screen_understanding else {}
        problem=screen_understanding.coding_problem() if screen_understanding else {}
        if problem:
            # Sticky coding problem from the screen: statement, visible test cases, starter code.
            state.update({'problem_test_cases':problem.get('test_cases') or [],'starter_code':problem.get('starter_code',''),
                          'problem_language':problem.get('language','unknown')})
        # Text description from background screen understanding; the raw file is attached only when needed.
        state.update({'screen_context':described.get('screen_context') or snap.get('window'),'screen_file':snap.get('path')})
        if code_reader:state['code_context']=code_reader.latest()
        # Recent turns in order (older turns are folded into conversation_summary by the Listener).
        state['conversation_history']=state.get('recent_turns') or (state.get('recent_interviewer',[])+state.get('candidate_history',[]))[-30:]
        history=state.get('candidate_history',[])
        if len(history)>=2:
            span=max(1,(history[-1].get('timestamp_ms',0)-history[0].get('timestamp_ms',0))/60000)
            words=sum(len((h.get('text') or '').split()) for h in history)
            state['candidate_speed_wpm']=round(words/span)
        else:state['candidate_speed_wpm']=0
        state.update(prep_context)
        return state
    if args.listener:
        from listener.agent import ListenerAgent
        def on_listener_event(ev):
            kind=ev.get('event')
            if panel:
                if kind in ('question_partial','question_committed','question_ready'):
                    panel_emit('question',ev.get('text',''))
                if kind=='question_ready':panel_emit('status','Answering…')
                elif kind=='listener_reconnecting':panel_emit('status','Connection problem – reconnecting…')
                elif kind=='listener_final_dropped':panel_emit('status','Connection lost – press F8 when back online')
                elif kind in ('listener_ai_error','listener_classification_unavailable'):panel_emit('status','Listener unavailable')
            card_tracker.on_listener_event(ev)
            if answer_agent:answer_agent.on_listener_event(ev)
            if coach_agent:coach_agent.on_listener_event(ev)
            if coach_agent and kind=='question_ready':
                cl=ev.get('classification') or (listener.snapshot() if listener else {})
                round_type=cl.get('round_type')
                if round_type=='group_discussion':coach_agent.request('group_discussion',ev.get('text',''),ev)
                elif round_type=='system_design':coach_agent.request('system_design',ev.get('text',''),ev)
                elif round_type=='practical':coach_agent.request('coding',ev.get('text',''),ev)
            if coach_agent and kind=='interviewer_statement' and listener and listener.snapshot().get('round_type')=='group_discussion':
                # Group discussion: other participants make points (not questions); suggest entry/counter-point.
                coach_agent.request('group_discussion',ev.get('text',''),ev)
            if kind in ('question_partial','question_committed','question_ready','question_cancelled','candidate_stuck','candidate_not_started','interviewer_interruption'):
                print(f"\n[LISTENER {kind}] {ev.get('text',ev.get('replacement_text',''))}",flush=True)
        env_int=lambda name,default:int(os.getenv(name,str(default)) or default)
        from screen_context.understanding import ScreenUnderstanding
        def on_new_problem(problem):
            # A coding problem appeared on screen: start coding help right away (with its test cases),
            # without waiting for the interviewer to say "solve this".
            panel_emit('status','Coding problem detected – preparing solution…')
            if coach_agent:
                coach_agent.request('coding',problem.get('problem_statement',''),{'source':'screen_problem','test_cases':problem.get('test_cases') or [],
                                    'starter_code':problem.get('starter_code',''),'language':problem.get('language','unknown')})
        screen_understanding=ScreenUnderstanding(screen.latest_snapshot,log=log,on_new_problem=on_new_problem)
        def listener_screen():
            # Text only (window + description + problem statement): the Listener never uploads images.
            info=screen_understanding.latest()
            return {'window':screen.latest_snapshot().get('window'),'screen_context':info.get('screen_context',''),
                    'problem_statement':info.get('problem_statement','')}
        listener=ListenerAgent(log,callback=on_listener_event,screen_provider=listener_screen,
                               endpointing_ms=int(getattr(stt_config,'endpointing_ms',300) or 300),
                               silence_ms=env_int('LISTENER_SILENCE_MS',700),no_start_ms=env_int('LISTENER_NO_START_MS',5000),
                               stuck_pause_ms=env_int('LISTENER_STUCK_PAUSE_MS',2700),
                               min_partial_words=env_int('LISTENER_MIN_PARTIAL_WORDS',3));listener_ref['listener']=listener
        # Give the Listener the compact candidate facts it needs (not the full prepared Q&A bank).
        listener.set_context(**{k:prep_context.get(k) for k in ('project_names','job_domain_terms','resume_facts','job_description') if prep_context.get(k)})
        if prep_context.get('project_notes'):
            listener.set_context(project_notes=[(n.get('project') if isinstance(n,dict) else str(n)[:80]) for n in prep_context['project_notes']][:20])
        if args.answer:
            from answer.client import AnswerAgent
            answer_agent=AnswerAgent(callback=panel_emit,context_provider=context_provider,log=log)
            answer_agent.set_prepared_bank(prep_context.get('prepared_questions'))
            # Close prepared/predicted questions go to the Listener so its AI call can pick a ready answer.
            listener.candidate_provider=answer_agent.match_candidates
        if args.coach:
            from coach.agent import CoachAgent
            from code_testing.runner import BackgroundCodeRunner
            coach_agent=CoachAgent(callback=panel_emit,context_provider=context_provider,log=log,runner=BackgroundCodeRunner())
            from screen_context.code_reader import CodeContextReader
            code_error_seen={'hash':None}
            from coach.typing import TypingStallWatcher
            def coding_active():
                return (listener.snapshot().get('round_type')=='practical') or coach_agent.coding_active()
            typing_watcher=TypingStallWatcher(
                on_stall=lambda data:coach_agent.request('typing_hint','',{'source':'typing_stall','code_context':{k:v for k,v in (data or {}).items() if k!='all_lines'}}),
                is_coding_active=coding_active)
            def on_code_context(data):
                # The full file stays in memory for line jumps; only the visible window is logged.
                log.log('active_editor_context',context={k:v for k,v in data.items() if k!='all_lines'});panel_emit('live_code',data)
                typing_watcher.on_editor_context(data)
                text=(data.get('text') or '')
                if any(marker in text.lower() for marker in ('traceback','exception','syntaxerror','runtimeerror','error:')):
                    import hashlib
                    digest=hashlib.sha1(text.encode('utf8',errors='ignore')).hexdigest()
                    if digest!=code_error_seen['hash']:
                        code_error_seen['hash']=digest
                        coach_agent.request('error',text[-2500:],{'source':'active_editor_error','code_context':data})
            code_reader=CodeContextReader(callback=on_code_context,window_provider=active_window)
            code_reader.start();typing_watcher.start()
        # Attach after objects are initialized, so early events do not reference missing agents.
        listener.callback=on_listener_event
        listener.start();screen_understanding.start()
        if answer_agent:answer_agent.warmup()   # pre-write the answer prompt cache before the first question
        answer_now=lambda:answer_agent.hotkey('normal') if answer_agent else coach_agent.request('stuck',force=True)
        def solve_screen():
            # Ctrl+Shift+S: panel see-through for a split second, fresh capture, then the coding flow
            # (approach first, full code, test cases run in the background).
            def run():
                panel_emit('capture_mode',True);time.sleep(0.25)
                try:path=screen.capture_now()
                finally:panel_emit('capture_mode',False)
                log.log('screenshot_solve',file=os.path.basename(path))
                panel_emit('status','Solving what is on screen…')
                if coach_agent:coach_agent.request('coding','Solve the coding or technical problem shown on the screen.',
                                                   {'source':'screenshot_hotkey','screen_file':path},force=True)
            threading.Thread(target=run,daemon=True,name='SolveScreen').start()
        def toggle_panel():
            if panel:panel_emit('toggle',None)
        if panel:
            panel.btn_stuck.clicked.connect(answer_now)
            panel.btn_retry.clicked.connect(lambda:answer_agent.hotkey('strong') if answer_agent else coach_agent.request('stuck',force=True,strong=True))
            panel.btn_short.clicked.connect(lambda:answer_agent.hotkey('short') if answer_agent else coach_agent.request('stuck',short=True))
            panel.answer_now_requested.connect(answer_now)
            if answer_agent:
                panel.chat_submitted.connect(answer_agent.chat)
                panel.action_requested.connect(answer_agent.run_action)      # quick buttons / result tabs
                panel.answer_tab_selected.connect(answer_agent.show_answer_tab)
            panel.on_visibility=lambda visible:log.log('panel_visibility',visible=visible)   # recorded for the trainer
        if args.coach:
            from coach.hotkeys import PracticeHotkeys
            hotkeys=PracticeHotkeys(
                on_f8=answer_now,
                on_f9=lambda:answer_agent.hotkey('strong') if answer_agent else coach_agent.request('stuck',strong=True),
                on_f10=lambda:answer_agent.hotkey('short') if answer_agent else coach_agent.request('stuck',short=True),
                on_answer=answer_now,on_solve=solve_screen,on_toggle=toggle_panel,
                on_action=answer_agent.run_action_index if answer_agent else None)   # Ctrl+Shift+1..5
            hotkeys.start()
    if args.stt:
        from stt.stt_manager import STTManager
        def show_transcript(ev):
            if ev.get('marker'):return
            print(f"\n[{ev['speaker']}] {ev['text']}",end=('\n' if ev['is_final'] else ''),flush=True)
        stt=STTManager(streams,log,stt_config,callback=show_transcript if not listener else listener.on_transcript);stt.start()
    inputs=InputCapture(log);inputs.start()
    signal.signal(signal.SIGINT,lambda *_:done.set())
    if app:
        app.exec()
    else:
        while not done.wait(.5):pass
    # Stop producers before agents and log writer.
    if stt:stt.stop();stt.join(timeout=10)
    if listener:listener.stop()
    if hotkeys:hotkeys.stop()
    if typing_watcher:typing_watcher.stop();typing_watcher.join(timeout=2)
    if screen_understanding:screen_understanding.stop();screen_understanding.join(timeout=2)
    if code_reader:code_reader.stop();code_reader.join(timeout=2)
    inputs.stop();screen.stop();inputs.m.join(timeout=2);inputs.k.join(timeout=2)
    for stream in streams:stream.stop()
    for stream in streams:stream.join(timeout=5)
    screen.join(timeout=2);pa.terminate();log.close()
    print('Saved:',log.dir)
    # Upload the completed compressed chronological event log to the trainer portal.
    if trainer_client and trainer_client.enabled:
        try:
            uploaded=trainer_client.upload_log(args.code,log.upload_bytes())
            print(f"Trainer log upload: {uploaded.get('stored_events','?')} events stored")
        except Exception as exc:
            print('Trainer log upload failed; local log is preserved:',exc)
if __name__=='__main__':main()
