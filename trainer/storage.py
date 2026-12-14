"""Encrypted-at-rest SQLite storage for trainer sessions, prep profiles, and logs."""
import os, sqlite3, json, gzip, io, base64, pathlib
from cryptography.fernet import Fernet, InvalidToken

ROOT = pathlib.Path(__file__).resolve().parents[1]
DB_PATH = os.getenv('TRAINER_DB_PATH', str(ROOT / 'trainer' / 'trainer.sqlite3'))
KEY_PATH = os.getenv('TRAINER_ENCRYPTION_KEY_FILE', str(ROOT / 'trainer' / 'storage.key'))

def _fernet():
    key = os.getenv('TRAINER_ENCRYPTION_KEY', '').strip()
    if not key:
        os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
        if not os.path.exists(KEY_PATH):
            key = Fernet.generate_key().decode()
            with open(KEY_PATH, 'w', encoding='utf8') as f: f.write(key)
            try: os.chmod(KEY_PATH, 0o600)
            except OSError: pass
        else:
            key = open(KEY_PATH, encoding='utf8').read().strip()
    return Fernet(key.encode())

_F = None
def encrypt_bytes(data: bytes) -> bytes:
    global _F
    if _F is None: _F = _fernet()
    return _F.encrypt(data)
def decrypt_bytes(data: bytes) -> bytes:
    global _F
    if _F is None: _F = _fernet()
    return _F.decrypt(data)

def _enc_text(value):
    if value is None:return None
    return 'enc:'+encrypt_bytes(str(value).encode()).decode('ascii')
def _dec_text(value):
    if not value:return value
    if not str(value).startswith('enc:'):return value
    try:return decrypt_bytes(str(value)[4:].encode('ascii')).decode('utf8')
    except Exception:return '[encrypted value unavailable]'

class ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:return super().__exit__(exc_type,exc,tb)
        finally:self.close()

def connect():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    db = sqlite3.connect(DB_PATH, factory=ClosingConnection)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    db.executescript('''
    CREATE TABLE IF NOT EXISTS sessions(
      code TEXT PRIMARY KEY, candidate_name TEXT, role TEXT, created_at TEXT NOT NULL,
      expires_at TEXT, status TEXT NOT NULL DEFAULT 'active', prepared_at TEXT,
      prep_blob BLOB, prep_summary TEXT, log_blob BLOB, log_uploaded_at TEXT,
      log_event_count INTEGER DEFAULT 0, source_filename TEXT
    );
    ''')
    db.execute('CREATE TABLE IF NOT EXISTS profiles(id TEXT PRIMARY KEY, blob BLOB, summary TEXT, updated_at TEXT)')
    if 'notes' not in [r[1] for r in db.execute('PRAGMA table_info(sessions)')]:
        db.execute('ALTER TABLE sessions ADD COLUMN notes TEXT')
    db.commit()
    return db

def create_session(code, candidate_name='', role='', created_at='', expires_at=None):
    with connect() as db:
        db.execute('INSERT INTO sessions(code,candidate_name,role,created_at,expires_at,status) VALUES(?,?,?,?,?,?)',
                   (code,_enc_text(candidate_name),_enc_text(role),created_at,expires_at,'active'))

def get_session(code):
    with connect() as db: row=db.execute('SELECT * FROM sessions WHERE code=?',(code,)).fetchone()
    if not row:return None
    data=dict(row);data['candidate_name']=_dec_text(data.get('candidate_name'));data['role']=_dec_text(data.get('role'));data['prep_summary']=_dec_text(data.get('prep_summary'))
    return data

def save_prep(code, profile, summary='', role=None):
    blob=encrypt_bytes(json.dumps(profile,ensure_ascii=False).encode())
    with connect() as db: db.execute('UPDATE sessions SET prep_blob=?,prep_summary=?,prepared_at=datetime(\'now\'),role=COALESCE(NULLIF(?,\'\'),role) WHERE code=?',(blob,_enc_text(summary),_enc_text(role or '') if role else '',code))

def load_prep(code):
    row=get_session(code)
    if not row or not row['prep_blob']: return None
    try:return json.loads(decrypt_bytes(row['prep_blob']).decode())
    except (InvalidToken,ValueError):return None

def save_log(code, compressed, event_count):
    # Uploaded log is stored encrypted. The gzip is not unpacked until viewing.
    blob=encrypt_bytes(compressed)
    with connect() as db: db.execute('UPDATE sessions SET log_blob=?,log_uploaded_at=datetime(\'now\'),log_event_count=? WHERE code=?',(blob,event_count,code))

def read_log_events(code):
    row=get_session(code)
    if not row or not row['log_blob']:return []
    raw=decrypt_bytes(row['log_blob'])
    if raw[:2]==b'\x1f\x8b':raw=gzip.decompress(raw)
    events=[]
    for line in raw.decode('utf8',errors='replace').splitlines():
        try:events.append(json.loads(line))
        except json.JSONDecodeError:continue
    return events

def list_sessions():
    with connect() as db:rows=[dict(r) for r in db.execute('SELECT code,candidate_name,role,created_at,expires_at,status,prepared_at,prep_summary,log_uploaded_at,log_event_count FROM sessions ORDER BY created_at DESC')]
    for r in rows:r['candidate_name']=_dec_text(r.get('candidate_name'));r['role']=_dec_text(r.get('role'));r['prep_summary']=_dec_text(r.get('prep_summary'))
    return rows


# ---------- student profile ("Prepare me"): prepared once, attached to every new practice session ----------
def save_profile(profile, summary='', profile_id='default'):
    blob = encrypt_bytes(json.dumps(profile, ensure_ascii=False).encode())
    with connect() as db:
        db.execute("INSERT INTO profiles(id,blob,summary,updated_at) VALUES(?,?,?,datetime('now')) "
                   "ON CONFLICT(id) DO UPDATE SET blob=excluded.blob, summary=excluded.summary, updated_at=excluded.updated_at",
                   (profile_id, blob, _enc_text(summary)))


def load_profile(profile_id='default'):
    with connect() as db: row = db.execute('SELECT * FROM profiles WHERE id=?', (profile_id,)).fetchone()
    if not row or not row['blob']: return None, None
    try: return json.loads(decrypt_bytes(row['blob']).decode()), row['updated_at']
    except (InvalidToken, ValueError): return None, None


def save_notes(code, notes):
    with connect() as db: db.execute('UPDATE sessions SET notes=? WHERE code=?', (_enc_text(notes), code))


def load_notes(code):
    with connect() as db: row = db.execute('SELECT notes FROM sessions WHERE code=?', (code,)).fetchone()
    return _dec_text(row['notes']) if row and row['notes'] else ''


def sessions_with_logs():
    with connect() as db: return [r['code'] for r in db.execute("SELECT code FROM sessions WHERE log_blob IS NOT NULL ORDER BY created_at")]
