"""Groq backend (AI_PROVIDER=groq) - for testing with a Groq API key instead of Claude.

Same functions and return shapes as listener_server/claude.py (complete / stream / warm), so the
endpoints work unchanged. Groq uses the OpenAI-compatible Chat Completions API:
  POST https://api.groq.com/openai/v1/chat/completions   (Authorization: Bearer GROQ_API_KEY)
Model roles are mapped from the Claude model names used by the server:
  Haiku-class (fast: Listener, draft line, hints)  -> GROQ_FAST_MODEL   (default openai/gpt-oss-20b)
  Opus/Sonnet-class (answer, coach, preparation)   -> GROQ_MAIN_MODEL   (default openai/gpt-oss-120b)
  requests that carry a screenshot                 -> GROQ_VISION_MODEL (default empty = images dropped;
                                                      Groq's vision models are preview models)
Structured replies use response_format json_schema (strict on gpt-oss models) or JSON mode.
Groq rate limits are low on free/developer plans (tens of requests and ~8K tokens per minute),
so long sessions and repository preparation can hit 429s; the client waits and retries.
"""
import io, json, os, time, urllib.error, urllib.request

BASE_URL = 'https://api.groq.com/openai/v1'
STRICT_SCHEMA_MODELS = ('openai/gpt-oss-20b', 'openai/gpt-oss-120b')
REASONING_MODELS = ('openai/gpt-oss-',)
TRANSIENT = {408, 429, 500, 502, 503, 504}
USER_AGENT = 'interview-practice-assistant'


def api_key():
    return os.getenv('GROQ_API_KEY', '').strip()


def fast_model(): return os.getenv('GROQ_FAST_MODEL', 'openai/gpt-oss-20b')
def main_model(): return os.getenv('GROQ_MAIN_MODEL', 'openai/gpt-oss-120b')
def vision_model(): return os.getenv('GROQ_VISION_MODEL', '').strip()


def max_output_tokens():
    try: return int(os.getenv('GROQ_MAX_OUTPUT_TOKENS', '2048'))
    except ValueError: return 2048


def resolve_model(model, has_image=False):
    if has_image and vision_model(): return vision_model()
    if not model or model.startswith('claude-haiku'): return fast_model()
    if model.startswith('claude-'): return main_model()
    return model   # already a Groq model id


def _convert_content(content, keep_images):
    """Anthropic content (str or blocks) -> OpenAI-style content."""
    if isinstance(content, str): return content
    parts = []
    for block in content or []:
        if block.get('type') == 'text': parts.append({'type': 'text', 'text': block.get('text', '')})
        elif block.get('type') == 'image' and keep_images:
            src = block.get('source') or {}
            parts.append({'type': 'image_url', 'image_url': {'url': f"data:{src.get('media_type', 'image/jpeg')};base64,{src.get('data', '')}"}})
    if all(p['type'] == 'text' for p in parts): return '\n'.join(p['text'] for p in parts)
    return parts


def _has_image(messages):
    return any(isinstance(m.get('content'), list) and any(b.get('type') == 'image' for b in m['content']) for m in messages)


def build_body(model, system, messages, max_tokens, effort=None, json_schema=None, profile='', stream=False, thinking_off=False):
    has_image = _has_image(messages)
    groq_model = resolve_model(model, has_image)
    keep_images = has_image and groq_model == vision_model()
    system_text = system + ('\n\nCANDIDATE PROFILE (grounded facts; use only these for resume/project claims):\n' + profile if profile else '')
    if json_schema and not groq_model.startswith(STRICT_SCHEMA_MODELS):
        system_text += '\n\nReply with a single JSON object that follows this JSON schema exactly:\n' + json.dumps(json_schema)
    out = [{'role': 'system', 'content': system_text}]
    for m in messages:
        out.append({'role': m['role'], 'content': _convert_content(m.get('content'), keep_images)})
    body = {'model': groq_model, 'messages': out, 'max_completion_tokens': max(1, min(int(max_tokens), max_output_tokens()))}
    if json_schema:
        if groq_model.startswith(STRICT_SCHEMA_MODELS):
            body['response_format'] = {'type': 'json_schema', 'json_schema': {'name': 'reply', 'strict': True, 'schema': json_schema}}
        else:
            body['response_format'] = {'type': 'json_object'}
    if groq_model.startswith(REASONING_MODELS):
        level = 'low' if thinking_off else {'low': 'low', 'medium': 'medium', 'high': 'high', 'xhigh': 'high', 'max': 'high'}.get(effort or 'low', 'low')
        body['reasoning_effort'] = level
        body['reasoning_format'] = 'hidden'   # keep the reasoning out of the visible answer
    if stream: body['stream'] = True
    return body, groq_model


