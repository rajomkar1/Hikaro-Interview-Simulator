"""Deepgram live transcription WebSocket transport (one connection per source)."""
import asyncio, json, urllib.parse

class DeepgramConnection:
    def __init__(self, config, audio_input, processor, log):
        self.config, self.input, self.processor, self.log = config, audio_input, processor, log
        self._stop = asyncio.Event()
        self._ws = None

    def _url(self):
        params = {
            "model": self.config.model,
            "encoding": "linear16",
            "sample_rate": str(self.input.rate),
            "channels": str(self.input.channels),
            "interim_results": str(self.config.interim_results).lower(),
            "punctuate": str(self.config.punctuation).lower(),
            "smart_format": str(self.config.smart_format).lower(),
            "endpointing": str(self.config.endpointing_ms),
            "language": self.config.language,
            "keyterm": self.config.vocabulary,
        }
        if self.config.interim_results:
            # End-of-speech signals for the Listener: UtteranceEnd after 1 s of no words, SpeechStarted on voice.
            params["utterance_end_ms"] = str(getattr(self.config, "utterance_end_ms", 1000))
            params["vad_events"] = "true"
        if getattr(self.config, "diarize", False) and getattr(self.input, "speaker", "") == "interviewer":
            params["diarize"] = "true"
        base = self.config.proxy_url or "wss://api.deepgram.com/v1/listen"
        # Repeated keyterm params are supported by Deepgram Nova-3.
        flat = [(k, v) for k, values in params.items() for v in (values if isinstance(values, list) else [values])]
        return base + ("&" if "?" in base else "?") + urllib.parse.urlencode(flat)

    async def _connect(self):
        import websockets
        # Support both older and newer websockets keyword names.
        headers = ({"Authorization": f"Token {self.config.api_key}"} if self.config.api_key and not self.config.proxy_url else ({"Authorization": f"Bearer {self.config.proxy_auth_token}"} if self.config.proxy_auth_token else {}))
        try:
            return await websockets.connect(self._url(), additional_headers=headers, ping_interval=20, ping_timeout=20, max_size=8*1024*1024)
        except TypeError:
            return await websockets.connect(self._url(), extra_headers=headers, ping_interval=20, ping_timeout=20, max_size=8*1024*1024)

    async def _sender(self, ws):
        while not self._stop.is_set():
            chunk = await asyncio.to_thread(self.input.get_chunk, self.config.queue_poll_seconds)
            if chunk is None:
                if getattr(self.input, "done", False):
                    self._stop.set()  # WAV replay is finite; do not reconnect at EOF.
                    try: await ws.send(json.dumps({"type": "CloseStream"}))
                    except Exception: pass
                    return
                continue
            timestamp, audio = chunk
            if hasattr(self.processor, "set_audio_origin") and getattr(self, "_audio_origin_ms", None) is None:
                self._audio_origin_ms = timestamp
                self.processor.set_audio_origin(timestamp)
            if audio:
                await ws.send(audio)
        try:
            await ws.send(json.dumps({"type": "CloseStream"}))
        except Exception:
            pass

    async def _receiver(self, ws):
        async for msg in ws:
            self.processor.process_message(msg)

    async def run(self):
        attempts = 0
        delay = 1.0
        while not self._stop.is_set():
            try:
                self._audio_origin_ms = None
                if hasattr(self.processor, "reset_connection"): self.processor.reset_connection()
                self._ws = await self._connect()
                self.log.log("stt_connected", speaker=self.input.speaker, model=self.config.model)
                attempts = 0; delay = 1.0
                sender = asyncio.create_task(self._sender(self._ws))
                receiver = asyncio.create_task(self._receiver(self._ws))
                done, pending = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
                # If the sender finishes normally (shutdown or WAV EOF), give the
                # provider a short window to flush final transcript messages.
                if sender in done and not receiver.done():
                    try:
                        await asyncio.wait_for(receiver, timeout=8.0)
                    except asyncio.TimeoutError:
                        receiver.cancel()
                        await asyncio.gather(receiver, return_exceptions=True)
                    pending = []
                else:
                    for task in pending: task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                for task in done:
                    if not task.cancelled():
                        exc = task.exception()
                        if exc and not self._stop.is_set(): raise exc
                await self._ws.close()
                self._ws = None
                if not self._stop.is_set() and not getattr(self.input, "done", False):
                    raise ConnectionError("STT WebSocket ended unexpectedly")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                attempts += 1
                self.log.log("stt_connection_error", speaker=self.input.speaker, error=str(exc), attempt=attempts)
                max_attempts = self.config.reconnect_attempts
                if max_attempts and attempts >= max_attempts:
                    self.log.log("stt_stopped_retries", speaker=self.input.speaker)
                    break
                await asyncio.sleep(delay)
                delay = min(self.config.reconnect_max_seconds, delay * 2)
        if self._ws:
            try: await self._ws.close()
            except Exception: pass

    def stop(self):
        self._stop.set()
