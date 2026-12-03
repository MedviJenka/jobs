---
description: Submit applications for approved jobs through Playwright MCP (use --dry-run to stop before Submit)
argument-hint: "[--dry-run] [job ids...]"
---

Apply to approved jobs. Arguments: `$ARGUMENTS`. Follow every guardrail in CLAUDE.md.
With `--dry-run`, do everything except clicking the final Submit button, and do not run `mark` for the job.

## Setup
1. Run `uv run jobhunter queue --state approved --json`. If ids were given, process only those, and only if
   they are in this list. Each item has `open_url`, `listing_url`, `route`, `cv_path`, `cv_variant` and `cover_note`.
2. Read `config/answers.yaml` once. It is the **only** source of form answers.

## For each job
### 0. Anti-spam check (always first)
Run `uv run jobhunter sent --id <id>`. If it prints `ALREADY SENT`, do not open the form:
`uv run jobhunter mark <id> failed --note "duplicate: CV already sent (#<earlier id>)"` and go to the next job.
For a company you are unsure about (agency, renamed company), also run `uv run jobhunter sent --company "<name>"`.

### a. Reach the application form
- **Route `direct (Comeet|Lever|Greenhouse)` or any non-LinkedIn URL:** `browser_navigate` to `open_url`.
  - Comeet: the form is on the page. Scroll or click "Apply" / "Apply for this position" if it is hidden.
  - Lever: add `/apply` to the URL if the form isn't shown.
  - Greenhouse: the form may be inside an iframe. Use the snapshot refs.
- **Route LinkedIn:** `browser_navigate` to `listing_url` and run the extractor from `.claude/commands/job/scan.md` (step 2).
  - `blocked`: stop processing LinkedIn jobs this run and leave them approved.
  - `easy_apply`: `uv run jobhunter mark <id> easy_apply_manual --note "Easy Apply"`. Do not click it.
  - `closed`: `mark <id> closed`.
  - Otherwise click the Apply button once. It opens the company site, usually in a new tab: use `browser_tabs`
    to select it. If LinkedIn shows a "continue to company site" dialog, continue.
- **Excluded company:** if the destination page belongs to an excluded company, `mark <id> failed --note "excluded company"`.
- **Login or account required** (sign-in or create-account wall, Workday, SmartRecruiters):
  `mark <id> needs_manual --note "account required: <url>"`.

### b. Fill the form
Use `browser_snapshot` and `browser_fill_form` / `browser_type` / `browser_click` / `browser_select_option`.
- **Name, email, phone, city:** from `identity`. Use `phone` in international format unless the field wants a local number (`phone_local`).
- **LinkedIn / GitHub / portfolio:** from `links`. A required field whose value is null means needs_input.
- **CV / résumé:** click the upload control, then `browser_file_upload` with `paths: [cv_path]`. Confirm the file name appears.
- **Cover letter text box:** paste `cover_note`. If only an optional cover-letter file upload is offered, skip it.
- **Consent:** tick the privacy/terms box (`consent.privacy_policy`). Marketing, SMS and talent pool follow `consent`.
- **"How did you hear about us":** `defaults.how_did_you_hear_linkedin` if you came from LinkedIn, else `defaults.how_did_you_hear_other`.
- **Voluntary/EEO questions:** `defaults.voluntary_self_identification`.
- **Any other question:** answer only if `answers.yaml` holds the value (work, eligibility, languages, education, custom).
  - A yes/no that follows directly from a config value is fine.
  - Optional questions without an answer stay blank.
  - **Required question with a missing or null answer:** don't submit. Run `mark <id> needs_input --note "<exact question text>"` and go on to the next job.
- **CAPTCHA or bot challenge at any point:** `mark <id> needs_manual --note "captcha: <url>"`. Never try to solve it.

### c. Evidence, then submit
1. `browser_take_screenshot` with `fullPage: true`, filename `<id>-filled.png`.
2. On `--dry-run`, stop here for this job. Report what was filled and anything uncertain.
3. Click Submit / Apply / Send once.
4. Wait up to 20 s for confirmation text with `browser_wait_for`, e.g. "Thank you", "application has been
   received", "successfully submitted", "תודה", "קיבלנו". Then `browser_take_screenshot`, filename `<id>-confirmation.png`.
5. Record the result:
   - **Confirmed:** `uv run jobhunter mark <id> applied --evidence "data/screens/<id>-filled.png,data/screens/<id>-confirmation.png"`
   - **Validation error you can fix from answers.yaml:** fix it and submit again. Otherwise mark `needs_input` with the question.
   - **Unclear whether it went through:** `mark <id> failed --note "unconfirmed submit, check email"`. Never resubmit on your own.
6. Close any extra tabs. Wait 5–10 s before the next job.

## Report
Finish with a table: id, company, title, result (applied / needs_input + question / needs_manual + reason /
easy_apply_manual / dry-run filled), and the screenshot paths.
