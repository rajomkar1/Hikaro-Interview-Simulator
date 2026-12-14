"""One place that knows how to call Claude for this server (official Anthropic Python SDK).

Speed / correctness rules handled here (Claude Opus 5.5 / Sonnet 5.5 / Haiku 5.5):
  * one SDK client per API key, reused for every request: HTTP keep-alive, so no new TLS
    handshake per call;
  * thinking is always on for Opus/Sonnet, so no `temperature`; depth is `output_config.effort`.
    Haiku 5.5 calls on the live path (Listener, first line, hints, screen description) turn
    thinking off for the lowest latency;
  * no forced tool_choice on Opus/Sonnet 5.5 - structured replies use `output_config.format`;
  * prompt caching: system prompt + stable candidate profile as cached system blocks with a
    1-hour TTL (a 1-2 hour session pays the write once); `warm()` pre-writes the answer prefix;
  * fast mode (`speed: "fast"`) on Claude Opus 5.5; on its separate rate limit (429) the request is
    retried at standard speed;
  * server-side refusal fallbacks (`fallbacks: "default"`) on Opus 5.5 / Sonnet 5.5;
  * retries for 429 / 5xx / 529 / connection errors, with a second model for the last try on overload.
"""
import json, os, threading, time

FAST_MODE_MODELS = {'claude-opus-5-5'}
FALLBACK_MODELS = {'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-fable-5-2', 'claude-fable-5-1'}
FALLBACK_BETA = 'server-side-fallback-2026-07-01'
TRANSIENT = {408, 409, 429, 500, 502, 503, 504, 529}
PROFILE_KEYS = ('role', 'candidate_stack', 'resume_facts', 'project_names', 'project_notes',
                'job_description', 'job_domain_terms', 'candidate_background', 'resume_text', 'instructions', 'experience_level')

_clients = {}
_clients_lock = threading.Lock()


def provider():
    """'claude' (default) or 'groq' (testing with a Groq API key, see groq_client.py)."""
    return os.getenv('AI_PROVIDER', 'claude').strip().lower()


def provider_key_configured(anthropic_key=''):
    if provider() == 'groq': return bool(os.getenv('GROQ_API_KEY', '').strip())
    return bool(anthropic_key)


class ClaudeError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message); self.status = status


class RefusalError(ClaudeError):
    pass


def env_flag(name, default=True):
    return os.getenv(name, 'true' if default else 'false').strip().lower() in ('1', 'true', 'yes', 'on')


KEEPALIVE_SECONDS = 300        # idle connections stay open (the SDK default of 5 s closed them between questions)
KEEPWARM_EVERY = 25            # while a session is active, touch the API so open connections are not dropped
KEEPWARM_ACTIVE_FOR = 30 * 60  # stop keeping warm after 30 min without real requests
_last_activity = [0.0]
_keepwarm_started = set()


def get_client(api_key):
    """Shared SDK client with a long-lived connection pool: every request after the first reuses an open,
    already-encrypted connection (no new TCP + TLS handshake per question). Retries are handled below."""
    with _clients_lock:
        client = _clients.get(api_key)
        if client is None:
            import anthropic, httpx2
            http_client = anthropic.DefaultHttpxClient(limits=httpx2.Limits(max_connections=50, max_keepalive_connections=20,
                                                                             keepalive_expiry=KEEPALIVE_SECONDS))
            client = anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=120.0, http_client=http_client)
            _clients[api_key] = client
        return client


def note_activity():
    _last_activity[0] = time.monotonic()


def start_keepwarm(api_key, connections=2, sleep=time.sleep):
    """Background thread: while sessions are active, keep `connections` connections to the API open and
    warm with a free GET /v1/models (no tokens), so the draft line and the answer, which run in parallel,
    both start on an open connection."""
    if not api_key or api_key in _keepwarm_started or provider() != 'claude': return False
    _keepwarm_started.add(api_key)

    def ping():
        try: get_client(api_key).models.list(limit=1)
        except Exception: pass

    def loop():
        while True:
            sleep(KEEPWARM_EVERY)
            if time.monotonic() - _last_activity[0] > KEEPWARM_ACTIVE_FOR: continue
            workers = [threading.Thread(target=ping, daemon=True) for _ in range(connections)]
            for w in workers: w.start()
            for w in workers: w.join(15)
    threading.Thread(target=loop, daemon=True, name='ClaudeKeepWarm').start()
    return True


