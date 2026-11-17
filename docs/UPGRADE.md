# Upgrade Astra GRC Community Edition

Pin `ASTRA_API_IMAGE` and `ASTRA_FRONTEND_IMAGE` in `.env` to the target
release tag or digest. Read the release notes for version-specific constraints.

Take a backup before you change anything, and keep that file until the new
release is accepted:

```bash
./scripts/backup.sh
./scripts/upgrade.sh
```

`./scripts/upgrade.sh` takes another backup before it changes the database.
That second backup is the one to restore if the upgrade fails. Confirm
`backups/astra-grc-ce-*.dump` and the matching `.sha256` exist before you
treat the release as accepted. Role passwords are cluster state and are not
inside the dump.

A 1.1.0 install used one secret for the migration role and for `cortex_app`.
`upgrade.sh` writes a distinct `CORTEX_APP_PASSWORD` when that value is missing
or equal to `POSTGRES_PASSWORD`, then the migration service applies it. The
API environment receives only `CORTEX_APP_PASSWORD`. Writing the env file does
not change PostgreSQL; if the backup fails, the script restores the previous
env file and leaves the database untouched.

The script then pulls images, runs the one-shot migration, and waits until
`http://127.0.0.1:8000/ready` succeeds inside the API container and the
frontend health check passes. Migrations are checksum-verified and serialized
by an advisory lock.

After acceptance, retain the pre-upgrade backup according to your retention
policy. If health checks fail, inspect `docker compose --env-file .env -f
release/compose.yml logs migrate api frontend`. Do not edit migration files or
the migration ledger to force an upgrade.

## Manual password fallback

Use this when `upgrade.sh` has written `CORTEX_APP_PASSWORD` but the API never
becomes ready. Do not put `POSTGRES_PASSWORD` back into the API service.

```bash
set -a
# shellcheck disable=SC1091
source .env
set +a
docker compose --env-file .env -f release/compose.yml exec -T \
  -e CORTEX_APP_PASSWORD \
  postgres \
  sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --set=app_password="$CORTEX_APP_PASSWORD"' <<'SQL'
SELECT format('ALTER ROLE cortex_app WITH PASSWORD %L', :'app_password') \gexec
SQL
docker compose --env-file .env -f release/compose.yml up -d --wait
docker compose --env-file .env -f release/compose.yml exec -T api \
  curl --fail --silent --show-error http://127.0.0.1:8000/ready
```

If the data directory itself is unusable, restore the backup taken at the
start of the upgrade, then run the same `ALTER ROLE` so the cluster password
matches `.env`. An in-place restore does not revert role passwords.

```bash
./scripts/restore.sh backups/astra-grc-ce-TIMESTAMP.dump --yes
```

For an offline upgrade, verify the release checksums, load all images with
`docker load`, update `.env` to the loaded tags, and run `./scripts/upgrade.sh`.
