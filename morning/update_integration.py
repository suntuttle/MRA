"""MRA execution wiring only; the official updater owns the common lock."""
import hashlib,json,os,subprocess,sys,threading
from datetime import datetime
from multiprocessing.connection import Listener
from pathlib import Path
from .runtime import resources,user_root
from .core import atomic_json


def installation():
    if not getattr(sys,'frozen',False):return None
    app=Path(sys.executable).resolve().parent
    folder=app.parent/'Updater'
    return folder if (folder/'MRA-Launcher.exe').is_file() and (folder/'updater.config.json').is_file() else None


def pipe_name(app):
    value=str(Path(app).resolve()).rstrip('\\').lower()
    return r'\\.\pipe\MRA-'+hashlib.sha256(value.encode()).hexdigest()[:24]


def supervisor_pid():
    import psutil
    folder=installation()
    if not folder:return None
    expected=(folder/'universal-updater.exe').resolve()
    found=None
    for parent in psutil.Process().parents():
        try:
            if Path(parent.exe()).resolve()==expected:found=parent.pid
        except (psutil.NoSuchProcess,psutil.AccessDenied):pass
    return found


def relay(arguments):
    """Return None to execute under supervision; otherwise return relay exit code."""
    if not getattr(sys,'frozen',False) or arguments[:1] in (['self-test'],['--version']):return None
    required=(resources()/'updater-enabled.flag').exists()
    folder=installation()
    if not required and not folder:return None
    internal=bool(arguments and arguments[0] in {'--managed','--worker'})
    if internal:
        if not supervisor_pid():raise RuntimeError('공통 업데이터의 실행 잠금을 확인하지 못했습니다. MRA-Launcher.exe로 실행하세요.')
        arguments.pop(0)
        return None
    if not folder:raise RuntimeError('Updater와 App 폴더 전체를 함께 설치한 뒤 MRA-Launcher.exe로 실행하세요.')
    scheduled=arguments[:1]==['run'] and '--scheduled' in arguments
    if arguments and arguments!=['--gui'] and not scheduled:raise RuntimeError('이 명령은 실행 중인 MRA 창에서 사용하세요.')
    import psutil
    process=psutil.Process()
    parent=process.parent()
    if parent and Path(parent.exe()).resolve()==Path(sys.executable).resolve():process=parent
    subprocess.Popen([str(folder/'MRA-Launcher.exe'),*(['--scheduled'] if scheduled else []),'--wait-pid',str(process.pid)],creationflags=subprocess.CREATE_NO_WINDOW,env={**os.environ,'PYINSTALLER_RESET_ENVIRONMENT':'1'})
    return 0


def request_update():
    folder=installation()
    pid=supervisor_pid()
    if not folder or not pid:raise RuntimeError('업데이트 설치 패키지에서 실행해야 합니다.')
    subprocess.Popen([str(folder/'MRA-Launcher.exe'),'--check-update','--wait-pid',str(pid)],creationflags=subprocess.CREATE_NO_WINDOW,env={**os.environ,'PYINSTALLER_RESET_ENVIRONMENT':'1'})


def start_ipc(callback):
    if not installation():return
    def serve():
        try:
            with Listener(pipe_name(Path(sys.executable).parent),family='AF_PIPE',authkey=None) as server:
                while True:
                    try:
                        with server.accept() as client:
                            command=client.recv_bytes(64).decode('ascii')
                            if command not in {'scheduled','activate'}:continue
                            if command=='scheduled':
                                from .runner import SEOUL
                                root=user_root();root.mkdir(parents=True,exist_ok=True)
                                atomic_json(root/'scheduled-request.json',{'date':datetime.now(SEOUL).date().isoformat(),'status':'pending'})
                            callback(command)
                            client.send_bytes(b"accepted")
                    except (OSError,ValueError,UnicodeError):pass
        except OSError:
            from .diagnostics import event
            event('예약 요청 수신기 시작 실패',다음조치='MRA를 닫고 다시 실행하세요.')
    threading.Thread(target=serve,daemon=True,name='MRA-scheduled-requests').start()
