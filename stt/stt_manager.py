"""Runs independent STT connections for interviewer and candidate."""
import asyncio, threading
from .audio_input import LiveQueueInput
from .transcript import TranscriptProcessor
from .deepgram_client import DeepgramConnection

class STTManager:
    def __init__(self, audio_streams, log, config, callback=None):
        self.log, self.config, self.callback = log, config, callback
        self.inputs = [LiveQueueInput(s) for s in audio_streams]
        self.connections = []
        self._thread = None
        self._loop = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        from .groq_stt import connection_for
        for inp in self.inputs:
            processor = TranscriptProcessor(inp.speaker, log, callback)
            self.connections.append(connection_for(config, inp, processor, log))

    def start(self):
        self.config.validate()
        self._thread = threading.Thread(target=self._thread_main, name="STTManager", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def _thread_main(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_until_complete(self._run_all())
        finally:
            self._loop.close()

    async def _run_all(self):
        tasks = [asyncio.create_task(c.run()) for c in self.connections]
        if self._stop.is_set():
            for c in self.connections: c.stop()
        await asyncio.gather(*tasks, return_exceptions=True)

    def stop(self):
        self._stop.set()
        if self._loop and self._loop.is_running():
            for c in self.connections:
                self._loop.call_soon_threadsafe(c._stop.set)

    def join(self, timeout=None):
        if self._thread: self._thread.join(timeout)
