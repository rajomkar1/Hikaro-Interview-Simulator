"""Small retry helper for desktop -> server calls (internet drops, server restarts, overload).

Only transient failures are retried: connection errors, timeouts, HTTP 408/425/429/5xx/529.
Client errors such as 400/401/404 fail immediately so real problems are visible.
"""
import http.client, io, os, socket, ssl, threading, time, urllib.error, urllib.parse, urllib.request

TRANSIENT_HTTP = {408, 425, 429, 500, 502, 503, 504, 529}
DEFAULT_BACKOFF = (0.7, 1.5, 3.0, 5.0)


def is_transient(exc):
    if isinstance(exc, urllib.error.HTTPError): return exc.code in TRANSIENT_HTTP
    if isinstance(exc, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError)): return True
    return False


# ---------- persistent connections (remote server) ----------
# Requests to a remote AI server reuse open keep-alive connections: no new TCP + TLS handshake per
# question (often 0.1-0.3 s each over the internet). A server on this PC (127.0.0.1) needs no pooling.
_pool = {}
_pool_lock = threading.Lock()
LOOPBACK = {'127.0.0.1', 'localhost', '::1'}
POOL_PER_HOST = 6


def _use_pool(url):
    host = urllib.parse.urlsplit(url).hostname or ''
    if host in LOOPBACK or os.getenv('NET_POOL', 'true').lower() == 'false': return False
    return not (os.getenv('HTTPS_PROXY') or os.getenv('https_proxy') or os.getenv('HTTP_PROXY') or os.getenv('http_proxy'))


def _new_connection(scheme, host, port, timeout):
    if scheme == 'https':
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=ssl.create_default_context())
    return http.client.HTTPConnection(host, port, timeout=timeout)


class _PooledResponse:
    """Context manager around an http.client response; the connection goes back to the pool when the
    body was read completely, otherwise (e.g. a cancelled answer stream) it is closed."""
    def __init__(self, key, conn, resp): self.key, self.conn, self.resp = key, conn, resp
    def __enter__(self): return self.resp
    def __iter__(self): return iter(self.resp)
    def read(self, *a): return self.resp.read(*a)
    def __exit__(self, *exc):
        if self.resp.isclosed() and not self.resp.will_close and exc[0] is None:
            with _pool_lock:
                idle = _pool.setdefault(self.key, [])
                if len(idle) < POOL_PER_HOST: idle.append(self.conn); return False
        self.conn.close(); return False


def pooled_open(req, timeout):
    parts = urllib.parse.urlsplit(req.full_url)
    scheme, host = parts.scheme, parts.hostname
    port = parts.port or (443 if scheme == 'https' else 80)
    key = (scheme, host, port)
    path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
    headers = {k: v for k, v in req.header_items()}; headers['Connection'] = 'keep-alive'
    for fresh in (False, True):
        conn = None
        if not fresh:
            with _pool_lock:
                idle = _pool.get(key) or []
                conn = idle.pop() if idle else None
        reused = conn is not None
        if conn is None: conn = _new_connection(scheme, host, port, timeout)
        conn.timeout = timeout
        if conn.sock is not None: conn.sock.settimeout(timeout)
        try:
            conn.request(req.get_method(), path, body=req.data, headers=headers)
            resp = conn.getresponse()
        except (http.client.RemoteDisconnected, ConnectionError, BrokenPipeError, http.client.CannotSendRequest) as exc:
            conn.close()
            if reused: continue          # the server closed an idle connection: retry once on a new one
            raise urllib.error.URLError(exc)
        if resp.status >= 400:
            body = resp.read(); conn.close()
            raise urllib.error.HTTPError(req.full_url, resp.status, resp.reason, resp.headers, io.BytesIO(body))
        return _PooledResponse(key, conn, resp)
    raise urllib.error.URLError('connection failed')


def open_request(req, timeout):
    url = getattr(req, 'full_url', None)
    return pooled_open(req, timeout) if url and _use_pool(url) else urllib.request.urlopen(req, timeout=timeout)


def urlopen_retry(request_factory, timeout, attempts=3, backoff=DEFAULT_BACKOFF, on_retry=None, should_stop=None, sleep=time.sleep):
    """Open request_factory() with retries. Returns the open response (use as a context manager).

    request_factory builds a fresh urllib Request each attempt (bodies cannot be reused safely).
    on_retry(attempt, exc) is called before each wait, e.g. to show "Reconnecting…".
    should_stop() lets a cancelled operation give up early.
    """
    last = None
    for attempt in range(1, attempts + 1):
        if should_stop and should_stop(): raise RuntimeError('cancelled')
        try:
            return open_request(request_factory(), timeout)
        except Exception as exc:
            last = exc
            if attempt >= attempts or not is_transient(exc): raise
            if on_retry:
                try: on_retry(attempt, exc)
                except Exception: pass
            sleep(backoff[min(attempt - 1, len(backoff) - 1)])
    raise last


def describe_error(exc, label='Server'):
    if isinstance(exc, urllib.error.HTTPError):
        try: body = exc.read().decode(errors='replace')[:300]
        except Exception: body = ''
        return f'{label} HTTP {exc.code}: {body}'
    return f'{label} unavailable: {exc}'
