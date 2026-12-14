"""Allowlist public package contents; account-transfer archives are prohibited."""
import hashlib,json,shutil,sys,zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from morning.runtime import VERSION
from PyInstaller.archive.readers import CArchiveReader
ROOT=Path(__file__).resolve().parents[1]
def main():
    release=json.loads((ROOT/'packaging/release.json').read_text())
    assert release['version']==VERSION and release['sequence']>0
    exe=ROOT/f'dist-managed/{VERSION}/MRA.exe'
    a=CArchiveReader(str(exe))
    assert 'portable-settings.enc' not in a.toc,'Never publish credential snapshots'
    assert 'updater-enabled.flag' in a.toc and 'chrome-only.flag' in a.toc
    assert not any(k.startswith('browsers/') or k.startswith('browsers\\') for k in a.toc)
    product=ROOT/f'staging/product-{VERSION}/MRA'
    app=product/'App';updater=product/'Updater'
    for path in (app,updater,app/'docs'):path.mkdir(parents=True,exist_ok=True)
    shutil.copy2(exe,app/'MRA.exe')
    shutil.copy2(ROOT/'docs/USER_GUIDE.md',app/'docs/USER_GUIDE.md')
    (app/'version.json').write_text(json.dumps({'version':VERSION,'sequence':release['sequence']})+'\n',encoding='utf-8')
    for name in ('updater.config.json','updater.scheduled.config.json'):
        shutil.copy2(ROOT/'packaging/updater'/name,updater/name)
    shutil.copy2(ROOT/'vendor/UniversalUpdater-1.0.0/universal-updater.exe',updater/'universal-updater.exe')
    shutil.copy2(ROOT/'data/MRA-Launcher.exe',updater/'MRA-Launcher.exe')
    for name in ('StartMRA.vbs','Install.vbs','Install.ps1'):
        shutil.copy2(ROOT/'packaging/updater'/name,product/name)
    shutil.copy2(ROOT/'docs/USER_GUIDE.md',product/'README.md')
    for name in ('app','docs'):(ROOT/'staging/update'/name).mkdir(parents=True,exist_ok=True)
    for name in ('MRA.exe','version.json'):shutil.copy2(app/name,ROOT/'staging/update/app'/name)
    (ROOT/'staging/update/docs/docs').mkdir(parents=True,exist_ok=True)
    shutil.copy2(app/'docs/USER_GUIDE.md',ROOT/'staging/update/docs/docs/USER_GUIDE.md')
    assets=ROOT/f'release-assets/{VERSION}';assets.mkdir(parents=True,exist_ok=True)
    output=assets/f'MRA-{VERSION}-win-x64-setup.zip'
    with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as z:
        for path in sorted(product.rglob('*')):
            if path.is_file():z.write(path,path.relative_to(product.parent).as_posix())
    print('Credential-free installation and component staging ready:',output)
if __name__=='__main__':main()
