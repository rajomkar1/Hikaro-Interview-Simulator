"""Trainer site and session-code/log APIs. Admin endpoints require a trainer token."""
from fastapi import APIRouter, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from datetime import datetime, timezone, timedelta
import os, secrets, string, json, gzip, pathlib, zlib
from trainer import storage
from prep.service import prepare_candidate, extract_document, PrepError

router=APIRouter()
ROOT=pathlib.Path(__file__).resolve().parents[1]

def _admin(request):
    token=os.getenv('TRAINER_ADMIN_TOKEN','').strip()
    if not token:raise HTTPException(503,'TRAINER_ADMIN_TOKEN is not configured on server.')
    if not secrets.compare_digest((request.headers.get('authorization') or '').encode(),('Bearer '+token).encode()):raise HTTPException(401,'Trainer authorization required.')

def _code():
    alphabet='ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
    return '-'.join(''.join(secrets.choice(alphabet) for _ in range(4)) for _ in range(2))

class CreateSession(BaseModel):
    candidate_name:str=''
    role:str=''
    expiry_hours:int=Field(default=72,ge=1,le=720)

@router.get('/trainer',response_class=HTMLResponse)
def trainer_home():
    return (ROOT/'static'/'trainer.html').read_text(encoding='utf8')

@router.get('/trainer/api/health')
def trainer_health():
    return {'ok':True,'step':7,'storage':'encrypted-at-rest'}

@router.post('/trainer/api/sessions')
def create_session(payload:CreateSession,request:Request):
    _admin(request)
    code=_code()
    now=datetime.now(timezone.utc)
    storage.create_session(code,payload.candidate_name.strip(),payload.role.strip(),now.isoformat(),(now+timedelta(hours=payload.expiry_hours)).isoformat())
    return {'code':code,'candidate_name':payload.candidate_name,'role':payload.role,'created_at':now.isoformat(),'expires_at':(now+timedelta(hours=payload.expiry_hours)).isoformat()}

@router.post('/trainer/api/sessions/{code}/prepare')
async def prepare_session(code:str,request:Request,resume:UploadFile|None=File(None),role:str=Form(''),job_description:str=Form(''),background:str=Form(''),github_repos:str=Form('')):
    _admin(request)
    row=storage.get_session(code)
    if not row:raise HTTPException(404,'Unknown session code.')
    resume_text=''
    if resume:
        data=await resume.read(12*1024*1024+1)
        if len(data)>12*1024*1024:raise HTTPException(413,'Resume file is too large (12 MB maximum).')
        try:resume_text=extract_document(resume.filename or '',data)
        except PrepError as e:raise HTTPException(400,str(e))
    repos=[x.strip() for x in github_repos.splitlines() if x.strip()]
    if len(repos)>15:raise HTTPException(400,'Maximum 15 repository links per preparation.')
    role=role or row['role'] or ''
    # Preparation takes minutes; run it in a worker thread so live sessions keep working.
    try:profile=await run_in_threadpool(prepare_candidate,role,job_description,resume_text,background,repos)
    except PrepError as e:raise HTTPException(502,str(e))
    summary=profile.get('summary','')
    storage.save_prep(code,profile,summary,role=role)
    return {'code':code,'prepared_question_count':profile.get('prepared_question_count',0),'repository_count':len(profile.get('repositories',[])),'repository_errors':profile.get('repository_errors',[]),'summary':summary,'custom_vocab_count':len(profile.get('custom_vocab',[]))}

@router.get('/trainer/api/sessions')
def list_sessions(request:Request):
    _admin(request)
    return storage.list_sessions()

@router.get('/trainer/api/logs/{code}')
def get_log(code:str,request:Request):
    _admin(request)
    row=storage.get_session(code)
    if not row:raise HTTPException(404,'Unknown session code.')
    try:events=storage.read_log_events(code)
    except Exception:raise HTTPException(500,'Stored session log could not be decrypted or read.')
    return {'session':{k:row[k] for k in ('code','candidate_name','role','created_at','status','log_uploaded_at','log_event_count')},'events':events,
            'notes':storage.load_notes(code)}

