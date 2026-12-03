---
description: Scan for new jobs now, or schedule/stop the daily scan. Never re-sends a CV that is already in Supabase
argument-hint: "[now | daily [HH:MM] | off | status] [--no-linkedin] [--apply]"
---

Job scan. Arguments: `$ARGUMENTS`. Follow every guardrail in CLAUDE.md. State lives in Supabase.

Pick the mode from the first argument (default `now`):

## `now`: scan right now
1. Read `.claude/commands/job-hunt.md` and follow steps 1–4 (discover, enrich, read LinkedIn postings unless
   `--no-linkedin`, score, digest).
2. Only if `--apply` was given, also follow step 5 (auto-approve and submit). Without `--apply` nothing is submitted:
   Jenia approves from the digest.
3. Run `uv run jobhunter sent --days 30` and include the count in the report, so it is clear what was already sent.
4. Report as in job-hunt step 6.

## `daily [HH:MM]`: run the full daily hunt every day
Run `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/register-task.ps1 -At <HH:MM>` (default `12:30`).
The task runs `scripts/daily.ps1` (`/job-hunt`: scan + auto-apply for fit ≥ 85) while Jenia is logged on.
Report the time it was registered for and the log folder `data/logs/`.

## `off`: stop the daily scan
Run `powershell -NoProfile -Command "Unregister-ScheduledTask -TaskName 'JobHunter Daily' -Confirm:$false"`.

## `status`
Run `powershell -NoProfile -Command "Get-ScheduledTask -TaskName 'JobHunter Daily' | Get-ScheduledTaskInfo | Format-List LastRunTime,LastTaskResult,NextRunTime"`
(say "not scheduled" if it doesn't exist), then `uv run jobhunter report` and `uv run jobhunter sent --days 7`.
