#!/usr/bin/env bash
# pre-push guard — refuse to push to the Heroku remote while an AI collection
# build is running on prod. A deploy restarts the web dyno, which kills any
# in-flight build (they run in-process on the web dyno; no worker/queue).
#
# This enforces at PUSH time what /deploy's Stage 0 only checks procedurally,
# so a raw `git push heroku` can't bypass it. Override (only when certain):
#     git push --no-verify
#
# Runs via the pre-commit framework's pre-push stage, which sets
# PRE_COMMIT_REMOTE_NAME / PRE_COMMIT_REMOTE_URL for the target remote.
# The prod app can be overridden for testing with CB_HEROKU_APP.
set -uo pipefail

app="${CB_HEROKU_APP:-cinebrats}"
remote="${PRE_COMMIT_REMOTE_NAME:-}"
url="${PRE_COMMIT_REMOTE_URL:-}"

# Only guard the Heroku remote; every other push (e.g. origin) passes through.
case "$remote $url" in
  *heroku*) ;;
  *) exit 0 ;;
esac

if ! command -v heroku >/dev/null 2>&1; then
  echo "pre-push: heroku CLI not found — can't verify prod build state; blocking to be safe (override: git push --no-verify)." >&2
  exit 1
fi

echo "pre-push: checking prod ($app) for in-flight AI collection builds…" >&2
out="$(heroku run --no-tty -a "$app" -- python manage.py active_builds 2>&1)"
rc=$?
if [ "$rc" -eq 0 ]; then
  echo "pre-push: no active builds — deploy allowed." >&2
  exit 0
fi

echo "pre-push: BLOCKED — a deploy now would kill an in-flight build (or prod couldn't be checked):" >&2
echo "$out" | grep -iE "in flight|build #" >&2 || echo "$out" | tail -5 >&2
echo "Wait for the build to finish (or cancel it in /admin → collections), then push again." >&2
echo "Override with 'git push --no-verify' only if you are certain no build is running." >&2
exit 1
