# Changelog

All notable changes to Astra GRC Community Edition (repository: CORTEX) are documented here. Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html) where applicable.

Release lines **v0.1.0–v0.7.x** below reflect repository tags and merge history where tagged; interim patch levels may appear in this file without a corresponding git tag.

## [Unreleased]

### Security

- **Dependency audit:** floor `pypdf` at 6.21.4 (stay on 6.x; 7.x is a separate major) and `opentelemetry-api` at 1.45.2 so `pip-audit` is clean. Removed the unused `moto` dev extra, which was the only reason `boto3`, `botocore`, and `python-dateutil` were locked.
- **Dependabot:** pip updates are split into runtime and dev groups and ignore semver-major bumps, so pypdf 6→7 and python-dateutil 2→4 land as their own PRs.
- **Signed release pipeline:** release images are signed and attested by digest, and the GitHub Release carries the SBOM, `SHA256SUMS`, its sigstore bundle, and `image-digests.txt`. `scripts/verify-release.sh --published` checks that bundle and both images against `release.yml@refs/tags/*`. Image labels come from the git tag or the `VERSION` file. `.env.example` no longer sets `ASTRA_VERSION=1.0.0`. A `workflow_dispatch` run builds only and does not publish.

### Added

- **Practice library and learner workflows.** Fifteen reviewed practices, practice history with continue and review, organisation profile editing, account password change, and an unpublished customer scenario studio.
- **Optional offline Gemma 4 12B.** A checksum-verified `astra-gemma4-12b.tar` loads into a local Ollama sidecar. Gemma can voice the stakeholder, draft an unpublished scenario, and explain a debrief, the next practice, and an instructor briefing. Scores, practice selection, and assignments stay deterministic. Confidence below 0.75 keeps the reviewed sentence.

- **Pure Functional Compliance Grader (`grader.py`, `core/grader.py`):** Implemented 100% pure functional evaluation engine computing four normalized compliance competency dimensions (`control_mapping_score`, `evidence_score`, `escalation_score`, `remediation_score`) using Pydantic `GradingResult` with strict range bounds `[0.0, 1.0]`, defensive deep copying, prior failed escalation penalty analysis (-0.2 deduction), and zero side effects/external calls.
- **High-Throughput Partitioned Event Ingestion (`POST /api/audit/decision`):** Implemented high-throughput asynchronous ingestion router in `api/audit_decision.py` returning HTTP 202 Accepted. Partitions events deterministically across 64 Redis Streams (`audit_stream:partition_{0..63}`) via MurmurHash3 (`mmh3.hash(tenant_id, signed=False) % 64`) with string serialization and strict decoupling from database transactions.
- **Resilient Distributed Audit Worker (`core/audit_worker.py`):** Implemented asynchronous stream consumer with two-phase recovery (`XAUTOCLAIM` for zombie messages pending >60s and `XREADGROUP` normal fetch), in-memory SHA-256 cryptographic hash chaining (`prev_hash` -> `current_hash`), atomic multi-tenant PostgreSQL batch commits, and PgBouncer-compatible connection pooling (`statement_cache_size=0`).
- **Multi-Tenant Immutable Audit System (Migrations 036 & 037):** Implemented PostgreSQL DDL for `tenant_audit_tail` and `audit_log` with Row-Level Security (RLS) enforcement via `cortex_current_org()`, unprivileged `cortex_app` role grants, and database trigger defense strictly prohibiting `UPDATE` and `DELETE` operations on audit logs.
- **Interactive GDPR & SOC 2 Audit Simulation:** Expanded `AuditSimulatorPanel.tsx` with dedicated interactive scenarios for GDPR (Article 33 72-hour breach notification, DPO escalation) and SOC 2 (CC6.3 logical access review, orphaned credential remediation), with real-time competency scoring and debriefing.
- **First-Class DORA (EU 2022/2554) & ISO 42001:2023 Evaluators:** Implemented backend evaluators in `compliance/dora.py` and `compliance/iso42001.py` derived directly from extracted knowledge bases. Registered all 10 authoritative compliance frameworks with 100% parity across `compliance.REGISTRY` and frontend `frameworkRegistry.ts`.
- **Cross-Framework Mapping Engine (`/api/v1/compliance/mappings`):** Implemented authoritative cross-mapping catalog in `compliance/mappings.py` linking ISO 27001:2022, NIS2, DORA, GDPR, and ISO 42001:2023 controls with regulatory rationale and transitive confidence weights.
- **Gemini 4 Argon Provider (`gemini-4-argon`):** Added `GeminiLLMProvider` (`core/llm/providers/gemini.py`) supporting Google's Gemini 4 Argon architecture with configurable `thinking_level` (`low`, `medium`, `high`), strict Pydantic JSON schema output, and context caching for regulatory reference corpora.
- **Intelligent Task-Based LLM Routing:** Enhanced `core/llm/router.py` to route high-complexity gap assessments & grading to `gemini-4-argon` (`thinking_level="high"`), and untrusted document processing & ontology mapping to `gemini-4-argon` (`thinking_level="medium"`).
- **Indirect Prompt Injection Hardening:** Hardened `mapping_prompt.py` and `assessment_prompt.py` with strict delimiter spotlighting (`<untrusted_document_content>`, `<untrusted_evidence_context>`) to neutralize prompt injection payloads in uploaded vendor evidence.
- **Auditor-Grade Evidence Provenance & Offsets:** Enforced exact verbatim quotes, page/section offsets, and confidence metrics on control assessments and evidence mappings. Conflicting evidence or confidence scores below threshold automatically trigger Human Review routing.
- **Transitive "Assess Once, Comply Many" Graph Engine:** Enhanced `core/control_posture.py` and `core/posture_calculator.py` to propagate transitive satisfaction from authoritative controls to mapped frameworks (ISO 27001 -> DORA / NIS2 / SOC 2 / GDPR) with explicit `source_type` ("DIRECT" vs "INHERITED") badges and regulatory provenance.
- **SSE Stream Resilience & Reconnection:** Hardened `AssessmentStreamProvider` and `AssessmentStream.tsx` with exponential retry backoff, partial stream recovery deduplication, and active circuit-breaker fallback indicators.
- **Migration Idempotency & Schema Ledger:** Added `schema_migrations` tracking table to `scripts/apply_cortex_schema.sh` to ensure migration runs are safe and strictly idempotent.

