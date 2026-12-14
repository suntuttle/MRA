"""Fetch a reviewed official binary; no updater engine is implemented here."""
import base64, hashlib, io, json, struct, urllib.request, zipfile
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
ROOT=Path(__file__).resolve().parents[1]
VERSION='1.0.0'
PUBLIC='nSPwJA3wNu+iHdyaCjZkvGRHgnPdkNIABHPFt9tg6KI='
BASE=f'https://github.com/suntuttle/UniversalUpdater/releases/download/v{VERSION}/'

def fetch(name):
    with urllib.request.urlopen(urllib.request.Request(BASE+name,headers={'User-Agent':'MRA-build'}),timeout=90) as r:
        return r.read(40*1024*1024)

def main():
    bundle=f'universal-updater-{VERSION}-win-x64.zip'
    sums=fetch('SHA256SUMS').decode()
    content=fetch(bundle)
    digest=hashlib.sha256(content).hexdigest()
    expected=next(line.split()[0] for line in sums.splitlines() if line.split()[-1].lstrip('*')==bundle)
    assert digest==expected,'Official bundle checksum mismatch'
    manifest=fetch('update-manifest.json');sig=fetch('update-manifest.json.sig')
    Ed25519PublicKey.from_public_bytes(base64.b64decode(PUBLIC)).verify(base64.b64decode(sig),manifest)
    m=json.loads(manifest)
    assert m['appId']=='io.github.suntuttle.universal-updater' and m['version']==VERSION
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        names=[n for n in z.namelist() if n.endswith('universal-updater.exe')]
        assert len(names)==1
        exe=z.read(names[0])
    exe_hash=hashlib.sha256(exe).hexdigest()
    assert any(c['files'].get('universal-updater.exe')==exe_hash for c in m['components'])
    pe=struct.unpack_from('<I',exe,0x3c)[0]
    assert struct.unpack_from('<H',exe,pe+4)[0]==0x8664,'Official updater is not Windows x64'
    folder=ROOT/'vendor'/f'UniversalUpdater-{VERSION}'
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'universal-updater.exe').write_bytes(exe)
    for name in ('INTEGRATION.md','RELEASE_SPEC.md','SECURITY.md'):
        with urllib.request.urlopen(f'https://raw.githubusercontent.com/suntuttle/UniversalUpdater/v{VERSION}/{name}',timeout=30) as r:
            raw=r.read()
        (folder/name).write_bytes(raw)
    provenance={'version':VERSION,'repository':'suntuttle/UniversalUpdater','release':f'https://github.com/suntuttle/UniversalUpdater/releases/tag/v{VERSION}', 'url':BASE+bundle,'sha256':digest,'exeSha256':exe_hash,'signaturePublicKey':PUBLIC,'signedManifestSha256':hashlib.sha256(manifest).hexdigest(),'architecture':'Windows x64'}
    (ROOT/'vendor/updater-version.json').write_text(json.dumps(provenance,indent=2)+'\n',encoding='utf-8')
    print('Official updater verified using pinned Ed25519 key and SHA256:',VERSION,digest)
if __name__=='__main__':main()
