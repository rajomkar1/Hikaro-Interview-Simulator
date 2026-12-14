"""Local speech-to-text with faster-whisper (STT_PROVIDER=whisper): no cloud STT and no internet
needed for transcription once the model is downloaded.

It has the same interface as DeepgramConnection (async run(), stop()) and feeds the same
TranscriptProcessor with Deepgram-shaped messages, so the Listener and everything after it are
unchanged. Speech is cut into utterances with a simple energy-based voice-activity detector:
an utterance ends after STT_ENDPOINTING_MS of silence (minimum 500 ms) or 25 s of speech.

Limits compared with Deepgram: no speaker separation (diarization) on the interviewer stream,
interim (partial) results only if STT_WHISPER_INTERIM=true (costs CPU), and accuracy/speed depend
on the PC (model "small" with int8 is a reasonable CPU default; "medium"/"large-v3" need a GPU).
"""
import asyncio, json, math, threading, time

TARGET_RATE = 16000
MIN_UTTERANCE_SECONDS = 0.3
MAX_UTTERANCE_SECONDS = 25.0
INTERIM_EVERY_SECONDS = 1.5

_models = {}
_models_lock = threading.Lock()
_transcribe_lock = threading.Lock()   # one transcription at a time keeps CPU use predictable


def pcm16_to_mono_16k(data, rate, channels):
    """bytes of interleaved PCM16 -> float32 mono at 16 kHz in [-1, 1]."""
    import numpy as np
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        usable = len(samples) - (len(samples) % channels)
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    if rate != TARGET_RATE and len(samples):
        duration = len(samples) / float(rate)
        target_len = max(1, int(round(duration * TARGET_RATE)))
        samples = np.interp(np.linspace(0, len(samples) - 1, target_len), np.arange(len(samples)), samples).astype(np.float32)
    return samples


class FasterWhisperTranscriber:
    """Callable(audio_float32_16k) -> (text, confidence). The model is loaded once and shared."""
    def __init__(self, model='small', device='auto', compute_type='int8', language='multi', vocabulary=None):
        self.model_name, self.device, self.compute_type = model, device, compute_type
        self.language = None if (language or 'multi') in ('multi', 'auto', '') else language
        terms = [v for v in (vocabulary or []) if v][:60]
        self.initial_prompt = ('Technical interview. Terms: ' + ', '.join(terms)) if terms else 'Technical interview.'

    def _model(self):
        key = (self.model_name, self.device, self.compute_type)
        with _models_lock:
            if key not in _models:
                from faster_whisper import WhisperModel
                _models[key] = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
            return _models[key]

    def __call__(self, audio):
        model = self._model()
        with _transcribe_lock:
            segments, _info = model.transcribe(audio, language=self.language, initial_prompt=self.initial_prompt,
                                               beam_size=1, vad_filter=False, condition_on_previous_text=False)
            segments = list(segments)
        text = ' '.join(s.text.strip() for s in segments if s.text and s.text.strip()).strip()
        probs = [math.exp(min(0.0, s.avg_logprob)) for s in segments if getattr(s, 'avg_logprob', None) is not None]
        return text, (round(sum(probs) / len(probs), 3) if probs else None)


class EnergyVAD:
    """Adaptive energy threshold: speech when RMS is well above the running noise floor."""
    def __init__(self, min_threshold=0.008, ratio=3.0):
        self.noise = None; self.min_threshold = min_threshold; self.ratio = ratio

    def is_speech(self, samples):
        import numpy as np
        if not len(samples): return False
        rms = float(np.sqrt(np.mean(samples * samples)))
        if self.noise is None: self.noise = rms
        speech = rms > max(self.min_threshold, self.noise * self.ratio)
        if not speech: self.noise = 0.95 * self.noise + 0.05 * rms   # learn the noise floor only on silence
        return speech