### Changed

- **Frontend Component De-duplication:** Renamed presentational components (`AuditSimulator.tsx` -> `AuditSimulatorPanel.tsx`, `EvidenceVault.tsx` -> `EvidenceVaultPanel.tsx`) to resolve naming collisions with route pages.
- **Astra GRC branding:** Product name, star-seal logo, and paper-white / navy theme on auth pages, sidebar, and help. Landing route is **`/audit-simulator`** (framework + audit type, then Learning Loop). Tagline: *Master GRC through adversarial simulation.*


### Added

- **Append-only evidence links:** Migration **010** (`shasta_evidence_control_links`); sync after findings persist; **`GET /api/v1/shasta/scans/{id}/evidence-links`**; frontend **`shastaCloudApi.getEvidenceLinks`**. Compose / `apply_cortex_schema.sh` / CI verify updated.
- **Evidence map graph:** `@xyflow/react` read-only graph on Cloud scans (**Table** / **Graph**) when edges exist.
- **Dashboard stream UX:** Phase hints, dismissible **`streamError`** from SSE failures (`useAssessmentStream`).
- **`docs/RELEASE_QA.md`:** Smoke, pytest, lint, and audit commands aligned with CI.
- **Shasta evidence map (MVP):** `GET /api/v1/shasta/scans/{scan_run_id}/evidence-map` returns `nodes` + `edges` (finding → `framework_controls`); Cloud scans page shows **Compliance evidence map** when a run’s Findings panel is open; unit tests for graph builder (`tests/test_shasta_evidence_map.py`).
- **Cloud scans:** **Preview sample evidence map** toggles static demo graph (no cloud/API) for UI demos.
- **Shasta cloud CSPM:** Async scans (`POST /api/v1/shasta/scans`), Postgres SoT (`shasta_scan_runs`, `shasta_cloud_findings`, migration `009_shasta_cloud`), normalized findings with `framework_controls` JSONB, `GET /api/v1/shasta/contract`, optional **`REDIS_URL` / `SHASTA_REDIS_URL`** job queue (`core/shasta_queue.py`, `workers/shasta_worker.py`), **`docker compose --profile queue`**, and **`Cloud scans`** UI (`/cloud-scans`, nav **Powered by Shasta**).
- **SSE assessment stream:** `@microsoft/fetch-event-source` + **`Authorization: Bearer`** — JWT no longer appended to the stream URL in the SPA (see `frontend/src/store/complianceStore.ts`, `buildStreamUrl` in `frontend/src/api/client.ts`).
- **Tests & scripts:** `tests/test_api_shasta_cloud.py`, `tests/test_shasta_adapter.py`, `scripts/verify_shasta_stack.sh`, `scripts/shasta_uvicorn_e2e.sh`, `scripts/smoke_shasta_http.sh`; CI verifies Shasta migration after schema apply.
- **Help & docs:** Help panel section **Cloud scans (Shasta)**, glossary **Shasta**, keyboard **`C` → Cloud scans**; README and workflow audit updated for Shasta, Redis queue pointer, and SSE behavior.