@router.get('/trainer/api/prep/{code}')
def get_prep(code:str,request:Request):
    _admin(request)
    profile=storage.load_prep(code)
    if profile is None:raise HTTPException(404,'Preparation data not found.')
    return profile

@router.get('/practice/session/{code}')
def practice_session(code:str):
    row=storage.get_session(code)
    if not row:raise HTTPException(404,'Session code is not recognized.')
    if row['status']!='active':raise HTTPException(410,'This session code is no longer active.')
    if row['expires_at']:
        try:
            if datetime.fromisoformat(row['expires_at'])<datetime.now(timezone.utc):raise HTTPException(410,'Session code has expired.')
        except ValueError:pass
    profile=storage.load_prep(code) or {}
    return {'code':code,'candidate_name':row['candidate_name'],'role':row['role'],'prepared':bool(profile),'context':profile}

MAX_LOG_PLAIN=300*1024*1024
def _count_gzip_lines(raw):
    """Count JSONL events while decompressing in chunks, refusing gzip bombs."""
    d=zlib.decompressobj(16+zlib.MAX_WBITS);total=0;count=0;tail=b'';buf=raw
    while True:
        chunk=d.decompress(buf,1024*1024);buf=d.unconsumed_tail
        total+=len(chunk)
        if total>MAX_LOG_PLAIN:raise HTTPException(413,'Session log is too large when decompressed.')
        lines=(tail+chunk).split(b'\n');tail=lines.pop()
        count+=sum(1 for l in lines if l.strip())
        if count>250000:raise HTTPException(413,'Too many log events.')
        if d.eof:break
        if not buf and not chunk:raise ValueError('truncated gzip')
    if tail.strip():count+=1
    return count

@router.post('/practice/session/{code}/log')
async def upload_log(code:str,request:Request):
    row=storage.get_session(code)
    if not row:raise HTTPException(404,'Session code is not recognized.')
    if row['status']!='active':raise HTTPException(410,'Session code is not active.')
    raw=await request.body()
    if len(raw)>30*1024*1024:raise HTTPException(413,'Session log exceeds 30 MB.')
    if raw[:2]!=b'\x1f\x8b':raise HTTPException(400,'Expected gzip-compressed JSONL log.')
    try:count=_count_gzip_lines(raw)
    except HTTPException:raise
    except Exception:raise HTTPException(400,'Invalid gzip session log.')
    storage.save_log(code,raw,count)
    # AI notes for the trainer and student (summary only, no scores), generated in the background.
    if os.getenv('SESSION_NOTES','true').lower()!='false':
        try:
            from listener_server.practice_extras import generate_notes_in_background
            generate_notes_in_background(code)
        except Exception:pass
    with storage.connect() as db:db.execute("UPDATE sessions SET status='completed' WHERE code=?",(code,))
    return {'ok':True,'stored_events':count,'encrypted_at_rest':True}

@router.post('/trainer/api/sessions/{code}/deactivate')
def deactivate(code:str,request:Request):
    _admin(request)
    with storage.connect() as db:db.execute("UPDATE sessions SET status='inactive' WHERE code=?",(code,))
    return {'ok':True}


# ---------- one-button practice sessions and the student profile ----------
def _self_service(request):
    """Students start sessions and prepare their profile without the trainer token, from this PC
    (or from anywhere when PRACTICE_SELF_SERVICE=true on a shared server)."""
    host = (request.client.host if request.client else '') or ''
    if host in ('127.0.0.1', '::1', 'localhost', 'testclient') or os.getenv('PRACTICE_SELF_SERVICE', 'false').lower() == 'true': return
    _admin(request)


