$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Windows.Forms
try {
    $target=Join-Path $env:LOCALAPPDATA 'Programs/MRA'
    $source=[IO.Path]::GetFullPath($PSScriptRoot)
    $destination=[IO.Path]::GetFullPath($target)
    foreach($process in Get-Process MRA -ErrorAction SilentlyContinue) {
        if ($process.Path -and [IO.Path]::GetFullPath($process.Path).StartsWith($destination+'\',[StringComparison]::OrdinalIgnoreCase)) { throw 'MRA를 종료한 뒤 설치하세요.' }
    }
    if ($source -ne $destination) {
        New-Item -ItemType Directory -Force -Path $target | Out-Null
        foreach($name in @('App','Updater','StartMRA.vbs','README.md')) {
            Copy-Item -LiteralPath (Join-Path $source $name) -Destination $target -Recurse -Force
        }
    }
    $launcher=Join-Path $target 'Updater/MRA-Launcher.exe'
    $shell=New-Object -ComObject WScript.Shell
    foreach($folder in @([Environment]::GetFolderPath('Desktop'),(Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs'))) {
        $link=$shell.CreateShortcut((Join-Path $folder 'MRA.lnk'))
        $link.TargetPath=$launcher
        $link.WorkingDirectory=Split-Path -Parent $launcher
        $link.IconLocation=Join-Path $target 'App/MRA.exe'
        $link.Save()
    }
    $task=Get-ScheduledTask -TaskName 'MorningRoutineAutomation' -ErrorAction SilentlyContinue
    if ($task) {
        $action=New-ScheduledTaskAction -Execute $launcher -WorkingDirectory (Split-Path -Parent $launcher) -Argument '--scheduled'
        Set-ScheduledTask -TaskName 'MorningRoutineAutomation' -Action $action | Out-Null
    }
    [Windows.Forms.MessageBox]::Show('MRA 설치가 완료되었습니다. 바탕화면의 MRA로 실행하세요. 기존 사용자 설정과 로그인 정보는 유지됩니다.','MRA 설치') | Out-Null
} catch {
    [Windows.Forms.MessageBox]::Show($_.Exception.Message,'MRA 설치 확인') | Out-Null
    exit 1
}
