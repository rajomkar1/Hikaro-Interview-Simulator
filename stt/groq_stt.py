"""STT_PROVIDER=groq: utterance-level transcription with Groq Whisper, through our own server
(/stt/transcribe), so the Groq key never leaves the server.

Speech is cut into utterances by the same voice-activity detector as the local whisper option, and
each utterance is sent once. There are no partial (interim) transcripts, so answers cannot start
before the interviewer finishes - fine for testing; Deepgram streaming is the low-latency option.
Groq bills each request as at least 10 seconds and limits requests per minute.
"""
import io, json, os, urllib.parse, urllib.request, wave


def float_audio_to_wav(samples, rate=16000):
    """float32 mono samples in [-1, 1] -> 16-bit WAV bytes."""
    import numpy as np
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    return buf.getvalue()


class ServerWhisperTranscriber:
    def __init__(self, endpoint=None, language='multi', vocabulary=None, timeout=30):
        self.endpoint = (endpoint or os.getenv('LISTENER_API_URL', 'http://127.0.0.1:8765')).rstrip('/')
        self.language = '' if (language or 'auto') in ('multi', 'auto') else language
        terms = [v for v in (vocabulary or []) if v][:40]
        self.prompt = ('Technical interview. Terms: ' + ', '.join(terms)) if terms else 'Technical interview.'
        self.timeout = timeout

    def __call__(self, audio):
        from answer.net import urlopen_retry
        body = float_audio_to_wav(audio)
        query = urllib.parse.urlencode({'language': self.language, 'prompt': self.prompt})
        headers = {'Content-Type': 'audio/wav'}
        if os.getenv('LISTENER_SERVER_TOKEN'): headers['Authorization'] = 'Bearer ' + os.getenv('LISTENER_SERVER_TOKEN', '')
        make = lambda: urllib.request.Request(f'{self.endpoint}/stt/transcribe?{query}', data=body, headers=headers, method='POST')
        with urlopen_retry(make, timeout=self.timeout, attempts=3) as r:
            data = json.loads(r.read().decode())
        return data.get('text', ''), data.get('confidence')


def connection_for(config, audio_input, processor, log):
    """Pick the STT transport for config.provider: deepgram | whisper (local) | groq (via server)."""
    provider = getattr(config, 'provider', 'deepgram')
    if provider == 'whisper':
        from .whisper_local import WhisperLocalConnection
        return WhisperLocalConnection(config, audio_input, processor, log)
    if provider == 'groq':
        from .whisper_local import WhisperLocalConnection
        transcriber = ServerWhisperTranscriber(language=getattr(config, 'whisper_language', 'en'), vocabulary=config.vocabulary)
        return WhisperLocalConnection(config, audio_input, processor, log, transcriber=transcriber)
    from .deepgram_client import DeepgramConnection
    return DeepgramConnection(config, audio_input, processor, log)
