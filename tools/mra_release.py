"""MRA release authoring. Credentials are retrieved only into process memory."""
import argparse,base64,hashlib,json,os,secrets,subprocess,sys
from pathlib import Path
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from keyring.backends.Windows import WinVaultKeyring
ROOT=Path(__file__).resolve().parents[1]
REPO='suntuttle/MRA'
APP_ID='io.github.suntuttle.mra'
KEY=Path(os.environ['LOCALAPPDATA'])/'MRA-ReleaseSigning'/'mra-ed25519.pem'
SERVICE='MRA.ReleaseSigning'

def signing_key(create=False):
    vault=WinVaultKeyring()
    password=vault.get_password(SERVICE,REPO)
    if KEY.exists():
        if not password:raise RuntimeError('Signing key vault password is unavailable')
        key=serialization.load_pem_private_key(KEY.read_bytes(),password.encode())
    elif create:
        KEY.parent.mkdir(parents=True,exist_ok=True)
        password=secrets.token_urlsafe(48)
        key=Ed25519PrivateKey.generate()
        vault.set_password(SERVICE,REPO,password)
        with KEY.open('xb') as f:f.write(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.BestAvailableEncryption(password.encode())))
    else:raise RuntimeError('Initialize the product signing key on the release PC')
    if not isinstance(key,Ed25519PrivateKey):raise RuntimeError('Unexpected signing key type')
    return key,password

def github_session():
    r=subprocess.run(['git','-c','credential.interactive=never','credential','fill'],input='protocol=https\nhost=github.com\n\n',text=True,capture_output=True,env={**os.environ,'GIT_TERMINAL_PROMPT':'0'},timeout=30)
    auth=dict(line.split('=',1) for line in r.stdout.splitlines() if '=' in line)
    if not auth.get('password'):raise RuntimeError('GitHub Git credential is unavailable')
    session=requests.Session();session.trust_env=False
    session.headers.update({'Authorization':'Bearer '+auth['password'],'Accept':'application/vnd.github+json','User-Agent':'MRA-release','X-GitHub-Api-Version':'2022-11-28'})
    response=session.get('https://api.github.com/user',timeout=30)
    if response.status_code!=200 or response.json()['login']!='suntuttle':raise RuntimeError('Publisher account must match approved owner suntuttle')
    return session

def api(session,method,path,**kwargs):
    r=session.request(method,'https://api.github.com'+path,timeout=90,**kwargs)
    if not r.ok:raise RuntimeError(f'GitHub {method} {path}: HTTP {r.status_code}')
    return r.json() if r.content else None

def main():
    p=argparse.ArgumentParser();p.add_argument('command',choices=['key-init','repo-init','sign','draft','publish']);p.add_argument('--version');p.add_argument('--sequence',type=int);p.add_argument('--updater-source',type=Path);p.add_argument('--assets',type=Path);a=p.parse_args()
    if a.command=='key-init':
        key,_=signing_key(True);public=base64.b64encode(key.public_key().public_bytes_raw()).decode()
        (ROOT/'packaging/updater/mra-public-key.txt').write_text(public+'\n',encoding='ascii');print('MRA public key:',public);return
    if a.command=='repo-init':
        session=github_session();response=session.get('https://api.github.com/repos/'+REPO,timeout=30)
        if response.status_code==404:
            repo=api(session,'POST','/user/repos',json={'name':'MRA','description':'MRA morning routine automation — signed Windows updates','private':False,'auto_init':False})
        elif response.ok:repo=response.json()
        else:raise RuntimeError('Cannot inspect target repository')
        if repo['private']:raise RuntimeError('Existing repository is private; refusing visibility change')
        print('Approved repository:',repo['html_url']);return
    if not a.version or not a.assets: p.error('--version and --assets required')
    if a.command=='sign':
        if not a.updater_source or not a.sequence:p.error('Provide --updater-source and --sequence')
        spec=json.loads((ROOT/'packaging/release.json').read_text())
        if spec!={'version':a.version,'sequence':a.sequence}:raise RuntimeError('Version/sequence must match packaging/release.json')
        try:
            import urllib.request
            with urllib.request.urlopen('https://api.github.com/repos/'+REPO+'/releases/latest',timeout=30) as r:latest=json.load(r)
            url=next(x['browser_download_url'] for x in latest['assets'] if x['name']=='update-manifest.json')
            with urllib.request.urlopen(url,timeout=30) as r:previous=json.load(r)
            if a.sequence<=previous['sequence']:raise RuntimeError('Release sequence must increase')
        except urllib.error.HTTPError as error:
            if error.code!=404:raise
        _,password=signing_key()
        env={**os.environ,'UPDATER_SIGNING_PASSWORD':password}
        cmd=[sys.executable,str(a.updater_source/'tools/publish.py'),'release','--private-key',str(KEY),'--app-id',APP_ID,'--version',a.version,'--sequence',str(a.sequence),'--component','app='+str(ROOT/'staging/update/app'),'--component','docs='+str(ROOT/'staging/update/docs'),'--output',str(a.assets.resolve())]
        subprocess.run(cmd,env=env,check=True);return
    session=github_session();tag='v'+a.version
    if a.command=='draft':
        assets=a.assets.resolve()
        for name in ['update-manifest.json','update-manifest.json.sig','app.zip','docs.zip','SHA256SUMS']:
            if not (assets/name).is_file():raise RuntimeError('Missing release asset '+name)
        releases=api(session,'GET',f'/repos/{REPO}/releases')
        if any(r['tag_name']==tag for r in releases):raise RuntimeError('Release tag already exists; never overwrite official assets')
        notes=(ROOT/'docs/RELEASE_NOTES.md').read_text(encoding='utf-8-sig')
        release=api(session,'POST',f'/repos/{REPO}/releases',json={'tag_name':tag,'name':'MRA '+a.version+' — signed update','body':notes,'draft':True,'prerelease':False})
        release_id=release['id']
        for path in sorted(assets.iterdir()):
            if not path.is_file():continue
            with path.open('rb') as f:
                r=session.post(f'https://uploads.github.com/repos/{REPO}/releases/{release_id}/assets',params={'name':path.name},headers={'Content-Type':'application/octet-stream'},data=f,timeout=300)
            if r.status_code!=201:raise RuntimeError(f'Asset upload {path.name}: HTTP {r.status_code}')
        (ROOT/'data/release-draft.json').write_text(json.dumps({'id':release_id,'tag':tag}),encoding='utf-8')
        print('Complete draft uploaded:',release['html_url']);return
    releases=api(session,'GET',f'/repos/{REPO}/releases')
    release=next(r for r in releases if r['tag_name']==tag)
    if not release['draft']:raise RuntimeError('Release already published')
    expected={p.name:p.stat().st_size for p in a.assets.iterdir() if p.is_file()}
    actual={x['name']:x['size'] for x in release['assets']}
    if expected!=actual:raise RuntimeError('Draft asset inventory mismatch')
    for item in release['assets']:
        expected_digest=hashlib.sha256((a.assets/item['name']).read_bytes()).hexdigest()
        if item.get('digest')!='sha256:'+expected_digest:raise RuntimeError('GitHub asset SHA256 mismatch: '+item['name'])
    release=api(session,'PATCH',f'/repos/{REPO}/releases/{release["id"]}',json={'draft':False,'make_latest':'true'})
    print('Published signed release:',release['html_url'])
if __name__=='__main__':main()
