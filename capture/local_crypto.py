"""Local at-rest encryption for session logs on the student PC.

* Fernet (AES-128-CBC + HMAC) from the `cryptography` package.
* The key file (<sessions>/.log.key) is protected with Windows DPAPI, so only the same Windows
  user account on the same PC can decrypt it. On other systems the key file is stored plainly
  with restrictive permissions (development only).
* Disable with LOCAL_LOG_ENCRYPTION=false (logs are then plain gzip JSONL as before).
"""
import base64, ctypes, os, sys

KEY_FILE = '.log.key'


def encryption_enabled():
    return os.getenv('LOCAL_LOG_ENCRYPTION', 'true').strip().lower() not in ('0', 'false', 'no', 'off')


# ---------- Windows DPAPI ----------
if sys.platform == 'win32':
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    def _dpapi(data, protect):
        crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))); blob_out = _Blob()
        fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        if not fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):  # UI_FORBIDDEN
            raise OSError('DPAPI call failed')
        try: return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally: kernel32.LocalFree(blob_out.pbData)
else:
    _dpapi = None


def _wrap_key(key):
    if _dpapi: return b'dpapi:' + base64.b64encode(_dpapi(key, True))
    return b'plain:' + key


def _unwrap_key(stored):
    kind, _, value = stored.strip().partition(b':')
    if kind == b'dpapi':
        if not _dpapi: raise RuntimeError('This log key is protected by Windows DPAPI; open it on the same Windows account.')
        return _dpapi(base64.b64decode(value), False)
    if kind == b'plain': return value
    raise RuntimeError('Unrecognised log key file')


def load_or_create_key(directory):
    from cryptography.fernet import Fernet
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, KEY_FILE)
    if os.path.exists(path):
        with open(path, 'rb') as f: return Fernet(_unwrap_key(f.read()))
    key = Fernet.generate_key()
    with open(path, 'wb') as f: f.write(_wrap_key(key))
    try: os.chmod(path, 0o600)
    except OSError: pass
    return Fernet(key)
