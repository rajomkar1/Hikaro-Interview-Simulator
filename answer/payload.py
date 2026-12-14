"""Helpers that keep requests to the AI server small and fast.

* compact_context(): drops data the server never needs (prepared Q&A bank,
  raw repository dumps, STT vocabulary, local file paths) and trims long lists.
* screen_attachment(): turns a full-resolution screenshot into a downscaled
  JPEG (max 1568 px long edge, well under the provider's 5 MB image limit).
  Results are cached per file, so repeated calls cost nothing.
"""
import base64, os, threading

# Keys that are useful locally but must not be sent with every request.
_LOCAL_ONLY = {'prepared_questions', 'repositories', 'custom_vocab', 'screen_file',
               'prepared_question_count', 'repository_errors', 'supplement_error', 'profile',
               # duplicates of conversation_history / local bookkeeping - not needed by the AI
               'candidate_history', 'recent_interviewer', 'recent_turns', 'problem_history',
               'skipped_acknowledgements', 'trainer_session', 'documents'}
HISTORY_TURNS = 8   # recent turns sent verbatim; older ones arrive as conversation_summary
MAX_EDGE = 1568
JPEG_QUALITY = 70
MAX_RAW_BYTES = 3_500_000  # fallback when Pillow is unavailable

_cache_lock = threading.Lock()
_cache = {}  # (path, mtime) -> attachment dict


def compact_context(context, history_limit=HISTORY_TURNS):
    ctx = {k: v for k, v in (context or {}).items() if k not in _LOCAL_ONLY}
    if isinstance(ctx.get('conversation_history'), list):
        ctx['conversation_history'] = ctx['conversation_history'][-history_limit:]
    return ctx


def screen_attachment(path):
    """Return {'mime_type','base64'} for the screenshot at *path*, or None."""
    if not path:
        return None
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    key = (path, mtime)
    with _cache_lock:
        if key in _cache:
            return _cache[key]
    result = None
    try:
        from PIL import Image
        import io
        with Image.open(path) as img:
            img = img.convert('RGB')
            img.thumbnail((MAX_EDGE, MAX_EDGE))
            buf = io.BytesIO()
            img.save(buf, 'JPEG', quality=JPEG_QUALITY, optimize=True)
        result = {'mime_type': 'image/jpeg', 'base64': base64.b64encode(buf.getvalue()).decode('ascii')}
    except ImportError:
        try:
            if os.path.getsize(path) <= MAX_RAW_BYTES:
                mime = 'image/jpeg' if path.lower().endswith(('.jpg', '.jpeg')) else 'image/png'
                with open(path, 'rb') as f:
                    result = {'mime_type': mime, 'base64': base64.b64encode(f.read()).decode('ascii')}
        except OSError:
            result = None
    except Exception:
        result = None
    with _cache_lock:
        if len(_cache) > 32:
            _cache.clear()
        _cache[key] = result
    return result
