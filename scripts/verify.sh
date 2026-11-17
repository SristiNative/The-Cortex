#!/usr/bin/env bash
# One-command harness for a fresh VM or a CI runner.
#
# Disposable Postgres (Docker when the daemon is up, otherwise a private
# initdb cluster) then migrations, backend gates, frontend gates, the API and
# UI on loopback, the smoke script, and Playwright. One table on stdout and a
# .evidence/<run>/ directory (gate logs, Playwright traces and video).
#
# mypy is strict and blocking on the three security-critical modules, and
# report-only on the rest of api/ core/ db/, matching the CI job. A report-only
# finding is ISSUES in the table and does not fail the run.
#
# Usage: scripts/verify.sh
set -euo pipefail

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  echo "Usage: scripts/verify.sh"
  echo "Disposable Postgres, migrations, backend and frontend gates, loopback API and UI, smoke, Playwright."
  echo "Writes .evidence/<run>/ and prints a pass/fail table. Exits 0 only when every blocking gate passes."
  exit 0
fi
if [[ $# -gt 0 ]]; then
  echo "verify.sh: unexpected argument: $1" >&2
  exit 2
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
# Child shells (frontend gates, Playwright) read these. They are paths, not secrets.
export ROOT

RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$$"
EVIDENCE="$ROOT/.evidence/$RUN_ID"
export EVIDENCE
mkdir -p "$EVIDENCE/logs" "$EVIDENCE/playwright"

FAILED=0
TABLE_DONE=0
ROWS=()
API_PID=""
UI_PID=""
PGDATA=""
PG_BIN=""
DOCKER_PG=""
PG_MODE=""
PGPORT=""
PG_PASSWORD=""
JWT_SECRET=""

finish() {
  local status=$?
  stop_services
  if [[ "$TABLE_DONE" -eq 0 ]]; then
    print_table || true
  fi
  if [[ "$FAILED" -ne 0 ]]; then
    status=1
  fi
  exit "$status"
}
trap finish EXIT

record() {
  ROWS+=("$1"$'\t'"$2"$'\t'"$3")
}

# date +%s is whole seconds. A gate that finishes inside that window is not zero work.
format_elapsed() {
  if [[ "$1" -eq 0 ]]; then
    printf '<1'
  else
    printf '%s' "$1"
  fi
}

print_table() {
  TABLE_DONE=1
  local summary="$EVIDENCE/summary.txt"
  {
    echo "verify.sh ${RUN_ID}"
    echo "postgres-mode ${PG_MODE:-unset}"
    printf '%-14s %-8s %s\n' GATE RESULT SECONDS
    printf '%-14s %-8s %s\n' -------------- -------- -------
    local i row name result seconds
    for ((i = 0; i < ${#ROWS[@]}; i++)); do
      row="${ROWS[$i]}"
      IFS=$'\t' read -r name result seconds <<<"$row"
      printf '%-14s %-8s %s\n' "$name" "$result" "$seconds"
    done
    printf '%-14s %-8s %s\n' -------------- -------- -------
    if [[ "$FAILED" -eq 0 ]]; then
      printf '%-14s %-8s\n' OVERALL PASS
    else
      printf '%-14s %-8s\n' OVERALL FAIL
    fi
    printf 'evidence       %s\n' "$EVIDENCE"
  } | tee "$summary"
}

run_gate() {
  local name="$1"
  shift
  local log="$EVIDENCE/logs/${name}.log"
  local start now elapsed rc
  start=$(date +%s)
  set +e
  "$@" >"$log" 2>&1
  rc=$?
  set -e
  now=$(date +%s)
  elapsed="$(format_elapsed "$((now - start))")"
  if [[ "$rc" -eq 0 ]]; then
    record "$name" PASS "$elapsed"
    echo "PASS  ${name}  (${elapsed}s)"
    return 0
  fi
  record "$name" FAIL "$elapsed"
  FAILED=1
  echo "FAIL  ${name}  (${elapsed}s)  ${log}" >&2
  tail -n 40 "$log" >&2 || true
  return 1
}

# Exit 1 from mypy means type findings. That stays visible and does not fail
# the run. Any other non-zero (crash, bad args) is a real gate failure.
run_report_gate() {
  local name="$1"
  shift
  local log="$EVIDENCE/logs/${name}.log"
  local start now elapsed rc
  start=$(date +%s)
  set +e
  "$@" >"$log" 2>&1
  rc=$?
  set -e
  now=$(date +%s)
  elapsed="$(format_elapsed "$((now - start))")"
  if [[ "$rc" -eq 0 ]]; then
    record "$name" PASS "$elapsed"
    echo "PASS  ${name}  (${elapsed}s)"
    return 0
  fi
  if [[ "$rc" -eq 1 ]]; then
    record "$name" ISSUES "$elapsed"
    echo "ISSUES  ${name}  (${elapsed}s, report-only)"
    return 0
  fi
  record "$name" FAIL "$elapsed"
  FAILED=1
  echo "FAIL  ${name}  (${elapsed}s)  ${log}" >&2
  tail -n 40 "$log" >&2 || true
  return 1
}

skip_gate() {
  record "$1" SKIP 0
  FAILED=1
  echo "SKIP  $1"
}

stop_group() {
  local pid="$1"
  [[ -n "$pid" ]] || return 0
  if kill -0 "$pid" 2>/dev/null; then
    kill -- "-${pid}" 2>/dev/null || kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
}

stop_services() {
  stop_group "$UI_PID"
  UI_PID=""
  stop_group "$API_PID"
  API_PID=""
  if [[ -n "$DOCKER_PG" ]]; then
    docker rm -f "$DOCKER_PG" >/dev/null 2>&1 || true
    DOCKER_PG=""
  fi
  if [[ -n "$PGDATA" && -d "$PGDATA" ]]; then
    if [[ -n "$PG_BIN" && -x "$PG_BIN/pg_ctl" ]]; then
      "$PG_BIN/pg_ctl" -D "$PGDATA" stop -m fast >/dev/null 2>&1 || true
    fi
    rm -rf "$PGDATA"
    PGDATA=""
  fi
}

ensure_toolchain() {
  command -v python3 >/dev/null 2>&1 || { echo "python3 is required" >&2; return 1; }
  command -v npm >/dev/null 2>&1 || { echo "npm is required" >&2; return 1; }
  command -v curl >/dev/null 2>&1 || { echo "curl is required" >&2; return 1; }
  if [[ ! -x "$ROOT/.venv/bin/python" ]]; then
    python3 -m venv "$ROOT/.venv"
  fi
  set +u
  # shellcheck disable=SC1091
  source "$ROOT/.venv/bin/activate"
  set -u
  if ! command -v ruff >/dev/null 2>&1 \
    || ! command -v bandit >/dev/null 2>&1 \
    || ! command -v mypy >/dev/null 2>&1 \
    || ! command -v pytest >/dev/null 2>&1 \
    || ! command -v uvicorn >/dev/null 2>&1 \
    || ! python -c "import fastapi, asyncpg" >/dev/null 2>&1; then
    python -m pip install --upgrade pip
    python -m pip install -e ".[dev]" -c "$ROOT/requirements.lock.txt"
  fi
  if [[ ! -d "$ROOT/frontend/node_modules" ]]; then
    npm ci --prefix "$ROOT/frontend"
  fi
}

have_docker() {
  command -v docker >/dev/null 2>&1 || return 1
  timeout 15 docker info >/dev/null 2>&1
}

find_pg_bin() {
  PG_BIN=""
  if [[ -n "${VERIFY_PG_BIN:-}" && -x "${VERIFY_PG_BIN}/initdb" ]]; then
    PG_BIN="$VERIFY_PG_BIN"
    return 0
  fi
  if [[ -x /usr/lib/postgresql/16/bin/initdb ]]; then
    PG_BIN=/usr/lib/postgresql/16/bin
    return 0
  fi
  local found
  found="$(find /usr/lib/postgresql -mindepth 2 -maxdepth 2 -type f -name initdb 2>/dev/null | head -n 1 || true)"
  if [[ -n "$found" ]]; then
    PG_BIN="$(dirname "$found")"
    return 0
  fi
  if command -v initdb >/dev/null 2>&1; then
    PG_BIN="$(dirname "$(command -v initdb)")"
    return 0
  fi
  return 1
}

install_native_postgres() {
  if ! command -v sudo >/dev/null 2>&1 || ! sudo -n true; then
    echo "PostgreSQL server binaries are missing and sudo is unavailable" >&2
    return 1
  fi
  sudo DEBIAN_FRONTEND=noninteractive apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq postgresql-16 postgresql-client-16
}

pick_port() {
  python3 - <<'PY'
import socket
import sys

reserved = {5432, 3000, 8000}
for _ in range(20):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    if port not in reserved:
        print(port)
        sys.exit(0)
sys.exit(1)
PY
}

export_migration_env() {
  export PGHOST=127.0.0.1
  export PGPORT
  export PGUSER=cortex
  export PGPASSWORD="$PG_PASSWORD"
  export PGDATABASE=cortex
}

export_app_env() {
  # Same password the migration script copies onto cortex_app. Hex only, so it
  # needs no URL encoding. Generated per run; never a committed credential.
  export DATABASE_URL="postgresql+asyncpg://cortex_app:${PG_PASSWORD}@127.0.0.1:${PGPORT}/cortex"
}

start_native_postgres() {
  if ! find_pg_bin; then
    install_native_postgres || return 1
    find_pg_bin || return 1
  fi
  command -v psql >/dev/null 2>&1 || { echo "psql is required" >&2; return 1; }
  PGDATA="$(mktemp -d "${TMPDIR:-/tmp}/cortex-verify-pg.XXXXXX")"
  local pwfile
  pwfile="$(mktemp)"
  chmod 600 "$pwfile"
  printf '%s\n' "$PG_PASSWORD" >"$pwfile"
  if ! "$PG_BIN/initdb" \
    --pgdata="$PGDATA" \
    --username=cortex \
    --pwfile="$pwfile" \
    --auth-local=trust \
    --auth-host=scram-sha-256 \
    --encoding=UTF8 \
    --locale=C; then
    rm -f "$pwfile"
    return 1
  fi
  rm -f "$pwfile"
  if ! "$PG_BIN/pg_ctl" -D "$PGDATA" -l "$EVIDENCE/logs/postgres-server.log" -w start \
    -o "-p ${PGPORT} -k ${PGDATA} -c listen_addresses=127.0.0.1"; then
    return 1
  fi
  if ! psql -h 127.0.0.1 -p "$PGPORT" -U cortex -d postgres -v ON_ERROR_STOP=1 \
    -c "CREATE DATABASE cortex OWNER cortex;"; then
    return 1
  fi
}

start_docker_postgres() {
  command -v psql >/dev/null 2>&1 || { echo "psql is required" >&2; return 1; }
  DOCKER_PG="cortex-verify-${RUN_ID}"
  docker rm -f "$DOCKER_PG" >/dev/null 2>&1 || true
  if ! docker run -d --name "$DOCKER_PG" \
    -e POSTGRES_USER=cortex \
    -e POSTGRES_PASSWORD="$PG_PASSWORD" \
    -e POSTGRES_DB=cortex \
    -p "127.0.0.1:${PGPORT}:5432" \
    postgres:16; then
    return 1
  fi
  local _
  for _ in $(seq 1 60); do
    if psql -h 127.0.0.1 -p "$PGPORT" -U cortex -d cortex -c "SELECT 1" >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  echo "docker postgres did not become ready" >&2
  docker logs "$DOCKER_PG" >&2 || true
  return 1
}

start_postgres() {
  local mode="${VERIFY_PG_MODE:-auto}"
  if [[ "$mode" == "auto" ]]; then
    if have_docker; then
      mode=docker
    else
      mode=native
    fi
  fi
  case "$mode" in
    docker | native) ;;
    *)
      echo "unknown VERIFY_PG_MODE=${mode}" >&2
      return 1
      ;;
  esac
  PG_MODE="$mode"
  echo "mode=${PG_MODE}"
  PGPORT="$(pick_port)" || return 1
  PG_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  export_migration_env
  if [[ "$PG_MODE" == "docker" ]]; then
    start_docker_postgres || return 1
  else
    start_native_postgres || return 1
  fi
  psql -h 127.0.0.1 -p "$PGPORT" -U cortex -d cortex -v ON_ERROR_STOP=1 -c "SELECT current_user;"
}

wait_http() {
  local url="$1"
  local pid="$2"
  local _
  for _ in $(seq 1 90); do
    if curl -sf --max-time 2 -o /dev/null "$url"; then
      return 0
    fi
    if [[ -n "$pid" ]] && ! kill -0 "$pid" 2>/dev/null; then
      echo "process ${pid} exited before ${url} responded" >&2
      return 1
    fi
    sleep 1
  done
  echo "timed out waiting for ${url}" >&2
  return 1
}

start_api() {
  if curl -sf --max-time 2 -o /dev/null http://127.0.0.1:8000/health \
    || curl -sf --max-time 2 -o /dev/null http://127.0.0.1:8000/ready; then
    echo "127.0.0.1:8000 is already in use" >&2
    return 1
  fi
  setsid uvicorn api.main:app --host 127.0.0.1 --port 8000 &
  API_PID=$!
  wait_http "http://127.0.0.1:8000/ready" "$API_PID"
}

start_ui() {
  if curl -sf --max-time 2 -o /dev/null http://127.0.0.1:3000/; then
    echo "127.0.0.1:3000 is already in use" >&2
    return 1
  fi
  setsid npm run dev --prefix "$ROOT/frontend" -- --host 127.0.0.1 --port 3000 &
  UI_PID=$!
  wait_http "http://127.0.0.1:3000/" "$UI_PID"
}

JWT_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export JWT_SECRET
export PYTHONPATH="$ROOT"
export PYTHONUNBUFFERED=1
# A parent shell may point at a shared dev database. This run uses only the
# disposable cluster started below.
unset DATABASE_URL

if ! ensure_toolchain; then
  record toolchain FAIL 0
  FAILED=1
  exit 1
fi

migrations_ok=0
api_ok=0
ui_ok=0

if run_gate postgres start_postgres; then
  if run_gate migrations bash "$ROOT/scripts/apply_cortex_schema.sh"; then
    export_app_env
    migrations_ok=1
  fi
else
  skip_gate migrations
fi

run_gate option-cues python3 scripts/lint_option_cues.py || true
run_gate ruff ruff check api core compliance db ontology tests --ignore E501 || true
run_gate bandit bandit -r api core compliance db ontology -ll --skip B101 || true
run_gate mypy-strict mypy --strict --follow-imports=silent core/security.py core/tenant.py core/audit_fabric.py || true
run_report_gate mypy-report mypy api core db --exclude '(^|/)core/(security|tenant|audit_fabric)\.py$' || true

if [[ "$migrations_ok" -eq 1 ]]; then
  run_gate pytest pytest -q --tb=short || true
else
  skip_gate pytest
fi

run_gate tsc bash -c 'cd "$ROOT/frontend" && npx tsc --noEmit' || true
run_gate eslint bash -c 'cd "$ROOT/frontend" && npm run lint' || true
run_gate vitest bash -c 'cd "$ROOT/frontend" && npm run test' || true
run_gate build bash -c 'cd "$ROOT/frontend" && npm run build' || true

if [[ "$migrations_ok" -eq 1 ]]; then
  if run_gate api start_api; then
    api_ok=1
  fi
else
  skip_gate api
fi

if [[ "$api_ok" -eq 1 ]]; then
  if run_gate ui start_ui; then
    ui_ok=1
  fi
else
  skip_gate ui
fi

if [[ "$api_ok" -eq 1 ]]; then
  run_gate smoke bash "$ROOT/scripts/smoke_happy_path.sh" || true
else
  skip_gate smoke
fi

if [[ "$ui_ok" -eq 1 ]]; then
  run_gate playwright bash -c 'cd "$ROOT/frontend" && npx playwright install --with-deps chromium && PLAYWRIGHT_SKIP_WEBSERVER=1 PLAYWRIGHT_BASE_URL=http://127.0.0.1:3000 PLAYWRIGHT_VIDEO=on npx playwright test --trace on --output "$EVIDENCE/playwright"' || true
else
  skip_gate playwright
fi

# S-05. Two client addresses through nginx, and a forged X-Forwarded-For that
# must not open a new login bucket. Needs Docker; the native Postgres path
# does not, so a machine without Docker records SKIP and still finishes.
if have_docker; then
  run_gate proxy-limit bash "$ROOT/scripts/verify_proxy_rate_limits.sh" || true
else
  record proxy-limit SKIP 0
  echo "SKIP  proxy-limit  (docker unavailable)"
fi

exit 0
