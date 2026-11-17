#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# Keyless identity of .github/workflows/release.yml on a version tag.
# workflow_dispatch builds are not signed, so they cannot satisfy this check.
COSIGN_IDENTITY_REGEXP='^https://github.com/astra-ssj/The-Cortex/\.github/workflows/release\.yml@refs/tags/.*$'
COSIGN_OIDC_ISSUER='https://token.actions.githubusercontent.com'
API_IMAGE='ghcr.io/astra-ssj/astra-grc-ce-api'
FRONTEND_IMAGE='ghcr.io/astra-ssj/astra-grc-ce-frontend'

verify_published() {
  local dir="$1"
  local version="$2"
  [[ "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+([.-][A-Za-z0-9.-]+)?$ ]] || {
    echo "Usage: $0 --published DIR vX.Y.Z" >&2
    exit 2
  }
  command -v cosign >/dev/null 2>&1 || {
    echo "cosign is required to verify a published release." >&2
    exit 127
  }
  [[ -f "$dir/SHA256SUMS" && -f "$dir/SHA256SUMS.sigstore.json" && -f "$dir/image-digests.txt" ]] || {
    echo "DIR must contain SHA256SUMS, SHA256SUMS.sigstore.json, and image-digests.txt." >&2
    exit 2
  }
  cosign verify-blob \
    --bundle "$dir/SHA256SUMS.sigstore.json" \
    --certificate-identity-regexp "$COSIGN_IDENTITY_REGEXP" \
    --certificate-oidc-issuer "$COSIGN_OIDC_ISSUER" \
    "$dir/SHA256SUMS"
  (cd "$dir" && sha256sum --check SHA256SUMS)
  local count=0
  local ref
  while IFS= read -r ref; do
    [[ -z "$ref" || "$ref" == \#* ]] && continue
    case "$ref" in
      "${API_IMAGE}@sha256:"*|"${FRONTEND_IMAGE}@sha256:"*) ;;
      *)
        echo "image-digests.txt has an unexpected reference: $ref" >&2
        exit 1
        ;;
    esac
    cosign verify \
      --certificate-identity-regexp "$COSIGN_IDENTITY_REGEXP" \
      --certificate-oidc-issuer "$COSIGN_OIDC_ISSUER" \
      "$ref"
    count=$((count + 1))
  done <"$dir/image-digests.txt"
  [[ "$count" -eq 2 ]] || {
    echo "image-digests.txt must list the API and frontend image digests (found $count)." >&2
    exit 1
  }
  echo "Verified $version bundle and both image digests."
}

if [[ "${1:-}" == "--published" ]]; then
  verify_published "${2:-}" "${3:-}"
  exit 0
fi

for script in scripts/*.sh; do
  bash -n "$script"
done

if grep -R -E -i '\b(UPDATE|DELETE)[[:space:]]+audit_log\b' scripts release compose.dev.yml Dockerfile frontend/Dockerfile frontend/nginx.conf; then
  echo "Release assets must never mutate append-only audit_log rows." >&2
  exit 1
fi

export POSTGRES_PASSWORD=release-verification-password
export JWT_SECRET=release-verification-jwt-secret-at-least-32-characters
# Nothing in the API reads these. Compose must validate without them.
unset COMPLIANCE_ENGINE_STUB_PASSWORD COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  docker compose config --quiet
  docker compose -f compose.dev.yml config --quiet
  docker compose -f release/compose.yml config --quiet
  if [[ "${1:-}" == "--build" ]]; then
    docker build --check .
    docker build --check frontend
    docker compose -f compose.dev.yml build
  fi
else
  echo "Docker unavailable; skipped Compose and image validation." >&2
fi

python_bin="${PYTHON:-python3}"
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  python_bin="$ROOT/.venv/bin/python"
fi
"$python_bin" scripts/verify_release_assets.py
if "$python_bin" -c "import pytest" >/dev/null 2>&1; then
  "$python_bin" -m pytest -q tests/test_offline_personas.py
else
  echo "pytest unavailable; offline fixture tests remain covered by the main CI test job."
fi
echo "Release verification passed."
