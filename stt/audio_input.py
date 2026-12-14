"""Adapters for live capture queues and WAV files."""
import queue
import threading
import wave
import time

STT_RATE = 16000


def to_linear16_mono_16k(data, rate, channels):
    """Interleaved PCM16 at any rate/channels -> PCM16 mono 16 kHz (what speech models use).
    48 kHz stereo -> 16 kHz mono is 6x less upload to the STT provider."""
    import numpy as np
    samples = np.frombuffer(data, dtype=np.int16).astype(np.float32)
    if channels > 1:
        usable = len(samples) - (len(samples) % channels)
        samples = samples[:usable].reshape(-1, channels).mean(axis=1)
    if rate != STT_RATE and len(samples):
        ratio = rate / STT_RATE
        if abs(ratio - round(ratio)) < 1e-6 and round(ratio) > 1:
            k = int(round(ratio)); usable = len(samples) - (len(samples) % k)
            samples = samples[:usable].reshape(-1, k).mean(axis=1)        # 48k -> 16k: average every 3
        else:
            n = max(1, int(round(len(samples) / ratio)))
            samples = np.interp(np.linspace(0, len(samples) - 1, n), np.arange(len(samples)), samples)
    return np.clip(samples, -32768, 32767).astype(np.int16).tobytes()


def downsample_enabled():
    import os
    return os.getenv("STT_DOWNSAMPLE", "true").strip().lower() not in ("0", "false", "no", "off")


class LiveQueueInput:
    def __init__(self, audio_stream, downsample=None):
        self.stream = audio_stream
        self.queue = audio_stream.live
        self.speaker = audio_stream.speaker
        self.source_rate = audio_stream.rate
        self.source_channels = audio_stream.channels
        self.downsample = downsample_enabled() if downsample is None else downsample
        if self.downsample:
            try:
                import numpy  # noqa: F401
            except ImportError:
                self.downsample = False
        self.rate = STT_RATE if self.downsample else self.source_rate
        self.channels = 1 if self.downsample else self.source_channels

    def get_chunk(self, timeout=0.15):
        try:
            item = self.queue.get(timeout=timeout)
        except queue.Empty:
            return None
        if self.downsample and item:
            timestamp, audio = item
            return timestamp, to_linear16_mono_16k(audio, self.source_rate, self.source_channels)
        return item

class WAVInput:
    """Replay PCM16 WAV data as timestamped chunks; useful for offline testing."""
    def __init__(self, path, speaker=None, chunk_ms=100, realtime=True):
        self.path = path
        self.speaker = speaker or self._infer_speaker(path)
        self.wave = wave.open(path, "rb")
        if self.wave.getsampwidth() != 2:
            raise ValueError("WAV replay currently supports 16-bit PCM only")
        self.rate = self.wave.getframerate()
        self.channels = self.wave.getnchannels()
        self.frames_per_chunk = max(1, int(self.rate * chunk_ms / 1000))
        self._t = 0
        self.realtime = realtime
        self._wall_start = None
        self._lock = threading.Lock()
        self.done = False

    @staticmethod
    def _infer_speaker(path):
        name = path.lower()
        if "interviewer" in name: return "interviewer"
        if "candidate" in name: return "candidate"
        return "audio"

    def get_chunk(self, timeout=0):
        with self._lock:
            if self.realtime:
                if self._wall_start is None: self._wall_start = time.monotonic()
                due = self._t / 1000.0
                wait = due - (time.monotonic() - self._wall_start)
                if wait > 0: time.sleep(wait)
            data = self.wave.readframes(self.frames_per_chunk)
            if not data:
                self.done = True
                return None
            ts = self._t
            self._t += int(self.frames_per_chunk * 1000 / self.rate)
            return (ts, data)

    def close(self):
        self.wave.close()
