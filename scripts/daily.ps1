# Daily job hunt: discover, read LinkedIn postings, score, digest, auto-apply to high scores.
# Run by the "JobHunter Daily" scheduled task (see register-task.ps1), or by hand.
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$logDir = Join-Path $root 'data\logs'
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir ("job-scan-{0:yyyy-MM-dd}.log" -f (Get-Date))

"=== $(Get-Date -Format s) start ===" | Out-File -Append -Encoding utf8 $log
# Tool permissions come from .claude/settings.json (allowlist). Anything else is denied in headless mode.
& claude -p "/job:scan now --apply" *>&1 | Out-File -Append -Encoding utf8 $log
"=== $(Get-Date -Format s) exit $LASTEXITCODE ===" | Out-File -Append -Encoding utf8 $log