class StartPractice(BaseModel):
    candidate_name: str = ''
    role: str = ''


@router.post('/practice/start')
def practice_start(payload: StartPractice, request: Request):
    """One button: create a session (the code stays internal) and attach the prepared profile."""
    _self_service(request)
    profile, _ = storage.load_profile()
    role = payload.role or ((profile or {}).get('profile') or {}).get('role', '') or 'Practice'
    code = _code(); now = datetime.now(timezone.utc)
    storage.create_session(code, payload.candidate_name.strip() or 'Student', role, now.isoformat(), (now + timedelta(hours=24)).isoformat())
    if profile: storage.save_prep(code, profile, profile.get('summary', ''), role=role)
    return {'code': code, 'prepared': bool(profile)}


@router.get('/practice/profile')
def practice_profile_status(request: Request):
    _self_service(request)
    profile, updated = storage.load_profile()
    if not profile: return {'prepared': False}
    return {'prepared': True, 'updated_at': updated, 'summary': profile.get('summary', ''), 'role': (profile.get('profile') or {}).get('role', ''),
            'prepared_question_count': profile.get('prepared_question_count', 0), 'repository_count': len(profile.get('repositories') or []),
            'documents': [d.get('name') for d in profile.get('documents') or []], 'has_resume': bool(profile.get('resume_text')),
            'experience_level': profile.get('experience_level', ''), 'has_tailored_resume': bool(profile.get('tailored_resume'))}


@router.post('/practice/profile')
async def practice_profile(request: Request, resume: UploadFile | None = File(None), role: str = Form(''), job_description: str = Form(''),
                           instructions: str = Form(''), github_repos: str = Form(''), documents: list[UploadFile] | None = File(None),
                           experience_level: str = Form('Beginner')):
    """'Prepare me': resume + JD + instructions + GitHub + documents -> project notes, ~100 ready answers,
    vocabulary (our preparation), plus raw texts for document search. Saved once; used by every session."""
    _self_service(request)
    resume_text = ''
    if resume is not None and resume.filename:
        data = await resume.read(12 * 1024 * 1024 + 1)
        if len(data) > 12 * 1024 * 1024: raise HTTPException(413, 'Resume file is too large (12 MB maximum).')
        try: resume_text = extract_document(resume.filename or '', data)
        except PrepError as e: raise HTTPException(400, str(e))
    docs = []
    for f in documents or []:
        if not f.filename: continue
        data = await f.read(20 * 1024 * 1024 + 1)
        if len(data) > 20 * 1024 * 1024: raise HTTPException(413, f'{f.filename} is larger than 20 MB.')
        try: docs.append({'name': f.filename, 'text': extract_document(f.filename, data)[:300_000]})
        except PrepError as e: raise HTTPException(400, f'{f.filename}: {e}')
    repos = [x.strip() for x in github_repos.splitlines() if x.strip()]
    if len(repos) > 15: raise HTTPException(400, 'Maximum 15 repository links.')
    background = instructions + ('\n\nPREP DOCUMENT EXCERPTS:\n' + '\n\n'.join(d['name'] + ':\n' + d['text'][:3000] for d in docs) if docs else '')
    try: profile = await run_in_threadpool(prepare_candidate, role, job_description, resume_text, background, repos)
    except PrepError as e: raise HTTPException(502, str(e))
    profile['resume_text'] = resume_text[:8000]; profile['instructions'] = instructions[:20000]; profile['documents'] = docs
    profile['experience_level'] = experience_level or 'Beginner'
    profile.setdefault('profile', {})['experience_level'] = profile['experience_level']
    storage.save_profile(profile, profile.get('summary', ''))
    return {'prepared': True, 'prepared_question_count': profile.get('prepared_question_count', 0), 'repository_count': len(profile.get('repositories', [])),
            'repository_errors': profile.get('repository_errors', []), 'documents': [d['name'] for d in docs], 'summary': profile.get('summary', '')}
