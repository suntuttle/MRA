"""MRA integration acceptance tests using real product binaries in isolated folders."""
import argparse,ctypes,hashlib,json,os,shutil,subprocess,sys,tempfile,time
from pathlib import Path
from multiprocessing.connection import Client
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from morning.runtime import VERSION
from morning.update_integration import pipe_name

RESULTS=[]
def passed(name):
    RESULTS.append(name);print('PASS:',name,flush=True)

def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def cli(exe,config,*args,wait=True,env=None):
    cmd=[str(exe),*args,'--config',str(config)]
    p=subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    if not wait:return p
    out,err=p.communicate(timeout=180)
    return p.returncode,out.decode('utf-8',errors='replace'),err.decode('utf-8',errors='replace')

def fixture(root):
    product=ROOT/f'staging/product-{VERSION}/MRA'
    shutil.copytree(product,root/'MRA')
    home=root/'home';home.mkdir()
    (home/'private-data.txt').write_text('preserve local credentials and records')
    app=root/'MRA/App';(app/'data').mkdir();(app/'data/local.txt').write_text('keep app data')
    config=root/'MRA/Updater/updater.config.json'
    exe=config.parent/'universal-updater.exe'
    env={**os.environ,'MORNING_ROUTINE_HOME':str(home),'PYINSTALLER_RESET_ENVIRONMENT':'1'}
    return app,config,exe,home,env

def send(app,message):
    with Client(pipe_name(app),family='AF_PIPE',authkey=None) as c:
        c.send_bytes(message.encode());assert c.recv_bytes(64)==b'accepted'


def close_gui(supervisor,app):
    import psutil
    user=ctypes.windll.user32
    from ctypes import wintypes
    callback_type=ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    children=psutil.Process(supervisor.pid).children(recursive=True)
    ids={p.pid for p in children if p.name().lower()=='mra.exe'}
    @callback_type
    def cb(hwnd,lparam):
        pid=wintypes.DWORD();user.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if pid.value in ids and user.IsWindowVisible(hwnd):user.PostMessageW(hwnd,0x10,0,0)
        return True
    user.EnumWindows(cb,0)
    out,err=supervisor.communicate(timeout=90)
    assert supervisor.returncode==0,(out[-1000:],err[-1000:])


def live_gui_test():
    with tempfile.TemporaryDirectory(prefix='mra-gui-acceptance-') as directory:
        app,config,exe,home,env=fixture(Path(directory))
        code,out,err=cli(exe,config,'validate',env=env);assert code==0,(out,err)
        passed('Official EXE validates real product config / separate install roots')
        p=cli(exe,config,'run',wait=False,env=env)
        try:
            deadline=time.monotonic()+90
            while True:
                try:send(app,'activate');break
                except OSError:
                    if time.monotonic()>deadline or p.poll() is not None:raise
                    time.sleep(1)
            passed('Actual packaged MRA GUI starts under official supervisor; IPC activation works')
            launcher=config.parent/'MRA-Launcher.exe'
            r=subprocess.run([str(launcher)],capture_output=True,env=env,timeout=20)
            assert r.returncode==0
            passed('Actual Windows launcher activates existing GUI without duplicate process')
            r=subprocess.run([str(app/'MRA.exe')],capture_output=True,env=env,timeout=30)
            assert r.returncode==0
            time.sleep(2)
            assert p.poll() is None
            passed('Direct raw App EXE relays through the managed launcher')
            code,out,err=cli(exe,config,'run',env=env);assert code==1,(out,err)
            passed('Duplicate official run is blocked while actual MRA is alive')
            code,out,err=cli(exe,config,'update',env=env);assert code==1,(out,err)
            assert 'lock' in (out+err).lower() or 'running' in (out+err).lower()
            passed('Update is blocked by the common lock while actual MRA is alive')
            # Fresh test account has no sheet IDs or credentials, so scheduled processing
            # must fail validation before any external sheet operation.
            scheduled=subprocess.run([str(launcher),'--scheduled'],capture_output=True,env=env,timeout=20)
            assert scheduled.returncode==0
            deadline=time.monotonic()+90
            while True:
                try:request=json.loads((home/'scheduled-request.json').read_text())
                except (OSError,ValueError):request={}
                if request.get('status')=='completed':break
                if time.monotonic()>deadline:raise RuntimeError('Scheduled IPC did not complete')
                time.sleep(1)
            assert request['exit_code']!=0
            passed('Scheduled IPC reaches existing supervised GUI and worker; missing config fails safely')
            close_gui(p,app)
            passed('Graceful GUI exit releases supervisor lock after child completion')
        finally:
            if p.poll() is None:
                import psutil
                for child in reversed(psutil.Process(p.pid).children(recursive=True)):child.kill()
                p.kill();p.communicate()
        assert (home/'private-data.txt').read_text()=='preserve local credentials and records'


