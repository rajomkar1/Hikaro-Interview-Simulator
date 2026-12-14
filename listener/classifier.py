"""LLM-backed Listener classifier client. No provider key is stored in desktop code."""
import json, os, urllib.request, urllib.error
from answer.net import urlopen_retry
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

class ListenerClassifier:
    def __init__(self, endpoint=None, timeout=8.0):
        self.endpoint = (endpoint or os.getenv("LISTENER_API_URL", "http://127.0.0.1:8765")).rstrip("/")
        self.timeout = timeout
        self._last_screen_path = None
        self.last_metrics = None

    def classify(self, text, context=None, screen=None):
        payload = {"text": text, "context": context or {}, "screen": None}
        # Send a screenshot only when the screen actually changed since the last one we sent
        # (screen["force_image"] lets a caller insist). Images are downscaled JPEGs, not raw PNGs.
        path = screen.get("path") if screen else None
        if path and (path != self._last_screen_path or screen.get("force_image")):
            try:
                from answer.payload import screen_attachment
                attachment = screen_attachment(path)
            except Exception:
                attachment = None
            if attachment:
                payload["screen"] = {"filename": os.path.basename(path), **attachment}
                self._last_screen_path = path
        body = json.dumps(payload).encode()
        headers = {"Content-Type": "application/json"}
        if os.getenv("LISTENER_SERVER_TOKEN"): headers["Authorization"] = "Bearer " + os.getenv("LISTENER_SERVER_TOKEN", "")
        make = lambda: urllib.request.Request(self.endpoint + "/listener/classify", data=body, headers=headers, method="POST")
        try:
            # One quick retry covers brief network blips; the Listener re-queues final utterances itself.
            with urlopen_retry(make, timeout=self.timeout, attempts=2, backoff=(0.6,)) as response:
                result = json.loads(response.read().decode())
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:500]
            raise RuntimeError(f"Listener server HTTP {e.code}: {detail}") from e
        except Exception as e:
            raise RuntimeError(f"Listener server unavailable: {e}") from e
        self.last_metrics = result.get("metrics") if isinstance(result, dict) else None
        return result.get("classification", result)