def profile_text(context):
    """Stable, byte-identical candidate profile (sorted keys) so it can be prompt-cached."""
    profile = {k: (context or {}).get(k) for k in PROFILE_KEYS if (context or {}).get(k)}
    return json.dumps(profile, ensure_ascii=False, sort_keys=True) if profile else ''


def without_profile(context):
    return {k: v for k, v in (context or {}).items() if k not in PROFILE_KEYS}


def _cache_control():
    ttl = os.getenv('CLAUDE_CACHE_TTL', '1h').strip()
    return {'type': 'ephemeral', 'ttl': '1h'} if ttl == '1h' else {'type': 'ephemeral'}


def system_blocks(system, profile=''):
    blocks = [{'type': 'text', 'text': system}]
    if profile:
        blocks.append({'type': 'text', 'text': 'CANDIDATE PROFILE (grounded facts; use only these for resume/project claims):\n' + profile})
    blocks[-1]['cache_control'] = _cache_control()  # caches system + profile together
    return blocks


def build_params(model, system, messages, max_tokens, effort=None, json_schema=None, profile='', fast=False, thinking_off=False):
    """Request parameters; returns (params, use_beta_endpoint)."""
    params = {'model': model, 'max_tokens': max_tokens, 'system': system_blocks(system, profile), 'messages': messages}
    output_config = {}
    if effort: output_config['effort'] = effort
    if json_schema: output_config['format'] = {'type': 'json_schema', 'schema': json_schema}
    if output_config: params['output_config'] = output_config
    if thinking_off and model.startswith('claude-haiku-5'):
        params['thinking'] = {'type': 'disabled'}   # Haiku 5.5 allows this at effort high or below
    if fast and model in FAST_MODE_MODELS and env_flag('CLAUDE_FAST_MODE', True): params['speed'] = 'fast'
    use_beta = False
    if model in FALLBACK_MODELS and env_flag('CLAUDE_REFUSAL_FALLBACKS', True):
        params['fallbacks'] = 'default'; params['betas'] = [FALLBACK_BETA]; use_beta = True
    return params, use_beta


def _send(api_key, params, use_beta, stream, timeout):
    note_activity()
    client = get_client(api_key)
    api = client.beta.messages if use_beta else client.messages
    if not use_beta: params = {k: v for k, v in params.items() if k != 'betas'}
    return api.create(stream=stream, timeout=timeout, **params)


def _status(exc):
    return getattr(exc, 'status_code', None)


def _retry_after(exc, default):
    try: return min(4.0, float(exc.response.headers.get('retry-after')))
    except Exception: return default


def _with_retries(api_key, args, stream, timeout, attempts, sleep):
    import anthropic
    params, use_beta = build_params(**args)
    overload_model = os.getenv('CLAUDE_OVERLOAD_FALLBACK_MODEL', 'claude-sonnet-5-5')
    for attempt in range(1, attempts + 1):
        try:
            return _send(api_key, dict(params), use_beta, stream, timeout), params['model']
        except anthropic.APIStatusError as exc:
            code = _status(exc)
            if code not in TRANSIENT or attempt >= attempts:
                raise ClaudeError(f'Anthropic API error {code}: {str(exc)[:600]}', code if code and code < 500 else 502)
            if code == 429 and params.pop('speed', None):
                continue  # fast mode has its own rate limit: retry right away at standard speed
            if code in (503, 529) and attempt == attempts - 1 and overload_model and overload_model != params['model']:
                params, use_beta = build_params(**{**args, 'model': overload_model, 'fast': False})
            sleep(_retry_after(exc, 0.5 * attempt))
        except anthropic.APIConnectionError as exc:
            if attempt >= attempts: raise ClaudeError(f'Anthropic request failed: {exc}')
            sleep(0.5 * attempt)
    raise ClaudeError('Anthropic request failed')


def complete(api_key, model, system, messages, max_tokens=2000, effort=None, json_schema=None, profile='', fast=False,
             thinking_off=False, timeout=90, attempts=3, sleep=time.sleep):
    """Non-streaming request; returns the message as a plain dict plus a 'timing_ms' entry."""
    if provider() == 'groq':
        from listener_server import groq_client
        return groq_client.complete(model, system, messages, max_tokens=max_tokens, effort=effort, json_schema=json_schema,
                                    profile=profile, thinking_off=thinking_off, timeout=timeout, sleep=sleep)
    started = time.monotonic()
    args = dict(model=model, system=system, messages=messages, max_tokens=max_tokens, effort=effort,
                json_schema=json_schema, profile=profile, fast=fast, thinking_off=thinking_off)
    message, _model = _with_retries(api_key, args, False, timeout, attempts, sleep)
    data = message.to_dict() if hasattr(message, 'to_dict') else dict(message)
    data['timing_ms'] = int((time.monotonic() - started) * 1000)
    return data