def engine_tests(upstream):
    sys.path.insert(0,str(upstream))
    from universal_updater.config import load
    from universal_updater.engine import Engine,verify_manifest
    from universal_updater.safety import UpdateError
    assets=ROOT/f'release-assets/{VERSION}'
    raw=(assets/'update-manifest.json').read_bytes();sig=(assets/'update-manifest.json.sig').read_bytes()
    def fetch(name):return (assets/name).read_bytes()
    with tempfile.TemporaryDirectory(prefix='mra-install-acceptance-') as directory:
        app,config,exe,home,env=fixture(Path(directory));c=load(config);engine=Engine(c)
        m=verify_manifest(raw,sig,c)
        changed=json.loads(raw);changed["sequence"]+=1
        bad=json.dumps(changed).encode()
        try:verify_manifest(bad,sig,c)
        except UpdateError:pass
        else:raise AssertionError('Tampered signature accepted')
        passed('Actual MRA manifest signature validates and tampered manifest is rejected')
        before=sha(app/'MRA.exe')
        try:
            with engine.locked():engine.apply(m,lambda name:fetch(name)+b'corrupt',None)
        except UpdateError:pass
        else:raise AssertionError('Tampered archive accepted')
        assert sha(app/'MRA.exe')==before
        passed('Corrupted MRA ZIP rejected before installed files change')
        with engine.locked():assert engine.apply(m,fetch,'docs')
        assert sha(app/'MRA.exe')==before
        assert set(engine.saved()['components'])=={'docs'}
        passed('docs-only update changes only independent help component')
        with engine.locked():assert engine.apply(m,fetch,None)
        assert set(engine.saved()['components'])=={'app','docs'}
        assert (app/'data/local.txt').read_text()=='keep app data'
        assert (home/'private-data.txt').read_text()=='preserve local credentials and records'
        passed('Full real MRA release installs and preserves app data / external user data')
        with engine.locked():engine.restore()
        assert sha(app/'MRA.exe')==before
        passed('Explicit rollback restores actual previous MRA files')
    # Fresh install fault injection uses actual signed manifest and actual MRA binary.
    with tempfile.TemporaryDirectory(prefix='mra-rollback-acceptance-') as directory:
        app,config,exe,home,env=fixture(Path(directory));c=load(config);engine=Engine(c)
        m=verify_manifest(raw,sig,c)
        (app/'version.json').write_text('{"version":"before"}')
        old=(app/'version.json').read_bytes();real_replace=os.replace;failed=[False]
        def once(source,target):
            if Path(target)==app/'docs/USER_GUIDE.md' and not failed[0]:
                failed[0]=True;raise PermissionError(13,'injected replacement denial')
            return real_replace(source,target)
        try:
            with engine.locked(),patch('universal_updater.engine.os.replace',side_effect=once):engine.apply(m,fetch,None)
        except PermissionError:pass
        else:raise AssertionError('Fault injection missed')
        assert (app/'version.json').read_bytes()==old
        assert json.loads(engine.journal.read_text())['status']=='rolled-back'
        passed('Replacement failure automatically rolls back real MRA installation')
        # Simulate an interrupted installing journal by stopping restoration as well.
        failed[0]=False
        try:
            with engine.locked(),patch('universal_updater.engine.os.replace',side_effect=once),patch.object(engine,'restore',side_effect=OSError('simulated termination before recovery')):
                engine.apply(m,fetch,None)
        except OSError:pass
        assert json.loads(engine.journal.read_text())['status']=='installing'
        with engine.locked():engine.recover()
        assert (app/'version.json').read_bytes()==old
        assert json.loads(engine.journal.read_text())['status']=='rolled-back'
        passed('Next common invocation recovers interrupted actual product transaction')


def published_tests():
    with tempfile.TemporaryDirectory(prefix='mra-github-acceptance-') as directory:
        app,config,exe,home,env=fixture(Path(directory))
        code,out,err=cli(exe,config,'check',env=env);assert code==0,(out,err)
        assert json.loads(out)['version']==VERSION
        passed('Official EXE downloads and verifies published GitHub manifest anonymously')
        code,out,err=cli(exe,config,'update','--component','docs',env=env);assert code==0,(out,err)
        passed('Published GitHub docs-only update through official EXE')
        code,out,err=cli(exe,config,'update',env=env);assert code==0,(out,err)
        assert json.loads((app/'.updater/state.json').read_text())['version']==VERSION
        passed('Published GitHub full update through official EXE')
        # Already-current update must still restart and supervise the real GUI.
        p=cli(exe,config,'update','--restart',wait=False,env=env)
        deadline=time.monotonic()+150
        try:
            while True:
                try:send(app,'activate');break
                except OSError:
                    if time.monotonic()>deadline or p.poll() is not None:raise
                    time.sleep(1)
            close_gui(p,app)
            passed('Published update --restart launches actual GUI and holds lock until normal exit')
        finally:
            if p.poll() is None:
                import psutil
                for child in reversed(psutil.Process(p.pid).children(recursive=True)):child.kill()
                p.kill();p.communicate()
        code,out,err=cli(exe,config,'self-update',env=env);assert code==0,(out,err)
        state=config.parent/'.updater/state.json';journal=config.parent/'.updater/journal.json'
        deadline=time.monotonic()+120
        while True:
            try:done=json.loads(journal.read_text()).get('status')=='committed'
            except (OSError,ValueError):done=False
            if done:break
            if time.monotonic()>deadline:raise RuntimeError('Official self-update did not commit')
            time.sleep(1)
        assert json.loads(state.read_text())['version']=='1.0.0'
        assert (home/'private-data.txt').read_text()=='preserve local credentials and records'
        passed('Official frozen self-update downloads/verifies/commits and preserves MRA config/data')


def main():
    p=argparse.ArgumentParser();p.add_argument('--updater-source',type=Path);p.add_argument('--published',action='store_true');a=p.parse_args()
    if a.published:published_tests()
    else:
        if not a.updater_source:p.error('Provide the reviewed official updater source')
        live_gui_test();engine_tests(a.updater_source)
    name='published' if a.published else 'local'
    (ROOT/f'data/updater-acceptance-{name}.json').write_text(json.dumps({'version':VERSION,'passed':RESULTS},ensure_ascii=False,indent=2),encoding='utf-8')
    print('All acceptance checks PASS:',len(RESULTS),flush=True)
if __name__=='__main__':main()
