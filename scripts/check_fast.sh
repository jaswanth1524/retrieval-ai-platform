#!/usr/bin/env bash
# Every check of `make check`, plus the browser tests, side by side (`make check-fast`).
#
# One line per check as it ends, each check's whole output in a file of its own, and for a
# failed one the lines that name what failed. Exits 1 if any check failed. All of them run
# to the end: one failure doesn't hide the next. The logs go when all passed, unless
# CHECK_LOGS says where to keep them.
#
# The browser tests start when the UI's unit tests are done, which use every core. They
# build into a folder of their own: api/main.py serves frontend/dist when it exists, so a
# backend test could meet a half-written build there.
set -u
cd "$(dirname "$0")/.." || exit 2

tmp=${TMPDIR:-/tmp}
made="" # the folder made here, to remove
if [ -n "${CHECK_LOGS:-}" ]; then
  logs=$CHECK_LOGS
else
  made=$(mktemp -d "${tmp%/}/docrag-check.XXXXXX") || exit 2
  logs=$made
fi
port=${E2E_PORT:-4173} # frontend/playwright.config.ts
mkdir -p "$logs" && rm -f "$logs"/*.status

if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
  echo "Port $port is taken: the browser tests would test what runs there. Stop it first, or set E2E_PORT." >&2
  exit 2
fi

names=()
groups=()

# start NAME COMMAND...: in the background, in a process group of its own.
set -m
start() {
  local name=$1
  shift
  names+=("$name")
  {
    began=$SECONDS
    "$@" >"$logs/$name.log" 2>&1 </dev/null
    echo "$? $((SECONDS - began))" >"$logs/$name.part"
    mv "$logs/$name.part" "$logs/$name.status" # whole, or not there
  } &
  groups+=($!)
}

# Stopped (Ctrl-C) or done: nothing keeps running.
stop() {
  local group
  for group in "${groups[@]}"; do
    # The process alone, should the system have refused it a group.
    kill -TERM -- "-$group" 2>/dev/null || kill -TERM "$group" 2>/dev/null
  done
}
trap stop EXIT
trap 'exit 130' INT TERM

frontend() { (cd frontend && npm "$@"); }

# What a failed check's log says about it, for pytest, vitest and Playwright; else its end.
what_failed() {
  grep -E '^(FAILED|ERROR) |^ *FAIL |^ +[0-9]+\) \[' "$1" | sort -u | head -20 | grep . || tail -n 15 "$1"
}

export NO_COLOR=1
start backend-tests make test
start backend-lint make lint
start cli-smoke make cli-smoke
start eval-datasets make validate-evals
start backend-audit make audit
start frontend-tests frontend run test:coverage
start frontend-types frontend run typecheck:tests
start frontend-lint frontend run lint
start frontend-audit frontend audit --omit=dev --audit-level=high

failed=()
reported=" "
browser=waiting
echo "Logs: $logs"
while :; do
  left=0
  for name in "${names[@]}"; do
    case $reported in *" $name "*) continue ;; esac
    if [ ! -f "$logs/$name.status" ]; then
      left=1
      continue
    fi
    read -r code seconds <"$logs/$name.status"
    reported="$reported$name "
    if [ "$code" -eq 0 ]; then
      printf 'ok      %-15s %4ss\n' "$name" "$seconds"
    else
      printf 'FAILED  %-15s %4ss  %s\n' "$name" "$seconds" "$logs/$name.log"
      what_failed "$logs/$name.log" | sed 's/^/        /'
      failed+=("$name")
    fi
  done
  if [ $browser = waiting ] && [ -f "$logs/frontend-tests.status" ]; then
    browser=started
    start build-and-e2e env "E2E_OUT_DIR=$logs/dist" make e2e
    continue
  fi
  [ $left -eq 0 ] && break
  sleep 0.3
done

if [ ${#failed[@]} -gt 0 ]; then
  echo "${#failed[@]} of ${#names[@]} failed after ${SECONDS}s: ${failed[*]}"
  exit 1
fi
echo "All ${#names[@]} checks passed in ${SECONDS}s."
[ -z "$made" ] || rm -rf "$made"