def _post(path, body, timeout, content_type='application/json'):
    data = body if isinstance(body, (bytes, bytearray)) else json.dumps(body).encode()
    req = urllib.request.Request(BASE_URL + path, data=data, method='POST',
                                 headers={'Authorization': 'Bearer ' + api_key(), 'Content-Type': content_type, 'User-Agent': USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def _with_retries(path, body, timeout, attempts=4, sleep=time.sleep, content_type='application/json'):
    from listener_server.claude import ClaudeError
    if not api_key(): raise ClaudeError('GROQ_API_KEY is not configured on the server', 503)
    for attempt in range(1, attempts + 1):
        try:
            return _post(path, body, timeout, content_type)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors='replace')[:600]
            if exc.code not in TRANSIENT or attempt >= attempts:
                raise ClaudeError(f'Groq API error {exc.code}: {detail}', exc.code if exc.code < 500 else 502)
            try: wait = min(10.0, float(exc.headers.get('retry-after')))
            except Exception: wait = 1.0 * attempt
            sleep(wait)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            if attempt >= attempts: raise ClaudeError(f'Groq request failed: {exc}')
            sleep(0.7 * attempt)


def _usage(u):
    u = u or {}
    return {'input_tokens': u.get('prompt_tokens'), 'output_tokens': u.get('completion_tokens'), 'cache_read_input_tokens': 0}


def complete(model, system, messages, max_tokens=2000, effort=None, json_schema=None, profile='', fast=False,
             thinking_off=False, timeout=90, attempts=4, sleep=time.sleep):
    started = time.monotonic()
    body, groq_model = build_body(model, system, messages, max_tokens, effort, json_schema, profile, False, thinking_off)
    with _with_retries('/chat/completions', body, timeout, attempts, sleep) as r: data = json.loads(r.read().decode())
    choice = (data.get('choices') or [{}])[0]
    text = (choice.get('message') or {}).get('content') or ''
    stop = {'length': 'max_tokens', 'stop': 'end_turn'}.get(choice.get('finish_reason'), choice.get('finish_reason'))
    return {'model': data.get('model', groq_model), 'stop_reason': stop, 'content': [{'type': 'text', 'text': text}] if text else [],
            'usage': _usage(data.get('usage')), 'timing_ms': int((time.monotonic() - started) * 1000)}


def stream(model, system, messages, max_tokens=4000, effort=None, profile='', fast=False, thinking_off=False,
           timeout=90, attempts=4, stop_event=None, sleep=time.sleep):
    started = time.monotonic()
    body, groq_model = build_body(model, system, messages, max_tokens, effort, None, profile, True, thinking_off)
    first_ms = None; usage = {}
    with _with_retries('/chat/completions', body, timeout, attempts, sleep) as r:
        for raw in r:
            if stop_event is not None and stop_event.is_set(): break
            line = raw.decode('utf-8', errors='replace').strip()
            if not line.startswith('data:'): continue
            data = line[5:].strip()
            if data == '[DONE]': break
            try: chunk = json.loads(data)
            except json.JSONDecodeError: continue
            if chunk.get('usage') or (chunk.get('x_groq') or {}).get('usage'):
                usage = _usage(chunk.get('usage') or chunk['x_groq']['usage'])
            for choice in chunk.get('choices') or []:
                text = (choice.get('delta') or {}).get('content')
                if text:
                    if first_ms is None: first_ms = int((time.monotonic() - started) * 1000)
                    yield 'text', text
    yield 'meta', {'model': groq_model, 'first_token_ms': first_ms, 'total_ms': int((time.monotonic() - started) * 1000),
                   'usage': usage, 'speed': None}


def warm(*args, **kwargs):
    return {}   # Groq has no client-controlled prompt cache: nothing to pre-warm


def _multipart(fields, file_field, filename, file_bytes, mime):
    boundary = 'practice' + os.urandom(8).hex()
    out = io.BytesIO()
    for name, value in fields.items():
        if value in (None, ''): continue
        out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    out.write(f'--{boundary}\r\nContent-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode())
    out.write(file_bytes); out.write(f'\r\n--{boundary}--\r\n'.encode())
    return out.getvalue(), f'multipart/form-data; boundary={boundary}'


def transcribe(wav_bytes, language=None, prompt=None, timeout=30):
    """Groq Whisper transcription of one utterance (WAV bytes) -> (text, confidence)."""
    import math
    model = os.getenv('GROQ_STT_MODEL', 'whisper-large-v3-turbo')
    fields = {'model': model, 'response_format': 'verbose_json', 'temperature': '0',
              'language': None if (language or 'multi') in ('multi', 'auto') else language, 'prompt': (prompt or '')[:600]}
    body, ctype = _multipart(fields, 'file', 'utterance.wav', wav_bytes, 'audio/wav')
    with _with_retries('/audio/transcriptions', body, timeout, content_type=ctype) as r: data = json.loads(r.read().decode())
    segments = data.get('segments') or []
    probs = [math.exp(min(0.0, s['avg_logprob'])) for s in segments if isinstance(s.get('avg_logprob'), (int, float))]
    return (data.get('text') or '').strip(), (round(sum(probs) / len(probs), 3) if probs else None)