class WhisperLocalConnection:
    def __init__(self, config, audio_input, processor, log, transcriber=None):
        self.config, self.input, self.processor, self.log = config, audio_input, processor, log
        self.transcriber = transcriber or FasterWhisperTranscriber(config.whisper_model, config.whisper_device,
                                                                   config.whisper_compute_type, getattr(config, 'whisper_language', 'en'), config.vocabulary)
        self.endpoint_ms = max(500, int(getattr(config, 'endpointing_ms', 300)))
        self.interim = bool(getattr(config, 'whisper_interim', False))
        self._stop = asyncio.Event(); self.vad = EnergyVAD()
        self._origin_ms = None; self._chain = None; self._reset()

    def _reset(self):
        self._buffer = []; self._samples = 0; self._speech_start_ms = None; self._silence_ms = 0; self._last_interim = 0.0

    def _emit(self, text, confidence, final, start_ms=None):
        if not text: return
        start_ms = self._speech_start_ms if start_ms is None else start_ms
        start = max(0.0, ((start_ms or 0) - (self._origin_ms or 0)) / 1000.0)
        alt = {'transcript': text}
        if confidence is not None: alt['confidence'] = confidence
        msg = {'type': 'Results', 'is_final': final, 'speech_final': final, 'start': start, 'channel': {'alternatives': [alt]}}
        self.processor.process_message(json.dumps(msg))

    async def _transcribe(self, final):
        """Hand the current utterance to a background job and keep listening immediately.

        Jobs run one after another per stream (so transcripts stay in order), but this stream
        never stops reading audio while one is in progress - speech that overlaps the other
        person, or follows straight on, is not held back."""
        import numpy as np
        audio = np.concatenate(self._buffer) if self._buffer else np.zeros(0, dtype=np.float32)
        start_ms = self._speech_start_ms
        if final: self._reset()
        if len(audio) < MIN_UTTERANCE_SECONDS * TARGET_RATE: return
        if not final and self._chain is not None and not self._chain.done(): return   # skip interim while busy
        previous = self._chain

        async def job():
            if previous is not None:
                try: await previous
                except Exception: pass
            try:
                text, confidence = await asyncio.to_thread(self.transcriber, audio)
                self._emit(text, confidence, final, start_ms)
            except Exception as exc:
                self.log.log('stt_connection_error', speaker=self.input.speaker, error=f'whisper: {exc}', attempt=1)
        self._chain = asyncio.ensure_future(job())

    async def drain(self):
        """Wait for queued transcriptions (end of session / tests)."""
        while self._chain is not None and not self._chain.done():
            await asyncio.shield(self._chain)

    async def feed(self, timestamp_ms, data):
        """Process one audio chunk (also used directly by tests)."""
        if self._origin_ms is None:
            self._origin_ms = timestamp_ms
            if hasattr(self.processor, 'set_audio_origin'): self.processor.set_audio_origin(timestamp_ms)
        samples = pcm16_to_mono_16k(data, self.input.rate, self.input.channels)
        chunk_ms = 1000.0 * len(samples) / TARGET_RATE
        if self.vad.is_speech(samples):
            if self._speech_start_ms is None: self._speech_start_ms = timestamp_ms
            self._silence_ms = 0
        elif self._speech_start_ms is not None:
            self._silence_ms += chunk_ms
        if self._speech_start_ms is None: return
        self._buffer.append(samples); self._samples += len(samples)
        seconds = self._samples / TARGET_RATE
        if self._silence_ms >= self.endpoint_ms or seconds >= MAX_UTTERANCE_SECONDS:
            await self._transcribe(final=True)
        elif self.interim and seconds >= 1.0 and time.monotonic() - self._last_interim >= INTERIM_EVERY_SECONDS:
            self._last_interim = time.monotonic(); await self._transcribe(final=False)

    async def run(self):
        self.log.log('stt_connected', speaker=self.input.speaker, model=f'faster-whisper:{self.config.whisper_model}')
        while not self._stop.is_set():
            chunk = await asyncio.to_thread(self.input.get_chunk, self.config.queue_poll_seconds)
            if chunk is None:
                if getattr(self.input, 'done', False): break
                continue
            await self.feed(*chunk)
        if self._speech_start_ms is not None: await self._transcribe(final=True)  # flush the last utterance
        await self.drain()

    def stop(self):
        self._stop.set()
