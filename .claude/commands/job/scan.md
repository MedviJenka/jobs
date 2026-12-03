---
description: Scan for jobs now (read, score, digest; --apply also submits fit >= 85), or schedule/stop the daily run
argument-hint: "[now | daily [HH:MM] | off | status] [--no-linkedin] [--apply]"
---

Job scan. Arguments: `$ARGUMENTS`. Follow every guardrail in CLAUDE.md. State lives in Supabase.

Pick the mode from the first argument (default `now`).

## `now`: scan right now
Run steps 1–6 below. Skip step 2 with `--no-linkedin`. Step 5 runs **only with `--apply`**; without it nothing is
submitted and Jenia approves from the digest. The daily scheduled run is `/job:scan now --apply`.

### 1. Discover and fetch descriptions
Run `uv run jobhunter discover`, then `uv run jobhunter enrich`. Keep their summary lines for the final report.

### 2. Read LinkedIn postings (skip if `--no-linkedin`)
Get the queue: `uv run jobhunter queue --state needs-description --source linkedin --json`. It is already
capped at the per-run page-view limit and ordered best-first.

For each item, in order:
1. `browser_navigate` to `item.url`.
2. `browser_evaluate` with the extractor function below.
3. If `blocked` is true (login wall, checkpoint, CAPTCHA, "unusual activity"), **stop reading LinkedIn for
   this run**. Note "LinkedIn needs a manual login in the Playwright browser" for the final report, and go on to step 3.
4. If `description` is empty but the page isn't blocked, take one `browser_snapshot` and read the
   "About the job" text yourself.
5. Record `{id, description, apply_type, apply_url, workplace, city, company}`:
   - `apply_type` is `closed` if `closed` is true, `easy_apply` if `easy_apply` is true, `external` if
     `apply_button` is non-empty, otherwise `unknown`.
   - `apply_url` stays null. It is only known after clicking, and this step never clicks Apply.
6. Wait a random 8–20 seconds (`browser_wait_for` with `time`) before the next page.

After every 10 items, and at the end, Write the collected objects as a JSON list to
`data/tmp/linkedin-<HHMMSS>.json`, then run `uv run jobhunter ingest-description --file <that file>`.

This step only reads. Never click Apply, Easy Apply, Follow, Save or anything else on LinkedIn here.

Extractor for `browser_evaluate`:
```js
() => {
  const q = (s) => document.querySelector(s);
  const t = (el) => (el ? el.innerText.trim() : "");
  const path = location.pathname + location.search;
  const blocked = /authwall|checkpoint|login|signup|captcha/i.test(path) ||
    !!q("form.login__form, .authwall-join-form, #captcha-internal, iframe[src*='captcha']");
  const top = q(".job-details-jobs-unified-top-card__container--two-pane, .jobs-unified-top-card, .top-card-layout, .job-view-layout") || document.body;
  const description = t(q("#job-details")) || t(q(".jobs-description__content")) || t(q(".jobs-box__html-content")) ||
    t(q(".show-more-less-html__markup")) || t(q(".description__text"));
  const btn = q(".jobs-apply-button--top-card button, button.jobs-apply-button, .jobs-apply-button, .jobs-s-apply button");
  const apply_button = btn ? (t(btn) || btn.getAttribute("aria-label") || "apply") : "";
  const easy_apply = /easy apply|הגשה קלה|הגשת מועמדות קלה/i.test(apply_button + " " + (btn?.getAttribute("aria-label") || ""));
  const closed = !btn && /no longer accepting applications|לא מקבל(ת)? מועמדויות/i.test(t(top) + " " + description.slice(0, 500));
  const company = t(q(".job-details-jobs-unified-top-card__company-name, .jobs-unified-top-card__company-name, .topcard__org-name-link"));
  const meta = t(top).slice(0, 600);
  const wp = (meta.match(/\b(Remote|Hybrid|On-site)\b/) || [])[1] || null;
  return { url: location.href, blocked, closed, company, workplace: wp, meta, apply_button, easy_apply,
           description: description.slice(0, 12000) };
}
```

