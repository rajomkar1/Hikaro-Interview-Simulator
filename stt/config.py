"""Speech-to-text configuration loaded from environment/.env."""
from dataclasses import dataclass
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

@dataclass
class STTConfig:
    api_key: str = os.getenv("DEEPGRAM_API_KEY", "")
    proxy_url: str = os.getenv("STT_PROXY_URL", "")
    proxy_auth_token: str = os.getenv("LISTENER_SERVER_TOKEN", "")
    vocabulary: list = None
    model: str = os.getenv("STT_MODEL", "nova-3")
    language: str = os.getenv("STT_LANGUAGE", "multi")
    interim_results: bool = os.getenv("STT_INTERIM_RESULTS", "true").lower() == "true"
    punctuation: bool = os.getenv("STT_PUNCTUATION", "true").lower() == "true"
    smart_format: bool = os.getenv("STT_SMART_FORMAT", "true").lower() == "true"
    endpointing_ms: int = int(os.getenv("STT_ENDPOINTING_MS", "300"))
    utterance_end_ms: int = int(os.getenv("STT_UTTERANCE_END_MS", "1000"))
    reconnect_max_seconds: float = float(os.getenv("STT_RECONNECT_MAX_SECONDS", "20"))
    reconnect_attempts: int = int(os.getenv("STT_RECONNECT_ATTEMPTS", "0")) # 0 = forever
    queue_poll_seconds: float = 0.15
    # Speaker separation on the interviewer/system stream (group discussions: several voices).
    diarize: bool = os.getenv("STT_DIARIZE", "true").lower() == "true"
    # "deepgram" (cloud streaming, default), "whisper" (local faster-whisper) or "groq" (Groq Whisper via the server).
    provider: str = os.getenv("STT_PROVIDER", "deepgram").strip().lower()
    whisper_model: str = os.getenv("STT_WHISPER_MODEL", "small")
    whisper_device: str = os.getenv("STT_WHISPER_DEVICE", "auto")
    whisper_compute_type: str = os.getenv("STT_WHISPER_COMPUTE_TYPE", "int8")
    whisper_interim: bool = os.getenv("STT_WHISPER_INTERIM", "false").lower() == "true"
    # Whisper guesses the language per clip and can mistake short Hinglish for another language;
    # "en" keeps transcripts in English letters (Hindi words are written phonetically). "auto" = guess.
    whisper_language: str = os.getenv("STT_WHISPER_LANGUAGE", "en").strip().lower()

    def __post_init__(self):
        raw = os.getenv("STT_CUSTOM_VOCAB", "")
        if self.vocabulary is None:
            self.vocabulary = [x.strip() for x in raw.split(";") if x.strip()]

    @classmethod
    def from_env(cls):
        return cls()

    def validate(self):
        if self.provider not in ("deepgram", "whisper", "groq"):
            raise ValueError("STT_PROVIDER must be 'deepgram', 'whisper' or 'groq'.")
        if self.provider in ("whisper", "groq"):
            return
        if not self.api_key and not self.proxy_url:
            raise ValueError("Configure STT_PROXY_URL (recommended) or DEEPGRAM_API_KEY.")
