r"""Standalone test: transcribe recorded WAV segments.
Usage: python -m stt.main --wav path\interviewer_0000.wav [--wav path\candidate_0000.wav]
"""
import argparse, os, threading
from capture.session_log import SessionLog
from .config import STTConfig
from .audio_input import WAVInput
from .transcript import TranscriptProcessor
from .deepgram_client import DeepgramConnection

class ConsoleLog:
    def __init__(self): self._t0=__import__('time').monotonic()
    def now_ms(self): return int((__import__('time').monotonic()-self._t0)*1000)
    def log(self, kind, **data): print(f"[LOG {kind}] {data}")

def main():
    ap=argparse.ArgumentParser(description="STT WAV replay test")
    ap.add_argument("--wav", action="append", required=True, help="Recorded WAV file (repeat for both speakers)")
    ap.add_argument("--out", default="sessions_stt_test")
    ap.add_argument("--code", default="STT-TEST")
    ap.add_argument("--fast", action="store_true", help="Replay WAV faster than real time")
    args=ap.parse_args()
    cfg=STTConfig.from_env(); cfg.validate()
    log=SessionLog(args.out,args.code)
    inputs=[WAVInput(path, realtime=not args.fast) for path in args.wav]
    for inp in inputs:
        print(f"\n[{inp.speaker}] {inp.path} | {inp.rate} Hz | {inp.channels} channel(s)")
    async def run_connections():
        import asyncio
        from .groq_stt import connection_for
        conns=[connection_for(cfg,inp,TranscriptProcessor(inp.speaker,log,lambda e: None if e.get('marker') else print(f"\r[{e['speaker']}] {e['text']}" + (" [FINAL]" if e['is_final'] else ""))),log) for inp in inputs]
        await asyncio.gather(*(c.run() for c in conns))
    try:
        import asyncio
        asyncio.run(run_connections())
    except KeyboardInterrupt:
        print("Stopping replay...")
    finally:
        for i in inputs: i.close()
        log.close()
        print("Test log saved:",log.dir)
if __name__=="__main__": main()
