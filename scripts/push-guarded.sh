#!/usr/bin/env bash
# Push a data branch only after the privacy guard passes on the tree that
# will be published. A failed push is retried with pull --rebase. The guard
# runs again before every later push, including the retry after that rebase.
# If the guard fails or cannot run, this script stops and does not push.
#
# Usage:
#   scripts/push-guarded.sh --root DIR --guard SCRIPT --refspec HEAD:BRANCH
#     [--remote origin] [--attempts 5] [--sleep-base 5]
set -euo pipefail

root=""
guard=""
remote="origin"
refspec=""
attempts=5
sleep_base=5

while [ $# -gt 0 ]; do
  case "$1" in
    --root) root="${2:-}"; shift 2 ;;
    --guard) guard="${2:-}"; shift 2 ;;
    --remote) remote="${2:-}"; shift 2 ;;
    --refspec) refspec="${2:-}"; shift 2 ;;
    --attempts) attempts="${2:-}"; shift 2 ;;
    --sleep-base) sleep_base="${2:-}"; shift 2 ;;
    *)
      echo "push-guarded: unknown argument" >&2
      exit 2
      ;;
  esac
done

if [ -z "$root" ] || [ ! -d "$root" ]; then
  echo "push-guarded: --root needs a directory" >&2
  exit 2
fi
if [ -z "$refspec" ]; then
  echo "push-guarded: --refspec is required" >&2
  exit 2
fi
if [ -z "$guard" ] || [ ! -f "$guard" ] || [ ! -r "$guard" ]; then
  echo "privacy guard is missing; not publishing" >&2
  exit 1
fi

branch="${refspec#HEAD:}"
if [ -z "$branch" ] || [ "$branch" = "$refspec" ]; then
  echo "push-guarded: --refspec must be HEAD:BRANCH" >&2
  exit 2
fi

cd "$root"

run_guard() {
  if ! bash "$guard" --root "$root"; then
    echo "privacy guard failed; not publishing" >&2
    exit 1
  fi
}

i=1
while [ "$i" -le "$attempts" ]; do
  run_guard
  if git push "$remote" "$refspec"; then
    exit 0
  fi
  if [ "$i" -eq "$attempts" ]; then
    echo "Push failed after rebase retries. No force-push was used." >&2
    exit 1
  fi
  echo "push conflict, retry $i"
  sleep $((i * sleep_base))
  if ! git pull --rebase "$remote" "$branch"; then
    git rebase --abort >/dev/null 2>&1 || true
    echo "could not rebase onto ${branch}" >&2
    exit 1
  fi
  i=$((i + 1))
done

echo "Push failed after rebase retries. No force-push was used." >&2
exit 1
