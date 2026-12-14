param(
    [ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]$')]
    [string]$Time = '06:30',
    [string]$ExePath = (Join-Path $PSScriptRoot 'MorningRoutineAutomation.exe'),
    [string]$ConfigPath = (Join-Path $env:LOCALAPPDATA 'MorningRoutineAutomation/config.yaml')
)
$ErrorActionPreference = 'Stop'
$exe = (Resolve-Path -LiteralPath $ExePath).Path
$configFile = (Resolve-Path -LiteralPath $ConfigPath).Path
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$managedLauncher = Join-Path (Split-Path -Parent (Split-Path -Parent $exe)) "Updater/MRA-Launcher.exe"
if (Test-Path -LiteralPath $managedLauncher) {
    $action = New-ScheduledTaskAction -Execute $managedLauncher -WorkingDirectory (Split-Path -Parent $managedLauncher) -Argument "--scheduled"
} else {
$action = New-ScheduledTaskAction -Execute $exe -WorkingDirectory (Split-Path -Parent $exe) -Argument ('run --scheduled --config "' + $configFile + '"')
}
$trigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($Time, 'HH:mm', $null))
$principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 45) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'MorningRoutineAutomation' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description '오전 루틴 자동 수집 및 Sheets 반영' -Force | Out-Null
Write-Output ("예약 실행 등록 완료 " + $Time)
