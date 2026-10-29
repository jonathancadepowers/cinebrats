# /wt — bootstrap a CineBrats git worktree

Set up (or re-sync) a git worktree so a parallel Claude Code instance can work in
it without colliding with your other checkouts. Two modes, auto-detected:

- **Create mode** — run from your MAIN checkout with a name (`/wt community-page`):
  creates a new sibling worktree on a new branch, then fully bootstraps it.
- **Bootstrap mode** — run inside an existing worktree with no name: sets up (or
  re-syncs) *this* worktree.

Everything is **idempotent** — safe to re-run. Do NOT ask the user to confirm each
step; just do the work, react to failures, and end with the report. The only hard
stops are the guards in Step 1.

## Parse `$ARGUMENTS`
- A bare word → the worktree/branch **name** (create mode). Sanitize display but
  keep the raw for the branch. If empty and you're in the main checkout, you can't
  create anything — see Step 1.

---

## Step 1 — Locate the worktree + main checkout (and pick the mode)

- `git rev-parse --is-inside-work-tree` must print `true`. If not, **stop**: "Not
  inside a git repository — cd into your CineBrats checkout (or a worktree) first."
- MAIN checkout root: `main="$(cd "$(dirname "$(git rev-parse --git-common-dir)")" && pwd)"`.
- This checkout root: `here="$(git rev-parse --show-toplevel)"`.
- Repo name (for naming): `repo="$(basename "$main")"` (e.g. `cinebrats`).
- Decide the mode:
  - If `here` != `main` → **bootstrap mode** (you're in a linked worktree). A name
    argument, if given, only overrides the DB/port suffix.
  - If `here` == `main`:
    - With a name → **create mode**: `git worktree add "$(dirname "$main")/${repo}-<name>" -b <name>`, then set `here` to that new path and continue the steps below against it. (If the branch already exists, use `git worktree add <path> <name>` without `-b`.)
    - Without a name → **stop** and explain: "You're in your main checkout. Either pass a name to create a worktree (`/wt my-feature`), or cd into an existing worktree and re-run."
- Capture the branch: `branch="$(git -C "$here" rev-parse --abbrev-ref HEAD)"`.
- Sanity: if `$here` has no `manage.py` or `requirements.txt`, this isn't the
  CineBrats project — do only the generic bits (Steps 3–4) and say so in the report.

**Never modify the MAIN checkout's `.env` or its database.** All writes below target `$here` only.

## Step 2 — Copy the gitignored essentials from main

`.claude/commands/` is tracked in git, so a fresh worktree already has the slash
commands (`/deploy`, `/wt`, …) — nothing to copy there. But `.env` is gitignored,
so copy it from `$main` when absent in `$here` (never overwrite):
- `.env` — `cp "$main/.env" "$here/.env"` if `$here/.env` is missing and `$main/.env` exists.
- If `$main/.claude/settings.local.json` exists (gitignored personal overrides) and
  `$here` lacks it, copy that one file too.

## Step 3 — Python environment

**Share the main venv by symlink** — it's the interpreter + packages and is
path-independent, so a worktree on the same repo runs fine against it, the deps
are guaranteed identical to main, and it's instant (a fresh `pip install` can also
fail here — `requirements-dev.txt` pins versions the clean index can't fetch).
- If `$here/.venv` is missing: `ln -s "$main/.venv" "$here/.venv"`.
- Verify: `"$here/.venv/bin/python" -c "import django, pytest"` — must succeed.
- **Only if** you're deliberately changing dependencies on this branch: replace the
  symlink with a real venv (`rm "$here/.venv"; python3 -m venv "$here/.venv"; "$here/.venv/bin/pip" install -r "$here/requirements.txt" -r "$here/requirements-dev.txt"`) so the two don't share site-packages.
- **Install the git hooks** (idempotent; worktrees share the common `.git/hooks`):
  `cd "$here" && "$here/.venv/bin/pre-commit" install && "$here/.venv/bin/pre-commit" install --hook-type pre-push`.
  The `pre-push` hook (`scripts/pre_push_active_builds.sh`) refuses a push to the
  `heroku` remote while an AI collection build is running on prod — so a deploy
  can't restart the dyno and kill it.

## Step 4 — Give this worktree its OWN Postgres database

The whole point: migrations and the dev server must not hit the shared `cinebrats_db`.
- Read from `$here/.env`: `DATABASE_NAME` and `DATABASE_USER` (`grep -E '^DATABASE_NAME=' "$here/.env" | cut -d= -f2-`, same for user).
- **Guard:** if `$here/.env` has an *uncommented* `DATABASE_URL=…` line, it overrides
  `DATABASE_NAME` on this project — WARN, skip the DB steps, and tell the user to
  point `DATABASE_URL` at a per-worktree database themselves.
- Compute a unique db name from the branch (fallback to the worktree dir basename):
  `suffix="$(echo "$branch" | tr -cs 'a-zA-Z0-9' '_' | tr 'A-Z' 'a-z' | sed 's/^_*//;s/_*$//')"`,
  then `db="${repo}_${suffix}"`.
- Rewrite `DATABASE_NAME` in `$here/.env` to `$db` **only if it's still the shared
  default** (`cinebrats_db`) — if it's already worktree-specific, leave it. Use a
  precise line replace (e.g. `sed -i '' -E "s/^DATABASE_NAME=.*/DATABASE_NAME=${db}/" "$here/.env"` on macOS).
- Create the database if it doesn't exist:
  `createdb -h "$DATABASE_HOST" -p "$DATABASE_PORT" -O "$DATABASE_USER" "$db"` (host/port from `.env` —
  the dev server listens on **5433**, not the default; `createdb`/`psql` live in
  `/opt/homebrew/opt/postgresql@17/bin/`) — tolerate an "already exists" error. If
  `createdb` fails on privileges, try `psql -h "$DATABASE_HOST" -p "$DATABASE_PORT" -c "CREATE DATABASE \"$db\" OWNER \"$DATABASE_USER\";"`
  and, if that also fails, surface the exact error + a one-line manual fix rather
  than pretending it worked.
- Apply migrations: `"$here/.venv/bin/python" "$here/manage.py" migrate`.

## Step 5 — Suggest a free dev-server port

- Main uses `8003`. Suggest `8003 + (worktree_index)` where index = position of this
  worktree in `git worktree list` (main = 0). Verify it's free with `lsof -i :<port>`
  (empty = free); bump by 1 until free.

## Step 6 — Report

Print a tight summary:
```
Worktree ready: <here>
  Branch:     <branch>
  Database:   <db>  (isolated; migrations applied)
  Python:     .venv → shared with main (django + pytest importable)
  Run it:     ./.venv/bin/python manage.py runserver 0.0.0.0:<port>
```
Then two reminders: **deploy only from your main checkout** (never run `/deploy`
from two worktrees at once); and if two branches both add a `catalog/00XX`
migration, regenerate one with `makemigrations` after you merge.

If you were in **create mode**, finish with the exact next step:
`cd <here> && claude`  — open a fresh Claude Code instance there.
