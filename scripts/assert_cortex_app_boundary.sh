#!/usr/bin/env bash
# CI entry point for scripts/assert_cortex_app_boundary.sql.
# Uses the PG* environment of the caller (the migration role).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
exec psql -X -v ON_ERROR_STOP=1 -f "$ROOT/scripts/assert_cortex_app_boundary.sql"
