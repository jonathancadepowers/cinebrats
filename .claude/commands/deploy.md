---
description: Full pre-flight → prod deploy — lint/security/complexity, tests, CLAUDE.md sync, commit + push to GitHub, deploy to Heroku, verify live, and report by stage.
argument-hint: [--yes] [--skip-heroku] [commit message]
allowed-tools: Bash(git:*), Bash(heroku:*), Bash(curl:*), Bash(qlty:*), Bash(./.venv/bin/ruff:*), Bash(./.venv/bin/djlint:*), Bash(./.venv/bin/pytest:*), Bash(./.venv/bin/coverage:*), Bash(./.venv/bin/pip-audit:*), Bash(./.venv/bin/python:*), Bash(source:*), Read, Edit, Write, Grep, Glob, AskUserQuestion
---

# /deploy — CineBrats local → production

You are running the CineBrats production deploy. Take it stage by stage, react to
what each stage reports, fix what's broken, and **only advance when the current
stage is green** (or explicitly advisory). End with the per-stage report.

## Facts (this repo)

- **App:** `cinebrats` (Heroku) · **Prod URL:** `https://cinebrats-377693e7cf40.herokuapp.com/`
- **Remotes:** `origin` → GitHub · `heroku` → `https://git.heroku.com/cinebrats.git`. Heroku deploys the **`main`** branch.
- **Pushing to GitHub does NOT deploy.** The Heroku app has no GitHub integration (no auto-deploys, no Actions workflow). The only way code reaches prod is `git push heroku main`; every release in `heroku releases -a cinebrats` reads `Deploy <sha>` for that reason. A commit that is on `origin/main` but not on `heroku/main` is not live.
- **Per-machine setup.** The Heroku CLI login is per macOS account (it lives in that account's `~/.netrc`), and the `heroku` remote is per checkout (a fresh `git clone` only has `origin`). On a new account run `heroku login`; on a new clone run `heroku git:remote -a cinebrats`. Worktrees made with `/wt` share the main checkout's remotes, so they need nothing extra.
- **Release phase** (`Procfile`) runs `python manage.py migrate --noinput` automatically on every Heroku deploy — you do **not** run migrations manually.
- **Python tools live in the venv** — call them as `./.venv/bin/ruff`, `./.venv/bin/pytest`, etc. `qlty` and `heroku` are global.
- Health target: the marketing homepage `/` at **`https://cinebrats.com/`** returns **200** *and* its HTML contains the string **`CineBrats`** — that proves the app actually rendered (templates + DB queries ran), not a Heroku error/maintenance page. **Check `cinebrats.com`, NOT the `herokuapp.com` origin URL:** the origin is locked to Cloudflare (`OriginVerifyMiddleware` + the `X-Origin-Verify` shared-secret header), so a direct hit to the herokuapp URL now returns **403** by design — hitting `cinebrats.com` also verifies the whole Cloudflare→origin chain. (Don't assert on `/canon/`'s status — its auth gating differs between prod and local, so it's not a reliable signal.)

## Arguments

Parse `$ARGUMENTS`:
- `--skip-heroku` → run everything through the GitHub push, then stop (no Heroku deploy). Useful for a checkpoint without shipping.
- Any remaining text → use verbatim as the **git commit message**. If none is given, write a concise, accurate Conventional-Commits-style message from the actual diff.

## Operating rules (apply throughout)

1. **Fail-fast with repair.** When a stage fails, first try to fix it (details per stage), then re-run that stage. Re-run a stage at most **3 times**; if still failing, **stop the whole deploy** and jump to the report explaining exactly what's blocking and what you tried.
2. **Blocking vs advisory.** *Blocking* (must be clean to proceed): ruff lint/format, djLint, the test suite + coverage gate, secret scan (trufflehog), dependency CVEs (pip-audit / osv-scanner / trivy), Bandit security findings. *Advisory* (report, don't block unless egregious): code-complexity / maintainability smells.
3. **Fix real problems, don't paper over them.** Auto-fix mechanical issues (formatting, import order, an obviously-wrong test expectation, a safe dependency bump). For anything needing judgment — a genuine security finding, a failing test that reveals a real bug, a CVE whose only fix is a major upgrade — fix it properly if the fix is clear and low-risk; if it isn't, **stop and surface it** in the report rather than deploying.
4. **Never weaken a gate to make it pass.** Do not lower `fail_under`, add blanket `# noqa`, `-p no:...`, skip tests, or delete assertions to get green. Suppress a finding only with a specific, justified, narrowly-scoped ignore.
5. **Commit hygiene.** Per the global rule, commit messages and any code comments you add must **never** mention "Claude", "Anthropic", or "AI", and must not include a session trailer.
6. **The Heroku push is the only irreversible, outward step.** It is gated (Stage 6). Everything before it is local and safe.
7. Keep the running narration short — one or two lines per stage. The detailed output belongs in the final report.

---

## Stage 0 — Preflight

- Confirm you're in the repo root and capture the current branch (`git rev-parse --abbrev-ref HEAD`). Expect `main`; if it's something else, note it — you'll push that branch to `origin` but still deploy `main` to Heroku, so warn and confirm if they differ.
- `git status --porcelain` — record what's dirty (this is what will be committed).
- Verify the toolchain exists: `./.venv/bin/ruff`, `./.venv/bin/djlint`, `./.venv/bin/pytest`, `./.venv/bin/pip-audit`, `qlty`, `heroku`. If the venv is missing, stop and tell the user to create it.
- Verify Heroku auth: `heroku auth:whoami`. If not logged in, **stop** and tell the user to run `! heroku login` themselves (you cannot log in for them), then re-run `/deploy`.
- Verify the Heroku remote: `git remote get-url heroku` must print `https://git.heroku.com/cinebrats.git`. If the remote is missing (a fresh clone), add it with `heroku git:remote -a cinebrats`; if it points anywhere else, **stop** and surface it rather than repointing it.
- Fetch remotes so you can compare later: `git fetch origin --quiet` (best-effort).
- **No in-flight AI builds gate.** Collection builds run in-process on the prod web dyno (no worker/queue), so deploying restarts that dyno and **kills any running build mid-run**. Check prod before shipping: `heroku run --no-tty -a cinebrats -- python manage.py active_builds`. The command reaps stalled zombies first, then exits **non-zero** if a build is genuinely active (printing which). If it exits non-zero, **stop the whole deploy** — do not push. Report the in-flight build(s) and tell the user to wait for them to finish (or cancel them), then re-run `/deploy`. Exit 0 ⇒ clear to proceed. (If `heroku run` itself can't start a one-off dyno, treat that as an infra error and surface it — don't assume clear.)

Gate: toolchain present + Heroku authed + no active collection builds on prod. Otherwise stop with instructions.

## Stage 1 — Static analysis (lint · format · security · complexity · deps)

Run these; react per rule 2/3.

1. **Format** — `./.venv/bin/ruff format --check .`. If it would reformat, run `./.venv/bin/ruff format .` and count files changed.
2. **Lint** — `./.venv/bin/ruff check .`. Auto-fix with `./.venv/bin/ruff check --fix .`, then re-run to confirm clean. Ruff's `S` rules already cover Bandit-style security; surface anything not auto-fixed.
3. **Templates** — `./.venv/bin/djlint templates/ --profile=django`. Fix real issues (the repo intentionally ignores a set of rules via `pyproject.toml`); don't fight configured ignores.
4. **Dependency CVEs** — `./.venv/bin/pip-audit -r requirements.txt`. If a vulnerable package has a safe fixed version, bump it in `requirements.txt` (and `requirements-dev.txt` if relevant) and re-audit. If the only fix is risky/major, **stop and surface it**.
5. **Qlty aggregate** — `qlty check --all` (bandit, osv-scanner, trivy, trufflehog, radarlint). Triage:
   - **trufflehog (secrets)** → hard stop. A real leaked secret must never be committed/deployed; surface immediately.
   - **bandit / osv / trivy (security + vulns)** → blocking; fix or surface.
   - **radarlint (complexity/maintainability)** → advisory; capture the top offenders for the report.
   - Complexity snapshot (advisory): `qlty metrics --all` if available — note any high-complexity hotspots. If `qlty check` errors out on setup, fall back to the individual tools and say so.

Gate: all blocking checks clean. Advisory findings are recorded, not blocking.

## Stage 2 — Test suite

- Run the full suite with the coverage gate: `./.venv/bin/pytest --cov`.
- Also run the CI guards: `./.venv/bin/python scripts/check_test_assertions.py` (no-assertion guard) and `./.venv/bin/python manage.py makemigrations --check --dry-run` (no un-generated migrations).
- On **any** failure: read the failure, decide whether the **code** is wrong (fix the code) or the **test expectation** is wrong (fix the test — only when it's genuinely a stale/incorrect expectation, never to mask a real regression). Re-run until green (rule 1's 3-try cap).
- The coverage gate (`fail_under` in `pyproject.toml`) must pass on its own terms — do not lower it.

Gate: 100% of tests pass, coverage gate satisfied, both guards clean.

## Stage 3 — CLAUDE.md sync

Review the project instructions against what actually changed this deploy, and update them so they stay true.

- Read `CLAUDE.md` (project root) fully.
- Determine what changed: `git diff --stat` of the working tree plus `git log --oneline -15` for recent direction. Focus on changes that affect the *documented* facts — conventions, architecture decisions, tooling, workflows, data-model rules, "what's built vs pending" status lines.
- Edit `CLAUDE.md` to match reality: **add** newly-established conventions/tooling/decisions, **update** status lines that have moved (e.g. "not built yet" → "built"), and **remove** guidance that's now wrong or obsolete. Preserve the file's voice, structure, and the hard rules (e.g. the UTC/timezone mandate) unless they genuinely changed.
- Be conservative and precise — only change what the code/commits actually justify. Do not invent conventions. If nothing meaningful changed, say so and leave the file untouched.
- Summarize the edits (added / updated / removed) for the report.

Gate: none (this stage never blocks the deploy) — but its edits are included in the commit below.

## Stage 4 — Commit & push to GitHub

- `git add -A` (includes every fix from Stages 1–2 and the CLAUDE.md edits).
- Show a `git diff --cached --stat` summary so it's clear what's shipping.
- Commit with the message from `$ARGUMENTS`, or write a concise, accurate one from the diff (Conventional Commits style, e.g. `feat: …`, `fix: …`, `test: …`, `chore: …`). Obey rule 5 (no Claude/Anthropic/AI, no session trailer).
- If nothing is staged (clean tree), skip the commit and note "nothing to commit" — you may still redeploy the current `HEAD`.
- Push: `git push origin <current-branch>`.

Gate: push to `origin` succeeds.

If `--skip-heroku` was passed, **stop here** and go to the report (mark Heroku/Health as “skipped”).

## Stage 5 — (reserved)

## Stage 6 — Deploy to Heroku + verify live

**No confirmation prompt.** The user has delegated the go/no-go decision — do **not** ask GO/NO-GO. Print a compact pre-flight for transparency (target app + URL, branch, commit SHA + subject, `--stat` of what's shipping, and the reminder that the release phase will run migrations), then **proceed automatically** — *unless* an earlier stage surfaced a blocking problem you couldn't resolve (rule 1/3), in which case stop and report instead of pushing. This is the one irreversible step, so still exercise judgment: if anything looks genuinely unsafe to ship, hold and surface it rather than pushing.

Then:

1. **Deploy:** `git push heroku <current-branch>:main`. Stream/inspect the output. The **release phase runs migrations**; watch for a failed release or build error.
   - Build/release failure → read the Heroku output + `heroku logs -a cinebrats -n 100`, fix the cause (rule 1/3), re-commit if needed, and redeploy. If it can't be fixed confidently, stop and surface it.
2. **Release status:** `heroku releases -a cinebrats -n 1` — confirm the newest release is the one you just pushed and it isn't in a failed state.
3. **Dynos:** `heroku ps -a cinebrats` — confirm the `web` dyno is `up`.
4. **HTTP health** (curl's own retry handles dyno warm-up — do **not** use shell `sleep`):
   - Status: `curl -sS -o /dev/null -w "%{http_code}" --retry 6 --retry-all-errors --retry-delay 5 --max-time 30 https://cinebrats.com/` → expect **200**. (Through Cloudflare — the herokuapp origin URL is locked and returns 403 directly.)
   - Render signature: `curl -sS --max-time 30 https://cinebrats.com/ | grep -q CineBrats` → must find `CineBrats` in the HTML. A 200 whose body is a Heroku error/maintenance page (no signature) is a **failed** health check, not a pass.
   - **Origin lockdown:** `curl -sS -o /dev/null -w "%{http_code}" --max-time 30 https://cinebrats-377693e7cf40.herokuapp.com/` → expect **403**. This hits the Heroku origin **directly** (bypassing Cloudflare, so no `X-Origin-Verify` header); `OriginVerifyMiddleware` must deny it. A **200** means the lockdown is OFF — the `ORIGIN_SHARED_SECRET` config var is unset, or the Cloudflare Transform Rule / secret drifted. **Advisory, not blocking** (the site still works via Cloudflare; the origin is just exposed): report it as ⚠️ and tell the user to re-set `ORIGIN_SHARED_SECRET` and confirm the Cloudflare "Origin verify header" Transform Rule still injects the matching value.
5. **Log scan:** `heroku logs -a cinebrats -n 150` — scan for boot/runtime errors (`H10`, `H14`, `R10`, tracebacks, `at=error`). Clean ⇒ healthy.
6. **Canon-integrity check (orphan films):** `heroku run --no-tty -a cinebrats -- python manage.py prune_orphan_films --check`. Runs read-only against prod and **exits non-zero if any *unflagged* orphan exists** — a film in zero collections that isn't flagged `orphaned_via_campaign` (per CLAUDE.md, films are never deleted; a campaign-orphaned film is flagged + excluded and is fine, but an unflagged orphan — e.g. from an admin collection-delete — needs review). Treat a non-zero exit as **advisory, not blocking** (data issue, not a code regression): report the count in ⑧ and tell the user to resolve each by **re-adding the film to a collection** (the command never deletes anything). Exit 0 ⇒ canon clean.
7. **Config-completeness check:** `heroku run --no-tty -a cinebrats -- python manage.py check_config --check`. Runs read-only against prod (post-migrate, so this deploy's seeds are already applied) and **exits non-zero if any `seeded` config item is missing** — a Setting/Prompt/Scoring-weights/Reason/Profile-question/FAQ row that a migration should have created but didn't land. `env` items (per-environment secrets — LLM API keys) are reported but **never fail** the gate (they're legitimately blank in a fresh environment until you set them). Treat a non-zero exit as **advisory, not blocking** (config issue, not a code regression): report the counts in ⑨ and tell the user to resolve each (seeded → investigate the migration + re-run; env → paste the key in `/admin` → LLMs). Exit 0 ⇒ all seeded config present. (Single source of truth: `ops/config_manifest.py`; same data drives the `/admin` → **Config Health** page.)
8. **Canon rules check (features only, every film has a Watch Guide):** `heroku run --no-tty -a cinebrats -- python manage.py check_canon_films --check`. Read-only against prod. **Read the `CANON_SHORTS=<n>` and `CANON_NO_GUIDE=<n>` lines, never the exit code** (`heroku run` always exits 0); if either line is absent the check did not run. A non-zero count is **advisory, not blocking** (a data issue, not a code regression): report it as ⚠️ with the films the command names. A short is resolved by removing it from its collections through `/admin` → Films (never by deleting the film); a missing guide by `write_watch_guides --write`, or `--film <tmdb_id>` for one the model declined. `CANON_RUNTIME_UNKNOWN=<n>` is informational — `refresh_tmdb --missing-runtime` fills those in.

**If health fails after deploy:** the previous release is recoverable with `heroku rollback -a cinebrats`. Do **not** roll back automatically — surface the failure, recommend the rollback, and ask before executing it (it's a prod action).

Gate: release succeeded, web dyno up, `/`→200 with the `CineBrats` render signature, no error signatures in logs. (The orphan-film, config-completeness **and** canon-rules checks are advisory — they never block; each only adds a ⚠️ + follow-up to the report.)

---

## Final report (always print this)

End with a concise, scannable per-stage report. Use ✅ (clean), ⚠️ (advisory / fixed-with-changes), ❌ (failed/blocked), ⤼ (skipped). Include the concrete numbers.

```
━━━ CINEBRATS DEPLOY REPORT ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
App: cinebrats · Branch: <branch> · <UTC timestamp>

① Preflight   <status>  <branch, tools, heroku auth>
② Static      <status>  ruff(<fixed> fixed) · djlint · qlty(<sec findings>) · pip-audit(<CVEs>) · complexity(<hotspots>)
③ Tests       <status>  <N passed / M> · coverage <pct>% (gate <floor>%) · guards ok
④ CLAUDE.md   <status>  +<added> ~<updated> -<removed>  (or “no change”)
⑤ GitHub      <status>  <short-sha> "<subject>" → origin/<branch>
⑥ Heroku      <status>  release v<N> · migrate ok · web up
⑦ Health      <status>  / → <code> · body 'CineBrats' ✓ · origin direct → 403 (locked) · logs clean
⑧ Canon       <status>  unflagged orphan films: <count> (0 = clean; >0 ⚠️ re-add each to a collection)
⑨ Config      <status>  seeded missing: <count> (0 = all present; >0 ⚠️ a migration didn't land) · env not set: <count> (per-env secrets)

Result: <🟢 LIVE | 🟡 SHIPPED w/ warnings | 🔴 BLOCKED>
Prod: https://cinebrats-377693e7cf40.herokuapp.com/
<one line: anything the user should know / follow up on>
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

For each stage that was ⚠️/❌, add a short bullet under the box: what happened, what you did about it, and any residual follow-up. Keep the whole report tight — it's a status readout, not a transcript.
