"""Desktop-side trainer service: fetch prepared context and upload completed session logs."""
import os,json,urllib.request,urllib.error,urllib.parse,pathlib
from dotenv import load_dotenv
load_dotenv()

class TrainerClient:
    def __init__(self,base_url=None):
        self.base=(base_url or os.getenv('TRAINER_API_URL','')).strip().rstrip('/')
        self.enabled=bool(self.base)
    def _json(self,path,timeout=20):
        req=urllib.request.Request(self.base+path,headers={'Accept':'application/json'})
        with urllib.request.urlopen(req,timeout=timeout) as r:return json.loads(r.read().decode('utf8'))
    def fetch_session(self,code):
        if not self.enabled:return None
        try:return self._json('/practice/session/'+urllib.parse.quote(code,safe=''),timeout=15)
        except urllib.error.HTTPError as e:
            detail=e.read().decode(errors='replace')
            raise RuntimeError(f'Trainer session validation failed ({e.code}): {detail}')
    def upload_log(self,code,gzip_data):
        """Upload gzip JSONL (bytes, or a path to a .gz file). Retries brief network drops."""
        if not self.enabled:return {'skipped':True,'reason':'TRAINER_API_URL not configured'}
        from answer.net import urlopen_retry
        data=gzip_data if isinstance(gzip_data,(bytes,bytearray)) else pathlib.Path(gzip_data).read_bytes()
        make=lambda:urllib.request.Request(self.base+'/practice/session/'+urllib.parse.quote(code,safe='')+'/log',data=bytes(data),headers={'Content-Type':'application/gzip'},method='POST')
        with urlopen_retry(make,timeout=60,attempts=4) as r:return json.loads(r.read().decode('utf8'))

    def _post_json(self,path,payload,timeout=20):
        req=urllib.request.Request(self.base+path,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'},method='POST')
        with urllib.request.urlopen(req,timeout=timeout) as r:return json.loads(r.read().decode('utf8'))
    def start_session(self,candidate_name='',role=''):
        """One button: the server creates the session (code stays internal) and attaches the profile."""
        return self._post_json('/practice/start',{'candidate_name':candidate_name,'role':role})
    def profile_status(self):
        return self._json('/practice/profile',timeout=10)
    def question_bank(self):
        return self._json('/practice/questions',timeout=30)
    def mock_turn(self,history,questions=(),total=8):
        return self._post_json('/practice/mock/turn',{'history':list(history),'questions':list(questions),'total':total},timeout=90)
    def tailor_resume(self,job_description=''):
        return self._post_json('/practice/tailor',{'job_description':job_description},timeout=240)
    def export_session(self,code,fmt='html'):
        req=urllib.request.Request(self.base+'/practice/session/'+urllib.parse.quote(code,safe='')+'/export?format='+fmt)
        with urllib.request.urlopen(req,timeout=60) as r:return r.read().decode('utf8')
    def save_profile(self,resume_path='',role='',job_description='',instructions='',github_repos='',document_paths=(),timeout=900,experience_level='Beginner'):
        """'Prepare me' upload (multipart). Preparation takes 1-4 minutes on the server."""
        import os,uuid
        boundary='practice'+uuid.uuid4().hex;body=bytearray()
        def field(name,value):
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode());body.extend(str(value).encode('utf8'));body.extend(b'\r\n')
        def file(name,path):
            body.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{os.path.basename(path)}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode())
            body.extend(pathlib.Path(path).read_bytes());body.extend(b'\r\n')
        for k,v in (('role',role),('job_description',job_description),('instructions',instructions),('github_repos',github_repos),('experience_level',experience_level)):field(k,v)
        if resume_path:file('resume',resume_path)
        for path in document_paths or ():file('documents',path)
        body.extend(f'--{boundary}--\r\n'.encode())
        req=urllib.request.Request(self.base+'/practice/profile',data=bytes(body),headers={'Content-Type':f'multipart/form-data; boundary={boundary}'},method='POST')
        try:
            with urllib.request.urlopen(req,timeout=timeout) as r:return json.loads(r.read().decode('utf8'))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f'Preparation failed ({e.code}): '+e.read().decode(errors='replace')[:400])

def flatten_prepared(remote):
    if not remote:return {}
    context=dict(remote.get('context') or {})
    profile=context.get('profile') or {}
    if isinstance(profile,dict):context.update(profile)
    context['prepared_questions']=context.get('prepared_questions') or []
    context['custom_vocab']=context.get('custom_vocab') or []
    context['repositories']=context.get('repositories') or []
    context['prepared_question_count']=context.get('prepared_question_count',len(context['prepared_questions']))
    context['trainer_session']={k:remote.get(k) for k in ('code','candidate_name','role','prepared')}
    return context
