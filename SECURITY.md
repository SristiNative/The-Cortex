# Security Policy

## Supported Versions

| Version | Supported |
|---------|-----------|
| 0.7.x   | ✅ Yes    |
| below 0.7 | ❌ No     |

## Burned development credentials

Development credentials were committed in `.cursor/environment.json`, `AGENTS.md`, `.cursor/install.sh`, `docs/CORTEX_SETUP.md`, and related docs and scripts. The affected settings are `JWT_SECRET`, `POSTGRES_PASSWORD` / `PGPASSWORD`, `COMPLIANCE_ENGINE_STUB_PASSWORD`, `COMPLIANCE_ENGINE_STUB_ACCESS_TOKEN`, `CORTEX_LEGACY_DEMO_PASSWORD`, and the built-in JWT placeholder `_DEV_SECRET_DEFAULT` (defined in `core/burned_dev_secrets.py` and used by `core/security.py`).

Those values are burned. Do not use them anywhere, including local development. Git history was not rewritten: the values remain in older commits and in public forks and clones, and rewriting history would not unpublish them. Anything that was used outside local development is rotated by the repository owner before the change that records this note is merged.

Production startup refuses to run when `JWT_SECRET` (or `CORTEX_SECRET_KEY`) is missing or equal to one of these known development values. A custom gitleaks rule fails CI if the known strings are added again outside the denylist module and the gitleaks config.

## Reporting a Vulnerability

**Do NOT open a public GitHub issue for security vulnerabilities.**

Email: [support@astralabs-ai.net](mailto:support@astralabs-ai.net)

Please include:

- Description of the vulnerability
- Steps to reproduce
- Potential impact assessment
- Suggested remediation (if known)

We respond within 48 hours and patch critical issues within 7 days.

## Security Architecture

| Control              | Implementation               |
|----------------------|------------------------------|
| Authentication       | JWT HS256, 1h default expiry; rotating refresh tokens |
| Passwords            | bcrypt 12 rounds             |
| Rate limiting        | 10/min login, 5/min register |
| Security headers     | CSP, X-Frame-Options, nosniff; HSTS on production HTTPS |
| CORS                 | Allowlist only               |
| SQL injection        | Parameterised queries only   |
| Evidence integrity   | SHA-256 hash chain           |
| Tenant isolation     | `org_id` scoping on all queries |
| LLM calls            | `core/llm` multi-provider router (Anthropic, OpenAI, stub); CircuitBreaker on ingest; no document body in audit payloads |
| Supply chain (CI)    | `pip-audit` and `npm audit` (high severity threshold for npm) on push/PR to `main` |

## Password reset

An organisation administrator issues a single-use reset link from **Settings → Users**, or with `scripts/issue_password_reset.py`. The link expires (default 60 minutes, `CORTEX_PASSWORD_RESET_TTL_MINUTES`, maximum 24 hours). Only a SHA-256 hash of the token is stored. Redeeming the link sets the new password, ends every session for that user, and clears a login lock (`failed_login_attempts` and `locked_until`) so the new password is not refused for the rest of the lock window.

The link uses a URL fragment (`/reset-password#token=...`). The fragment is not sent to the API and is not written in request logs. Do not log the link. `CORTEX_DEBUG_RESET_LINK` is not a delivery channel and does not print a token preview.

There is no email or SMTP delivery in this release. That is deferred to 1.2. `POST /api/v1/auth/forgot-password` does not create a reset token; it tells the caller to contact their organisation administrator.

## LLM configuration

| Variable | Purpose |
|----------|---------|
| `CORTEX_LLM_PROVIDERS` | Comma-separated chain, e.g. `anthropic,openai,stub` (default) |
| `ANTHROPIC_API_KEY` | Anthropic Messages API |
| `ANTHROPIC_MODEL` | Model id (default `claude-sonnet-4-20250514`) |
| `OPENAI_API_KEY` | Optional OpenAI fallback |
| `OPENAI_MODEL` | OpenAI model (default `gpt-4o-mini`) |

See [docs/LLM_PROVIDERS.md](docs/LLM_PROVIDERS.md).

## Verification reports

Before release, run the living checklist in [docs/RELEASE_QA.md](docs/RELEASE_QA.md).

Historical snapshots (not current posture) live under [docs/archive/](docs/archive/):

| Report | Purpose |
|--------|---------|
| [docs/archive/QA-REPORT.md](docs/archive/QA-REPORT.md) | Dated QA / smoke log |
| [docs/archive/SAST-REPORT.md](docs/archive/SAST-REPORT.md) | Dated SAST / dependency audit |
| [docs/archive/SECURITY_REPORT.md](docs/archive/SECURITY_REPORT.md) | Dated security posture note |

## Known Development Limitations

- **JWT_SECRET** — required. Production also refuses known development values. See "Burned development credentials" above. Generate a unique value per environment.
- **CORS** — set `FRONTEND_URL` env var to your production domain.
- **HTTPS** — terminate TLS at the production proxy/CDN and set
  `CORTEX_ENVIRONMENT=production` plus `CORTEX_HTTPS_ENABLED=1`.
- **Frontend headers** — the API middleware cannot secure a separately served SPA.
  Configure CSP and HSTS on the HTTPS proxy/CDN serving `frontend/`, validate the
  policy in report-only mode, then enforce it.

## EU AI Act Compliance Note

Astra GRC governs its own AI under EU AI Act Art.14. Every automated compliance decision with confidence below **0.75** routes through the Human Review Queue. The Evidence Vault (SHA-256 hash chain) provides the audit trail required under NIS2 Art.20.