def stream(api_key, model, system, messages, max_tokens=4000, effort=None, profile='', fast=False, thinking_off=False,
           timeout=90, attempts=3, stop_event=None, sleep=time.sleep):
    """Streaming request. Yields ('text', chunk), ('refusal', None) and finally ('meta', {...})."""
    if provider() == 'groq':
        from listener_server import groq_client
        yield from groq_client.stream(model, system, messages, max_tokens=max_tokens, effort=effort, profile=profile,
                                      thinking_off=thinking_off, timeout=timeout, stop_event=stop_event, sleep=sleep)
        return
    started = time.monotonic()
    args = dict(model=model, system=system, messages=messages, max_tokens=max_tokens, effort=effort,
                json_schema=None, profile=profile, fast=fast, thinking_off=thinking_off)
    events, used_model = _with_retries(api_key, args, True, timeout, attempts, sleep)
    first_ms = None; usage = {}; speed = None
    try:
        for event in events:
            if stop_event is not None and stop_event.is_set(): break
            etype = getattr(event, 'type', '')
            if etype == 'message_start':
                msg = event.message; usage.update(_usage_dict(getattr(msg, 'usage', None))); used_model = getattr(msg, 'model', used_model)
            elif etype == 'content_block_delta' and getattr(event.delta, 'type', '') == 'text_delta':
                if first_ms is None: first_ms = int((time.monotonic() - started) * 1000)
                yield 'text', event.delta.text
            elif etype == 'message_delta':
                usage.update({k: v for k, v in _usage_dict(getattr(event, 'usage', None)).items() if v is not None})
                if getattr(event.delta, 'stop_reason', None) == 'refusal': yield 'refusal', None
    finally:
        try: events.close()
        except Exception: pass
    speed = usage.get('speed')
    yield 'meta', {'model': used_model, 'first_token_ms': first_ms, 'total_ms': int((time.monotonic() - started) * 1000),
                   'usage': usage, 'speed': speed}


def warm(api_key, model, system, profile='', effort=None, fast=False, thinking_off=False):
    """Pre-write the cached prefix (max_tokens=0: no output billed). Must match real traffic settings;
    cannot be used for structured-output or streaming requests."""
    if provider() == 'groq': return {}
    params, use_beta = build_params(model, system, [{'role': 'user', 'content': 'warmup'}], 0, effort=effort,
                                    profile=profile, fast=fast, thinking_off=thinking_off)
    message = _send(api_key, params, use_beta, False, 30)
    return _usage_dict(getattr(message, 'usage', None))


def _usage_dict(usage):
    if usage is None: return {}
    if hasattr(usage, 'to_dict'): return usage.to_dict()
    return dict(usage) if isinstance(usage, dict) else {}


def text_of(message):
    if message.get('stop_reason') == 'refusal':
        details = message.get('stop_details') or {}
        raise RefusalError('The AI declined this request' + (f" ({details.get('category')})" if details.get('category') else ''), 422)
    return ''.join(b.get('text', '') for b in message.get('content', []) if b.get('type') == 'text').strip()


def json_of(message, tool_name=None):
    """Parse a structured reply (output_config.format); also accepts a legacy tool_use block."""
    if tool_name:
        for block in message.get('content', []):
            if block.get('type') == 'tool_use' and block.get('name') == tool_name: return block.get('input')
    if message.get('stop_reason') == 'max_tokens':
        raise ClaudeError('Model reply was cut off (max_tokens reached)')
    text = text_of(message)
    if text.startswith('```'): text = text.strip('`').split('\n', 1)[-1]
    try: return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find('{'), text.rfind('}')
        if start != -1 and end > start: return json.loads(text[start:end + 1])
        raise ClaudeError('Model returned invalid structured output')


def call_metrics(message, kind):
    """Small per-call record returned to the desktop for latency/cache reporting."""
    usage = message.get('usage') or {}
    return {'kind': kind, 'model': message.get('model'), 'total_ms': message.get('timing_ms'),
            'input_tokens': usage.get('input_tokens'), 'output_tokens': usage.get('output_tokens'),
            'cache_read_input_tokens': usage.get('cache_read_input_tokens'),
            'cache_creation_input_tokens': usage.get('cache_creation_input_tokens')}
