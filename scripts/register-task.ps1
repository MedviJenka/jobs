# Registers the daily run in Windows Task Scheduler (current user, only while logged on).
# Default 12:30 local time, after techmap's daily update (~11:15 Israel time).
#   powershell -ExecutionPolicy Bypass -File scripts\register-task.ps1 [-At 12:30]
# Remove with: Unregister-ScheduledTask -TaskName 'JobHunter Daily' -Confirm:$false
param([string]$At = '12:30')

$root = Split-Path -Parent $PSScriptRoot
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$root\scripts\daily.ps1`"" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Register-ScheduledTask -TaskName 'JobHunter Daily' -Action $action -Trigger $trigger -Settings $settings `
    -Description 'jobhunter: discover, score, digest, auto-apply (fit >= 85)' -Force | Out-Null
Write-Output "Registered 'JobHunter Daily' at $At. Run now with: Start-ScheduledTask -TaskName 'JobHunter Daily'"
