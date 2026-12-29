#!/usr/bin/env bash
# A throwaway server for live checks: `make live-stack` starts one, `make live-stack-down`
# removes it. Several can run at once: each has free ports, a Qdrant container and a folder
# of its own, where its data and log go. The API runs in that folder, so the repo's .env
# isn't read; settings come from the environment (LLM_MODEL=qwen2.5 make live-stack).
set -u
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=${TMPDIR:-/tmp}
tmp=${tmp%/}

# Stops and deletes one stack: the process and the container that its folder names.
down() {
  local dir=$1 pid port name
  if [[ ${dir##*/} != docrag-live.* || ! -f $dir/container ]]; then
    echo "$dir is not a folder of make live-stack" >&2
    return 2
  fi
  name=$(cat "$dir/container")
  if [ -f "$dir/pid" ]; then
    pid=$(cat "$dir/pid") port=$(cat "$dir/port")
    # The number may be another program's by now.
    if [[ $(ps -o command= -p "$pid") == *"api.main:app"*"--port $port"* ]]; then
      kill "$pid" 2>/dev/null
      for _ in $(seq 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
      kill -9 "$pid" 2>/dev/null
    fi
  fi
  docker rm -f "$name" >/dev/null 2>&1
  if docker container inspect "$name" >/dev/null 2>&1; then
    echo "The container $name is still there; $dir is kept" >&2
    return 1
  fi
  rm -rf "$dir"
  echo "Removed $dir"
}

if [ "${1:-}" = down ]; then
  dirs=()
  for dir in "$tmp"/docrag-live.*; do [ -d "$dir" ] && dirs+=("$dir"); done
  if [ -n "${2:-}" ]; then
    down "$2"
  elif [ ${#dirs[@]} -eq 1 ]; then
    down "${dirs[0]}"
  elif [ ${#dirs[@]} -eq 0 ]; then
    echo "No stack is running"
  else
    echo "Several are running; name one: make live-stack-down DIR=<folder>" >&2
    printf '  %s\n' "${dirs[@]}" >&2
    exit 2
  fi
  exit
fi

began=$SECONDS
dir=$(mktemp -d "$tmp/docrag-live.XXXXXX") || exit 1
name=docrag-live-${dir##*.}
echo "$name" > "$dir/container"
fail() {
  echo "$1" >&2
  down "$dir" >&2
  exit 1
}
trap 'fail "Stopped"' INT TERM

# The Qdrant that docker-compose.yml pins, on a port Docker picks.
image=${QDRANT_IMAGE:-$(sed -n 's/.*QDRANT_IMAGE:-\([^}]*\)}.*/\1/p' "$root/docker-compose.yml" | head -1)}
docker run -d --rm --name "$name" -p 127.0.0.1::6333 "$image" > "$dir/docker.log" 2>&1 \
  || fail "Qdrant did not start: $(tail -3 "$dir/docker.log")"
qdrant=http://$(docker port "$name" 6333/tcp | head -1)
for _ in $(seq 120); do curl -fs -m 2 "$qdrant/readyz" >/dev/null && break; sleep 0.25; done
curl -fs -m 2 "$qdrant/readyz" >/dev/null || fail "Qdrant did not answer: $(docker logs "$name" 2>&1 | tail -5)"

# Python itself, not `uv run`: the process stopped later has to be the server.
python=$(uv run --project "$root" python -c 'import sys; print(sys.executable)') || fail "uv run failed"
port=$("$python" -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
echo "$port" > "$dir/port"
cd "$dir" || exit 1
export FASTEMBED_CACHE_PATH=${FASTEMBED_CACHE_PATH:-$HOME/.cache/fastembed}
LITELLM_MODE=PRODUCTION QDRANT_URL=$qdrant PYTHONDONTWRITEBYTECODE=1 nohup "$python" -m uvicorn \
  --app-dir "$root" api.main:app --host 127.0.0.1 --port "$port" > "$dir/api.log" 2>&1 < /dev/null &
pid=$!
echo "$pid" > "$dir/pid"

url=http://127.0.0.1:$port
give_up=$((SECONDS + ${LIVE_STACK_TIMEOUT:-180}))
while :; do
  body=$(curl -s -m 5 "$url/health/ready")
  # Before its answer counts: another program could have taken the port.
  kill -0 "$pid" 2>/dev/null || fail "The server stopped. The end of its log:
$(tail -30 "$dir/api.log")"
  [[ -n $body && $body != *'"status":"warming"'* ]] && break
  [ $SECONDS -lt $give_up ] || fail "No answer in time. The end of its log:
$(tail -30 "$dir/api.log")"
  sleep 0.5
done
trap - INT TERM
if [[ $body == *'"status":"ok"'* ]]; then
  echo "Ready in $((SECONDS - began))s: $url"
else
  echo "Up in $((SECONDS - began))s, but something is missing: $url"
  echo "  $body"
fi
echo "Log:    $dir/api.log"
echo "Remove: make live-stack-down DIR=$dir"
