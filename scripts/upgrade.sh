#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/release-common.sh
source "$ROOT/scripts/release-common.sh"

require_command docker
require_release_files

# Compose refuses to parse until CORTEX_APP_PASSWORD is set. Writing the env
# file does not change PostgreSQL. The backup below is taken before migrations
# apply that password and before any schema change. If the backup fails, the
# previous env file is restored and the database is left untouched.
pre_env="$(mktemp)"
cp "$ENV_FILE" "$pre_env"
chmod 600 "$pre_env"
cleanup_pre_env() {
  rm -f "$pre_env"
}
trap cleanup_pre_env EXIT

ensure_distinct_app_password
CORTEX_APP_PASSWORD="$(env_file_value CORTEX_APP_PASSWORD)"
export CORTEX_APP_PASSWORD
migration_password="$(env_file_value POSTGRES_PASSWORD)"
if [[ -z "$CORTEX_APP_PASSWORD" || "$CORTEX_APP_PASSWORD" == "$migration_password" ]]; then
  cp "$pre_env" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "CORTEX_APP_PASSWORD is missing or still equal to POSTGRES_PASSWORD." >&2
  exit 2
fi

if ! "$ROOT/scripts/backup.sh"; then
  cp "$pre_env" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  echo "Backup failed. Restored the env file and left the database unchanged." >&2
  exit 1
fi

compose pull
# The one-shot migration sets cortex_app's password from CORTEX_APP_PASSWORD
# before the API is allowed to become healthy.
compose up -d --wait
compose exec -T api curl --fail --silent --show-error http://127.0.0.1:8000/ready
"$ROOT/scripts/status.sh"
echo "Upgrade complete. Keep the new backup until the release is accepted."
echo "Role passwords are cluster state and are not inside the database dump."
