#!/usr/bin/env bash
# S-05 compose-stack check. scripts/verify.sh can call this script.
#
# Two client addresses through the repo's nginx.conf get separate login
# buckets. A forged X-Forwarded-For from one client does not open another.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COMPOSE="$ROOT/scripts/proxy_rate_limit/compose.yml"
PROJECT="cortex-s05-rl"

cd "$ROOT"

grep -q 'proxy_set_header X-Forwarded-For $remote_addr;' frontend/nginx.conf
if grep -q 'proxy_add_x_forwarded_for' frontend/nginx.conf; then
  echo "nginx.conf still appends X-Forwarded-For" >&2
  exit 1
fi
grep -q -- '--proxy-headers' Dockerfile
grep -q -- '--forwarded-allow-ips' Dockerfile
grep -q 'CORTEX_TRUST_PROXY_HEADERS: "1"' release/compose.yml

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required to run the proxy rate-limit stack" >&2
  exit 2
fi

cleanup() {
  docker compose -p "$PROJECT" -f "$COMPOSE" down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT

# Drop a previous stack so a reloaded nginx.conf and empty limiter are what we measure.
cleanup
trap cleanup EXIT

docker compose -p "$PROJECT" -f "$COMPOSE" up -d --build --wait

post() {
  local service="$1"
  local username="$2"
  local forged="${3:-}"
  docker compose -p "$PROJECT" -f "$COMPOSE" exec -T "$service" \
    python /exercise.py "http://nginx:8080/api/v1/auth/token" "$username" "$forged"
}

field() {
  printf '%s' "$1" | cut -f"$2"
}

line="$(post client-a "a@example.com" "198.51.100.99")"
status="$(field "$line" 1)"
key_a="$(field "$line" 2)"
xff_a="$(field "$line" 3)"
test "$status" = "401"
case "$xff_a" in
  *198.51.100.99*)
    echo "nginx forwarded a forged X-Forwarded-For: $xff_a" >&2
    exit 1
    ;;
esac
test -n "$key_a"
test "$key_a" = "$xff_a"

line="$(post client-b "b@example.com" "198.51.100.50")"
status="$(field "$line" 1)"
key_b="$(field "$line" 2)"
xff_b="$(field "$line" 3)"
test "$status" = "401"
case "$xff_b" in
  *198.51.100.50*)
    echo "nginx forwarded a forged X-Forwarded-For: $xff_b" >&2
    exit 1
    ;;
esac
test "$key_a" != "$key_b"

for _ in 1 2 3 4 5 6 7 8 9; do
  line="$(post client-a "a@example.com")"
  test "$(field "$line" 1)" = "401"
done

line="$(post client-a "a@example.com" "203.0.113.77")"
test "$(field "$line" 1)" = "429"

line="$(post client-a "fresh@example.com" "203.0.113.88")"
test "$(field "$line" 1)" = "429"

line="$(post client-b "b@example.com" "198.51.100.51")"
test "$(field "$line" 1)" = "401"

echo "proxy rate limit: separate client buckets; forged X-Forwarded-For ignored"
