#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FILE="${ASTRA_COMPOSE_FILE:-$ROOT/release/compose.yml}"
ENV_FILE="${ASTRA_ENV_FILE:-$ROOT/.env}"

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Required command not found: $1" >&2
    exit 127
  }
}

compose() {
  docker compose --project-directory "$ROOT" --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

require_release_files() {
  [[ -f "$COMPOSE_FILE" ]] || {
    echo "Compose file not found: $COMPOSE_FILE" >&2
    exit 2
  }
  [[ -f "$ENV_FILE" ]] || {
    echo "Environment file not found: $ENV_FILE (run scripts/install.sh)" >&2
    exit 2
  }
}

sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1"
  else
    shasum -a 256 "$1"
  fi
}

random_secret() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex "$1"
  else
    python3 -c "import secrets; print(secrets.token_hex($1))"
  fi
}

# Last KEY=value wins. Accepts an optional `export ` prefix so a hand-edited
# env file cannot keep a stale copy of the key beside the rotated value.
env_file_value() {
  local key="$1"
  awk -v key="$key" '
    {
      line = $0
      sub(/^export[[:space:]]+/, "", line)
      if (index(line, key "=") == 1) {
        value = substr(line, index(line, "=") + 1)
        found = 1
      }
    }
    END {
      if (!found) exit 1
      print value
    }
  ' "$ENV_FILE"
}

upsert_env_file_value() {
  local key="$1"
  local value="$2"
  local tmp
  tmp="$(mktemp "${ENV_FILE}.XXXXXX")"
  if ! CORTEX_ENV_KEY="$key" CORTEX_ENV_VALUE="$value" awk '
    BEGIN {
      key = ENVIRON["CORTEX_ENV_KEY"]
      value = ENVIRON["CORTEX_ENV_VALUE"]
      found = 0
    }
    {
      line = $0
      sub(/^export[[:space:]]+/, "", line)
      if (index(line, key "=") == 1) {
        if (!found) print key "=" value
        found = 1
        next
      }
      print
    }
    END {
      if (!found) print key "=" value
    }
  ' "$ENV_FILE" >"$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  chmod 600 "$tmp"
  mv "$tmp" "$ENV_FILE"
}

# Refuse to start a release whose API password is missing or is the migration
# password. install.sh uses this so a 1.1.0 env file is upgraded, not reused.
require_distinct_app_password() {
  local migration_password app_password
  if ! migration_password="$(env_file_value POSTGRES_PASSWORD)" || [[ -z "$migration_password" ]]; then
    echo "POSTGRES_PASSWORD is missing from $ENV_FILE" >&2
    exit 2
  fi
  if ! app_password="$(env_file_value CORTEX_APP_PASSWORD)" || [[ -z "$app_password" ]]; then
    echo "CORTEX_APP_PASSWORD is missing from $ENV_FILE." >&2
    echo "Run ./scripts/upgrade.sh so the database is backed up before the API password changes." >&2
    exit 2
  fi
  if [[ "$app_password" == "$migration_password" ]]; then
    echo "CORTEX_APP_PASSWORD matches POSTGRES_PASSWORD." >&2
    echo "Run ./scripts/upgrade.sh so the database is backed up before the API password changes." >&2
    exit 2
  fi
}

# Give the API its own password without touching the database. Callers take a
# backup before migrations apply the value to cortex_app.
ensure_distinct_app_password() {
  local migration_password app_password generated
  if ! migration_password="$(env_file_value POSTGRES_PASSWORD)" || [[ -z "$migration_password" ]]; then
    echo "POSTGRES_PASSWORD is missing from $ENV_FILE" >&2
    exit 2
  fi
  if app_password="$(env_file_value CORTEX_APP_PASSWORD)" \
    && [[ -n "$app_password" && "$app_password" != "$migration_password" ]]; then
    # Collapse duplicate or `export` lines without rotating a password that
    # is already distinct from the migration secret.
    upsert_env_file_value CORTEX_APP_PASSWORD "$app_password"
    return 0
  fi
  echo "Generating a distinct CORTEX_APP_PASSWORD so the API does not hold the migration password."
  generated="$(random_secret 24)"
  while [[ "$generated" == "$migration_password" ]]; do
    generated="$(random_secret 24)"
  done
  upsert_env_file_value CORTEX_APP_PASSWORD "$generated"
}
