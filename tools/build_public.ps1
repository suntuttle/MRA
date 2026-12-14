param([switch]$SkipBuild)
$ErrorActionPreference='Stop'
$project=Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $project
New-Item -ItemType Directory -Force -Path (Join-Path $project "data") | Out-Null
$python=Join-Path $project '.venv/Scripts/python.exe'
$version=(& $python -c 'from morning.runtime import VERSION; print(VERSION)').Trim()
& $python tools/fetch_updater.py
if ($LASTEXITCODE -ne 0) { throw 'Official updater verification failed' }
if (-not $SkipBuild) {
    Remove-Item Env:MRA_TRANSFER_BUNDLE -ErrorAction SilentlyContinue
    $env:MRA_ONEFILE='1'
    $env:MRA_CHROME_ONLY='1'
    $env:MRA_MANAGED='1'
    & $python -m PyInstaller --noconfirm --distpath "dist-managed/$version" --workpath build-managed MorningRoutineAutomation.spec
    if ($LASTEXITCODE -ne 0) { throw 'MRA build failed' }
}
$compiler=Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
$launcher=Join-Path $project 'data/MRA-Launcher.exe'
& $compiler /nologo /target:winexe /platform:x64 /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll "/out:$launcher" (Join-Path $project 'packaging/updater/MraLauncher.cs')
if ($LASTEXITCODE -ne 0) { throw 'Launcher build failed' }
& $python tools/package_release.py
if ($LASTEXITCODE -ne 0) { throw 'Public package verification failed' }
