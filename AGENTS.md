# AGENTS.md

## Cursor Cloud specific instructions

This environment runs CORTEX **natively** (no Docker). The `docker compose` flow in `README.md` still documents the canonical service topology, but in this VM PostgreSQL, the FastAPI API, and the Vite frontend each run as local processes. Standard commands live in `README.md` and `CONTRIBUTING.md`; only the non-obvious startup/run caveats are captured here.

### Services

| Service | Port | Notes |
|---------|------|-------|
| PostgreSQL 16 | 5432 | Installed natively (apt), not via Docker. |
| FastAPI API (`api.main:app`) | 8000 | Run with `uvicorn`; needs `PYTHONPATH=.` and env vars below. |
| Vite frontend | 3000 | `cd frontend && npm run dev`; proxies `/api` → `:8000` (see `frontend/vite.config.ts`). |

Redis and the Shasta worker are optional and not needed for core end-to-end use.

### Startup (each fresh VM)

1. **Start PostgreSQL** (it does NOT auto-start — there is no systemd in this container):
   ```bash
   sudo pg_ctlcluster 16 main start
   ```
   Postgres credentials **are not the same everywhere**. Using the wrong row is why test runs fail against Docker.

   | Where | Host:port | User | Password | Database |
   |-------|-----------|------|----------|----------|
   | **This Cursor Cloud VM — API** | `127.0.0.1:5432` (native apt, not Docker) | `cortex_app` | `POSTGRES_PASSWORD` in `.env.local` | `cortex` |
   | **This Cursor Cloud VM — migrations** | `127.0.0.1:5432` (native apt, not Docker) | `cortex` | `POSTGRES_PASSWORD` in `.env.local` | `cortex` |
   | **CI** (GitHub Actions service container) | `127.0.0.1:5432` | migration `cortex`, API `cortex_app` | `POSTGRES_PASSWORD` and `CORTEX_APP_PASSWORD` in `.github/workflows/ci.yml` | `cortex` |
   | **Local Docker Compose** (this repo file does not publish Postgres) | compose network only | migration `cortex`, API `cortex_app` | `$POSTGRES_PASSWORD` and `$CORTEX_APP_PASSWORD` | `cortex` |
   | **A laptop Compose engine** (`the-cortex-1-postgres-1`) | `127.0.0.1:5434` | `cortex` | that engine's own `POSTGRES_PASSWORD` | `cortex` |

   On this VM the `cortex` migration role, non-superuser `cortex_app` API role, database, and schema are provisioned by `.cursor/install.sh`. That script runs `scripts/generate_dev_env.sh`, which writes gitignored `.env.local` with a random `POSTGRES_PASSWORD` and `JWT_SECRET`, then aligns both roles to that password. If the database is missing, re-run `bash .cursor/install.sh`. Do not paste passwords into this file.

2. **Run the API** from the repo root (Python deps live in `.venv`, created by the install script):
   ```bash
   bash scripts/generate_dev_env.sh
   set -a && source .env.local && set +a
   source .venv/bin/activate
   export PYTHONPATH=.
   uvicorn api.main:app --reload --host 127.0.0.1 --port 8000
   ```
   The app reads env vars directly (there is no auto `.env` loading), so source `.env.local` in the API's shell. `DATABASE_URL` and `JWT_SECRET` come from that file. Leave `CORTEX_LEGACY_DEMO_PASSWORD` unset unless you are exercising that non-production path with a value that is not committed.

3. **Run the frontend**: `cd frontend && npm run dev` → http://127.0.0.1:3000.

### Non-obvious notes

- **No Docker here.** Ignore the `POSTGRES_PASSWORD=... docker compose up` instructions; use the native steps above.
- **Optional heavy extras are NOT installed.** The `shasta-scan`, `aws`, and `azure` extras (git-cloned Shasta + `pycairo` native build) are omitted from the default install. Core API, the full pytest suite, and all UI flows work without them; the connector modules import those SDKs lazily. Install on demand with `.venv/bin/pip install -e ".[shasta-scan,aws,azure]"` only if testing Shasta cloud scans (use `CORTEX_SHASTA_MOCK=1` to avoid real cloud creds).
- **Tests need Postgres running** with the schema applied. Backend: `PYTHONPATH=. DATABASE_URL=... pytest -q`. Frontend: `npm run test`, `npm run build`, `npx tsc --noEmit`, `npm run lint` (all from `frontend/`).
- **Ruff findings are pre-existing.** `ruff check api core compliance db ontology tests --ignore E501` currently reports findings (the repo pins no `select` and CI installs `ruff` unpinned, so results track the latest ruff). This is repository state, not an environment problem.
- **LLM keys are optional.** With `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` unset, a stub provider is used, so assessments/ingest run without external calls.
