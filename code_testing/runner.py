"""Background local code checks. Runs in a temporary directory with a timeout.
This is a practical test runner, not a security-grade sandbox; only run generated practice code.
"""
import json, os, subprocess, tempfile, time

def python_executable():
    """Interpreter for background checks. In the packaged .exe sys.executable is the app itself,
    so use PRACTICE_PYTHON or a Python found on PATH instead."""
    import shutil, sys
    configured=os.getenv('PRACTICE_PYTHON','').strip()
    if configured:return configured
    if not getattr(sys,'frozen',False):return sys.executable
    for name in ('python','python3','py'):
        found=shutil.which(name)
        if found:return found
    return None

def _text(value):
    if value is None:return ''
    return value.decode('utf8',errors='replace') if isinstance(value,bytes) else str(value)

class BackgroundCodeRunner:
    def __init__(self,timeout=5): self.timeout=timeout
    def run(self,code,language,tests=None):
        language=(language or '').lower(); tests=[t for t in (tests or []) if isinstance(t,dict) and (t.get('query') or '').strip()]
        if language=='python':return self._python(code,tests)
        if language=='sql':return self._sql(code,tests)
        return {'ok':False,'supported':False,'language':language,'message':'Automatic background execution supports Python and SQL only. Excel is reviewed by Coach without execution.'}
    def _python(self,code,tests):
        start=time.monotonic()
        interpreter=python_executable()
        if not interpreter:
            return {'ok':False,'supported':False,'language':'python','message':'Background Python check needs Python installed (or set PRACTICE_PYTHON).'}
        with tempfile.TemporaryDirectory(prefix='practice_code_') as td:
            with open(os.path.join(td,'solution.py'),'w',encoding='utf8') as f:f.write(code)
            with open(os.path.join(td,'tests.json'),'w',encoding='utf8') as f:json.dump(tests,f)
            with open(os.path.join(td,'harness.py'),'w',encoding='utf8') as f:f.write(HARNESS)
            env={'PATH':os.environ.get('PATH',''),'PYTHONIOENCODING':'utf-8','PYTHONUTF8':'1','TEMP':td,'TMP':td,'TMPDIR':td}
            # Windows needs SYSTEMROOT (crypto/random init) and related variables to start Python.
            for name in ('SYSTEMROOT','SystemRoot','WINDIR','COMSPEC','PATHEXT','SYSTEMDRIVE'):
                if os.environ.get(name):env[name]=os.environ[name]
            flags=getattr(subprocess,'CREATE_NO_WINDOW',0)  # no console window pops up on Windows
            try:
                p=subprocess.run([interpreter,'-I','harness.py'],cwd=td,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',
                                 timeout=self.timeout,creationflags=flags,stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired as e:
                return {'ok':False,'supported':True,'language':'python','message':f'Execution timed out after {self.timeout} s (infinite loop or too slow).',
                        'stdout':_text(e.stdout)[-2000:],'stderr':_text(e.stderr)[-2000:],'duration_ms':int((time.monotonic()-start)*1000)}
        stdout,results=_split_results(p.stdout)
        result={'supported':True,'language':'python','returncode':p.returncode,'stdout':stdout[-4000:],'stderr':p.stderr[-4000:],
                'duration_ms':int((time.monotonic()-start)*1000),'tests':results}
        if results is None:
            result['ok']=False; result['tests']=[]; result['message']='Code failed to load: '+(p.stderr.strip().splitlines() or ['error'])[-1]
        elif results:
            passed=sum(1 for r in results if r.get('passed'))
            result['ok']=passed==len(results); result['passed']=passed; result['total']=len(results)
            result['message']=f'All {passed} tests passed.' if result['ok'] else f'{passed}/{len(results)} tests passed.'
        else:
            result['ok']=p.returncode==0; result['message']='Code ran (no test cases given).' if result['ok'] else 'Python execution failed.'
        return result
    def _sql(self,code,tests):
        import ast, sqlite3
        db=sqlite3.connect(':memory:'); start=time.monotonic()
        try:
            # executescript parses statements properly (semicolons inside strings/triggers are fine).
            db.executescript(code)
            outputs=[];results=[]
            for test in tests:
                query=test.get('query')
                rows=db.execute(query).fetchmany(50)
                outputs.append({'query':query,'rows':rows})
                expected=(test.get('expected') or '').strip()
                record={'call':query,'got':repr(rows[:10]),'expected':expected}
                if expected:
                    try:record['passed']=[list(r) for r in rows]==[list(r) if isinstance(r,(list,tuple)) else [r] for r in ast.literal_eval(expected)]
                    except Exception as exc:record['passed']=False;record['error']=f'bad expected value: {exc}'
                else:record['passed']=True
                results.append(record)
            passed=sum(1 for r in results if r['passed'])
            ok=passed==len(results)
            message=('All %d tests passed.'%passed if ok else '%d/%d tests passed.'%(passed,len(results))) if results else 'SQL executed successfully in an isolated in-memory SQLite database.'
            return {'ok':ok,'supported':True,'language':'sql','message':message,'outputs':outputs,'tests':results,'passed':passed,'total':len(results),
                    'duration_ms':int((time.monotonic()-start)*1000)}
        except Exception as e:return {'ok':False,'supported':True,'language':'sql','message':str(e),'tests':[],'duration_ms':int((time.monotonic()-start)*1000)}
        finally:db.close()


MARKER='@@PRACTICE_TESTS@@'
# Loads the solution as a module (so `if __name__ == "__main__":` / input() blocks do not run or hang),
# then evaluates each test call and compares it with the expected value.
HARNESS=r'''
import json, sys, traceback
ns = {'__name__': 'solution'}
try:
    exec(compile(open('solution.py', encoding='utf8').read(), 'solution.py', 'exec'), ns)
except BaseException:
    traceback.print_exc(); sys.exit(1)
results = []
for t in json.load(open('tests.json', encoding='utf8')):
    r = {'call': t.get('query', ''), 'expected': t.get('expected', '')}
    try:
        got = eval(t['query'], ns); r['got'] = repr(got)[:300]
        exp = (t.get('expected') or '').strip()
        r['passed'] = (got == eval(exp, ns)) if exp else True
    except BaseException as e:
        r['passed'] = False; r['error'] = (type(e).__name__ + ': ' + str(e))[:300]
    results.append(r)
print('\n' + 'MARKER_PLACEHOLDER' + json.dumps(results))
'''.replace('MARKER_PLACEHOLDER',MARKER)


def _split_results(stdout):
    """Separate the candidate's own printed output from the harness result line."""
    if MARKER not in (stdout or ''):return stdout or '',None
    before,_,after=stdout.rpartition(MARKER)
    try:return before.rstrip(),json.loads(after.strip().splitlines()[0])
    except Exception:return before.rstrip(),None