### 3. Score
Read `data/profile.md` once. Then loop. Run `uv run jobhunter queue --state unscored --json` and score every
job it returns. Stop when the queue is empty or you have scored 120 jobs this run.

For each job, produce:
```json
{"job_id": 0, "fit": 0, "role_family": "", "cv_variant": "", "seniority_ok": true,
 "location_note": "", "must_have_gaps": [], "why": "", "cover_note": ""}
```
- **fit (0–100)**:
  - skill evidence match against the CV facts and GitHub skill table (40)
  - role-family priority: ai_agent / fde_solutions / qa_sdet / devops_platform / devex_tools highest, uav_aero next, generic python_backend lowest (20)
  - seniority fit for about 5 years of experience; staff/principal or 8+ years required lowers this (15)
  - location: Be'er Sheva or the south, remote and hybrid score well; onsite 5 days in the center scores lower, but jobs anywhere in Israel are acceptable (15)
  - hard requirements Jenia clearly lacks (a degree marked mandatory, a language, a specific clearance, deep ML research) (10)
- Be honest. A score of 85 or more is submitted automatically, so reserve it for jobs where Jenia meets the core requirements.
- **role_family**: one of `ai_agent, fde_solutions, qa_sdet, devops_platform, devex_tools, uav_aero, python_backend`.
- **cv_variant**: `ai` for AI/agentic/devex/backend, `fde` for forward-deployed/solutions/customer-facing engineering, `devops` for DevOps/platform/SRE, `sdet` for QA/automation/SDET, `uav` for UAV/aerospace. Pick by what the job emphasizes.
- **why**: at most 2 sentences. **must_have_gaps**: short phrases.
- **cover_note**: at most 120 words, first person, in English (Hebrew only if the posting is in Hebrew).
  Use facts from the CV text and public repos only (guardrail 6). Name 2–3 concrete matches to the posting.
  No clichés and no greeting line.

Write the list to `data/tmp/scores-<HHMMSS>.json` and run `uv run jobhunter score-write --file <that file>`.
If it prints `REJECTED` lines, fix only those items and submit them again.

### 4. Digest
Run `uv run jobhunter digest`.

### 5. Auto-apply (only with `--apply`)
Run `uv run jobhunter auto-approve`. If `uv run jobhunter queue --state approved --json` returns anything
(auto-approved or approved by Jenia earlier), Read `.claude/commands/job-apply.md` and follow it for those jobs
(real submissions, not a dry run). Then run `uv run jobhunter digest` again.

### 6. Report
Report in a few lines:
- new jobs found, LinkedIn pages read, jobs scored
- the top 5 matches as `#id fit company: title`
- jobs auto-applied
- anything that needs Jenia (needs_input questions, Easy Apply list, LinkedIn login)
- CVs already sent in the last 30 days (`uv run jobhunter sent --days 30`)
- the digest path

## `daily [HH:MM]`: run the scan every day
Run `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/register-task.ps1 -At <HH:MM>` (default `12:30`).
The task runs `scripts/daily.ps1`, which runs `/job:scan now --apply` (scan + auto-apply for fit ≥ 85) while Jenia
is logged on. Report the time it was registered for and the log folder `data/logs/`.

## `off`: stop the daily scan
Run `powershell -NoProfile -Command "Unregister-ScheduledTask -TaskName 'JobHunter Daily' -Confirm:$false"`.

## `status`
Run `powershell -NoProfile -Command "Get-ScheduledTask -TaskName 'JobHunter Daily' | Get-ScheduledTaskInfo | Format-List LastRunTime,LastTaskResult,NextRunTime"`
(say "not scheduled" if it doesn't exist), then `uv run jobhunter report` and `uv run jobhunter sent --days 7`.