### Fixed

- **Phase F1 (session & nav):** `clearCortexBrowserSession()` on logout and API **401**; removed duplicate `components/Login.tsx`; login **`<form>`** + a11y live region; framework detail **dark theme** + back to `/frameworks`; **Frameworks** nav active on framework detail route.

### Changed

- **Phase F3 (frontend data consistency):** Shared **`frameworkRegistry`** for Review / Remediation filters + **`ALL_FRAMEWORK_IDS`** source of truth; review queue **`useQuery`** + **`invalidateComplianceData`** after SSE assessment completion, approve/override, remediation updates, and onboarding run complete.
- **Phase F2 (trust & clarity):** Header trust strip (org, demo vs live, optional deploy badge via **`VITE_CORTEX_DEPLOY_LABEL`**); Intelligence / AI Systems **illustrative** labelling; Human Review **audit attribution** UI; approve/override **`acted_by`** from authenticated user (`api/assessments.py`).

### Added

- `docs/WORKFLOW_AUDIT_AND_FIXTURE_PHASES.md`: end-to-end workflow audit (nine nav tabs, excluding Roadmap), gaps, and **Phase F1–F6** fixture plan.
- `NOTICE` file for Apache-style attribution; SPDX **Apache-2.0** declared in `pyproject.toml`.
- Frontend **Vitest** smoke test for default framework id bundle; CI runs **`npm run lint`** and **`npm run test`**.
- CI **Bandit** scope expanded to `api`, `core`, `compliance`, `db`, `ontology`, and compliance-engine app; **Ruff** includes `compliance`, `db`, `ontology`, `tests`.
- CI **pip-audit** and **npm audit** run as **blocking** checks (security job).
- `scripts/smoke_happy_path.sh`: HTTP smoke for health → readiness → login → frameworks → human-review approve → ZTAIP status → `X-Request-ID` propagation.
- CI job **Backend — HTTP smoke** runs the script against Uvicorn + Postgres.
- `RequestIDMiddleware`: echoes or generates **`X-Request-ID`** on API responses.

### Changed

- **License**: MIT → **Apache License 2.0** (see `LICENSE`).
- Docker Compose: **GraphJin** included in the default stack (localhost:8080); config lives under `infra/graphjin/`.

## [0.7.4] — 2026-05-01

### Changed

- CONTRIBUTING: PR checklist (frontend build, `tsc`, compliance-engine pytest), architecture rules (GraphJin reads / FastAPI writes, human review threshold, tenant isolation), support email.
- SECURITY: vulnerability reporting SLA, security architecture table, development limitations, EU AI Act / NIS2 notes.
- `.env.example`: Postgres, FastAPI, GraphJin, and optional service variables.

## [0.7.3] — 2026-04-30

### Added

- GitHub documentation bundle (changelog, contributing, security patterns).

## [0.7.2] — 2026-04-30

### Fixed

- Audit Report Generator reads real DB data.
- `assessment_results`: added `status` / `risk_level` / `trend` columns plus unique constraint.
- Reports endpoint pulls real findings (10 items).
- Posture endpoint reads from DB instead of hardcoded `PostureCalculator`.
- Regulatory exposure computed from actual scores.
- Framework scores now varied: NIS2 44% CRITICAL, EU AI Act 41% CRITICAL, Cyber Essentials 78% MEDIUM.

## [0.7.1] — 2026-04-30

### Added

- Security hardening: JWT signing secret from environment (`JWT_SECRET` or `CORTEX_SECRET_KEY`); SlowAPI rate limiting on sensitive auth routes (`10/minute` for token, `5/minute` for registration); security headers middleware; optional extra CORS origin via `FRONTEND_URL`.

## [0.7.0] — 2026-04-30

### Added

- Regulation Intel, Evidence Vault, AI Systems — v0.7.0.

## [0.6.0] — 2026-04-30

### Added

- Animated assessment stream on onboarding (merged via assessment-stream work).

## [0.5.1] — 2026-04-30

### Fixed

- Onboarding step 3 — assessment button navigates to dashboard.

## [0.5.0] — 2026-04-20

### Added

- GRC skills integration — authoritative framework knowledge.

## [0.3.0] — 2026-02-23

### Added

- Frontend rewrite merged (SPA structure and compliance UI foundations).

## [0.2.0] — 2026-02-22

### Added

- JWT authentication with RBAC.

## [0.1.0] — 2026-02

### Added

- Initial CORTEX platform scaffold and compliance API foundations (pre–v0.2.0 tag era; see git history for detail).
