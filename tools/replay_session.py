r"""Repeatable pipeline replay for latency testing (target: < 2 s to the first word).

Plays a recorded interview through the real Listener -> Answer (and optionally Coach) pipeline and
the configured AI server, headless (no panel, no capture), writes a session log and prints the
latency report. Run the same input before and after a change to compare numbers.

Modes:
  python tools\replay_session.py --script tests\data\replay_example.json
      Timed transcript, no speech-to-text needed. Each item:
      {"speaker": "interviewer"|"candidate", "text": "...", "at_ms": 0, "duration_ms": 2500, "confidence": 0.95}
      Partial transcripts are streamed word by word over duration_ms, then the final one, like Deepgram.
  python tools\replay_session.py --wav interviewer_0000.wav --wav candidate_0000.wav
      Real audio through the configured STT (Deepgram via the server proxy, or local whisper).

Options: --context practice_context.json (prepared profile / question bank), --coach, --tail 8 (seconds
to wait after the last utterance), --out sessions_replay. The server (listener_server) must be running.
"""
import argparse, json, os, sys, threading, time
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, 'capture'))


def script_events(script, interim_ms=250, endpointing_ms=300):
    """[(send_at_ms, event)] for a timed transcript: growing partials, then the final (speech_final)."""
    out = []
    for item in script:
        speaker = item['speaker']; words = item['text'].split(); start = int(item.get('at_ms', 0))
        duration = int(item.get('duration_ms', max(600, 350 * len(words))))
        steps = max(1, duration // interim_ms)
        for i in range(1, steps + 1):
            n = max(1, round(len(words) * i / steps))
            if n >= len(words) and i < steps: continue
            out.append((start + i * interim_ms, {'speaker': speaker, 'text': ' '.join(words[:n]), 'is_final': False,
                                                 'speech_final': False, 'start_offset_ms': start}))
        out.append((start + duration + endpointing_ms, {'speaker': speaker, 'text': item['text'], 'is_final': True, 'speech_final': True,
                                                        'confidence': item.get('confidence', 0.95), 'start_offset_ms': start}))
    return sorted(out, key=lambda x: x[0])


def build_pipeline(log, endpoint, context, coach=False, silence_ms=700):
    from listener.agent import ListenerAgent
    from listener.classifier import ListenerClassifier
    from answer.client import AnswerAgent
    listener_ref = {}

    def context_provider():
        state = listener_ref['listener'].snapshot()
        state['conversation_history'] = state.get('recent_turns') or []
        state.update(context)
        return state

    agents = {}
    def on_event(ev):
        for agent in agents.values():
            try: agent.on_listener_event(ev)
            except Exception as exc: log.log('replay_agent_error', error=str(exc))
    listener = ListenerAgent(log, classifier=ListenerClassifier(endpoint=endpoint), callback=on_event, silence_ms=silence_ms,
                             min_partial_words=int(os.getenv('LISTENER_MIN_PARTIAL_WORDS', '3') or 3))
    listener_ref['listener'] = listener
    answer = AnswerAgent(callback=lambda kind, value: None, endpoint=endpoint, context_provider=context_provider, log=log)
    answer.set_prepared_bank(context.get('prepared_questions'))
    listener.candidate_provider = answer.match_candidates
    listener.set_context(**{k: context.get(k) for k in ('project_names', 'job_domain_terms', 'resume_facts', 'job_description') if context.get(k)})
    agents['answer'] = answer
    if coach:
        from coach.agent import CoachAgent
        from code_testing.runner import BackgroundCodeRunner
        agents['coach'] = CoachAgent(callback=lambda kind, value: None, endpoint=endpoint, context_provider=context_provider, log=log, runner=BackgroundCodeRunner())
    return listener, answer, agents


def replay_script(listener, log, script):
    t0 = log.now_ms(); started = time.monotonic()
    for send_at, event in script_events(script, endpointing_ms=listener.endpointing_ms):
        delay = send_at / 1000.0 - (time.monotonic() - started)
        if delay > 0: time.sleep(delay)
        event = dict(event); event['timestamp_ms'] = t0 + event.pop('start_offset_ms')   # Deepgram stamps the utterance start
        listener.on_transcript(event)


def replay_wav(listener, log, paths):
    import asyncio
    from stt.config import STTConfig
    from stt.audio_input import WAVInput
    from stt.transcript import TranscriptProcessor
    from stt.groq_stt import connection_for
    cfg = STTConfig.from_env(); cfg.validate()
    inputs = [WAVInput(p, realtime=True) for p in paths]
    async def run():
        await asyncio.gather(*(connection_for(cfg, inp, TranscriptProcessor(inp.speaker, log, listener.on_transcript), log).run() for inp in inputs))
    try: asyncio.run(run())
    finally:
        for inp in inputs: inp.close()


def run_replay(script=None, wavs=None, endpoint=None, context=None, out='sessions_replay', coach=False, tail=8.0, warmup=True):
    from session_log import SessionLog
    endpoint = (endpoint or os.getenv('LISTENER_API_URL', 'http://127.0.0.1:8765')).rstrip('/')
    log = SessionLog(out, 'REPLAY')
    listener, answer, agents = build_pipeline(log, endpoint, context or {}, coach=coach)
    if warmup: answer.warmup(); time.sleep(0.5)
    listener.start()
    try:
        if script: replay_script(listener, log, script)
        if wavs: replay_wav(listener, log, wavs)
        time.sleep(tail)   # let the last answers finish streaming
    finally:
        listener.stop(); log.close()
    return log.final_path, out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--script'); ap.add_argument('--wav', action='append'); ap.add_argument('--context')
    ap.add_argument('--endpoint'); ap.add_argument('--out', default='sessions_replay'); ap.add_argument('--coach', action='store_true')
    ap.add_argument('--tail', type=float, default=8.0); ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    if not args.script and not args.wav: ap.error('give --script or --wav')
    try:
        from dotenv import load_dotenv; load_dotenv(os.path.join(ROOT, '.env'))
    except ImportError: pass
    script = json.load(open(args.script, encoding='utf-8')) if args.script else None
    context = json.load(open(args.context, encoding='utf-8')) if args.context else {}
    path, out = run_replay(script, args.wav, args.endpoint, context, args.out, args.coach, args.tail)
    from tools.latency_report import analyse, load_events
    summary, rows = analyse(load_events(path, out))
    print(json.dumps({'log': path, 'summary': summary, 'questions': rows}, indent=2, ensure_ascii=False) if args.json else
          '\n'.join([f'Replay log: {path}'] + [f'{k:34s} {v}' for k, v in summary.items()]))


if __name__ == '__main__':
    main()
