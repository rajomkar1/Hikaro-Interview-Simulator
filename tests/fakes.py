"""Test doubles for the Anthropic SDK client used by listener_server/claude.py."""
import json, threading, time, types


def message(text='', model='claude-test', stop_reason='end_turn', usage=None, blocks=None):
    data = {'model': model, 'stop_reason': stop_reason, 'usage': usage or {'input_tokens': 10, 'output_tokens': 5},
            'content': blocks if blocks is not None else ([{'type': 'text', 'text': text}] if text else [])}
    return types.SimpleNamespace(to_dict=lambda: json.loads(json.dumps(data)), usage=types.SimpleNamespace(to_dict=lambda: data['usage']))


def json_message(obj, **kw):
    return message(json.dumps(obj), **kw)


class FakeStream:
    def __init__(self, chunks, model='claude-test', delay=0.0, stop_reason='end_turn', usage=None):
        self.chunks = chunks; self.model = model; self.delay = delay; self.stop_reason = stop_reason
        self.usage = usage or {'input_tokens': 100, 'cache_read_input_tokens': 90}; self.closed = False

    def __iter__(self):
        yield types.SimpleNamespace(type='message_start', message=types.SimpleNamespace(model=self.model, usage=types.SimpleNamespace(to_dict=lambda: dict(self.usage))))
        for chunk in self.chunks:
            if self.delay: time.sleep(self.delay)
            if self.closed: return
            yield types.SimpleNamespace(type='content_block_delta', delta=types.SimpleNamespace(type='text_delta', text=chunk))
        yield types.SimpleNamespace(type='message_delta', delta=types.SimpleNamespace(stop_reason=self.stop_reason), usage=types.SimpleNamespace(to_dict=lambda: {'output_tokens': 7}))

    def close(self): self.closed = True


class FakeClient:
    """responder(params, stream) -> message / FakeStream, or raises. Records every call's params."""
    def __init__(self, responder):
        self.responder = responder; self.calls = []; self._lock = threading.Lock()
        outer = self

        class _Messages:
            def __init__(self, beta): self.beta = beta
            def create(self, stream=False, timeout=None, **params):
                with outer._lock: outer.calls.append({'stream': stream, 'beta': self.beta, **params})
                return outer.responder(params, stream)
        self.messages = _Messages(False)
        self.beta = types.SimpleNamespace(messages=_Messages(True))


def api_status_error(cls_name, status):
    import anthropic
    cls = getattr(anthropic, cls_name)
    exc = cls.__new__(cls); Exception.__init__(exc, f'{status} error'); exc.status_code = status; exc.response = None
    return exc
