#!/usr/bin/env bash
# Clean install, then upgrade a 1.1.0-style install whose app password is the
# migration password. The upgrade must generate a distinct CORTEX_APP_PASSWORD,
# rotate cortex_app, and bring the API back on /ready.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

export POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-astra-ci-release-password}"
export JWT_SECRET="${JWT_SECRET:-astra-ci-release-jwt-secret-minimum-32-characters}"
unset COMPLIANCE_ENGINE_STUB_PASSWORD COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN
export MODEL_PROVIDER=stub
export CORTEX_LLM_PROVIDERS=stub
export ASTRA_PORT="${ASTRA_PORT:-18080}"
# 1.1.0 stored one secret and pointed the API at it. The simulation starts there.
export CORTEX_APP_PASSWORD="$POSTGRES_PASSWORD"
export ASTRA_COMPOSE_FILE="$ROOT/compose.dev.yml"
export ASTRA_ENV_FILE="$ROOT/.env.ci-release"
ENV_FILE="$ASTRA_ENV_FILE"

compose_dev() {
  docker compose --project-directory "$ROOT" --env-file "$ENV_FILE" -f "$ROOT/compose.dev.yml" "$@"
}

cleanup() {
  status=$?
  if [[ -z "${CORTEX_APP_PASSWORD:-}" && -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE" || true
    set +a
  fi
  if [[ -z "${CORTEX_APP_PASSWORD:-}" ]]; then
    export CORTEX_APP_PASSWORD=cleanup-placeholder
  fi
  if [[ "$status" -ne 0 ]]; then
    compose_dev logs --no-color || true
  fi
  compose_dev down --volumes --remove-orphans || true
  rm -f "$ENV_FILE"
  exit "$status"
}
trap cleanup EXIT

./scripts/verify-release.sh

# verify-release.sh must not inherit these, so they are unset above. The
# install env file still has to provide them or Compose refuses to start.
export COMPLIANCE_ENGINE_STUB_PASSWORD="${COMPLIANCE_ENGINE_STUB_PASSWORD:-astra-ci-stub-password}"
export COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN="${COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN:-astra-ci-stub-token}"

umask 077
cat >"$ENV_FILE" <<EOF
ASTRA_PORT=${ASTRA_PORT}
POSTGRES_USER=cortex
POSTGRES_DB=cortex
POSTGRES_PASSWORD=${POSTGRES_PASSWORD}
CORTEX_APP_PASSWORD=${CORTEX_APP_PASSWORD}
JWT_SECRET=${JWT_SECRET}
COMPLIANCE_ENGINE_STUB_PASSWORD=${COMPLIANCE_ENGINE_STUB_PASSWORD}
COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN=${COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN}
MODEL_PROVIDER=stub
CORTEX_LLM_PROVIDERS=stub
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
OLLAMA_BASE_URL=http://ollama:11434
AGENT_MODEL=gemma4:12b
OLLAMA_CONTEXT_LENGTH=4096
EOF

compose_dev up -d --build --wait
curl --fail --silent "http://127.0.0.1:${ASTRA_PORT}/health" >/dev/null

# The official Postgres image trusts TCP from 127.0.0.1, so a probe inside
# the database container succeeds with any password. Ask from the API
# container over Compose DNS, which matches host scram-sha-256.
app_role_login() {
  local password="$1"
  compose_dev exec -T -e "PGPASSWORD=${password}" api \
    psql --no-readline -h postgres -U cortex_app -d cortex -Atc "SELECT current_user"
}

app_role_login "$POSTGRES_PASSWORD" | grep -qx cortex_app

applied="$(
  compose_dev exec -T postgres \
    psql -U cortex -d cortex -Atc \
    "SELECT count(*) FROM schema_migrations WHERE version = '045_practice_quality_semantics.sql'"
)"
[[ "$applied" == "1" ]] || {
  echo "Migration 045 is not recorded after clean install." >&2
  exit 1
}

# The database still has the shared password. The env file no longer names a
# separate app password, which is the 1.1.0 shape upgrade.sh has to repair.
awk -F= '$1 != "CORTEX_APP_PASSWORD" { print }' "$ENV_FILE" >"$ENV_FILE.stripped"
mv "$ENV_FILE.stripped" "$ENV_FILE"
chmod 600 "$ENV_FILE"
unset CORTEX_APP_PASSWORD

./scripts/upgrade.sh

set -a
# shellcheck disable=SC1090
source "$ENV_FILE"
set +a
[[ -n "$CORTEX_APP_PASSWORD" && "$CORTEX_APP_PASSWORD" != "$POSTGRES_PASSWORD" ]]

compose_dev exec -T api curl --fail --silent --show-error http://127.0.0.1:8000/ready

if app_role_login "$POSTGRES_PASSWORD" >/dev/null 2>&1; then
  echo "migration password still authenticates as cortex_app" >&2
  exit 1
fi
rotated="$(app_role_login "$CORTEX_APP_PASSWORD")"
[[ "$rotated" == "cortex_app" ]]

compose_dev exec -T postgres \
  psql -U cortex -d cortex -v ON_ERROR_STOP=1 -f - \
  <"$ROOT/scripts/assert_cortex_app_boundary.sql"

# Re-running the one-shot migration keeps the idempotent upgrade lane green.
compose_dev run --rm migrate
compose_dev up -d --wait
compose_dev exec -T api curl --fail --silent --show-error http://127.0.0.1:8000/ready
curl --fail --silent "http://127.0.0.1:${ASTRA_PORT}/health" >/dev/null
