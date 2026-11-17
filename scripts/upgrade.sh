#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
# shellcheck source=scripts/release-common.sh
source "$ROOT/scripts/release-common.sh"

require_command docker
require_release_files

# Option shuffle and opaque choice ids need their own key. Generate it only
# when the env file does not already have one, and never print the value.
python3 - "$ENV_FILE" <<'PY'
import pathlib, secrets, sys
path = pathlib.Path(sys.argv[1])
lines = path.read_text(encoding="utf-8").splitlines()
rewritten = []
found = False
for line in lines:
    if line.startswith("CORTEX_SHUFFLE_KEY="):
        value = line.split("=", 1)[1].strip().strip('"').strip("'")
        if len(value) >= 32:
            rewritten.append(line)
        else:
            rewritten.append("CORTEX_SHUFFLE_KEY=" + secrets.token_hex(32))
        found = True
    else:
        rewritten.append(line)
if not found:
    rewritten.append("CORTEX_SHUFFLE_KEY=" + secrets.token_hex(32))
path.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
PY

"$ROOT/scripts/backup.sh"
compose pull
# The one-shot migration must succeed before the API can become healthy.
compose up -d --wait
"$ROOT/scripts/status.sh"
echo "Upgrade complete. Keep the new backup until the release is accepted."
