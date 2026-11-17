"""S-08 contract: verify.sh and the CI mypy/Playwright jobs.

These assertions fail on main, where neither the one-command harness nor the
two jobs exist, and pass once the gates are wired. They pin the commands so
the blocking mypy slice cannot silently widen into report-only, and so a new
Playwright spec under frontend/e2e/ is collected without a workflow edit.
"""

from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github" / "workflows" / "ci.yml"
VERIFY = ROOT / "scripts" / "verify.sh"
PACKAGE = ROOT / "frontend" / "package.json"

# Strict on the three security-critical modules only. --follow-imports=silent
# keeps that strictness from failing the job on the untyped modules they call.
STRICT_MYPY = (
    "mypy --strict --follow-imports=silent "
    "core/security.py core/tenant.py core/audit_fabric.py"
)
# Report-only covers the rest of the three trees. The three modules above are
# excluded so a loose run cannot mask a strict failure.
REPORT_MYPY = (
    "mypy api core db "
    "--exclude '(^|/)core/(security|tenant|audit_fabric)\\.py$'"
)

# Jobs that already gate main. S-08 adds jobs; it must not retune these.
EXISTING_JOB_MARKERS = (
    "name: Frontend — Build + Lint",
    "npx tsc --noEmit",
    "npm run lint",
    "npm run test\n",
    "npm run build",
    "npm audit --omit=dev --audit-level=high",
    "ruff check $paths --ignore E501",
    "bandit -r api core compliance db ontology -ll --skip B101",
    "pytest -q --tb=short",
    "bash scripts/smoke_happy_path.sh",
    "pip-audit",
    "gitleaks/gitleaks-action@v3",
    "./scripts/ci-release-gates.sh",
)


def _ci() -> str:
    assert CI.is_file(), f"missing workflow: {CI}"
    return CI.read_text(encoding="utf-8")


def _verify() -> str:
    assert VERIFY.is_file(), f"missing harness: {VERIFY}"
    return VERIFY.read_text(encoding="utf-8")


def test_existing_ci_jobs_keep_their_commands() -> None:
    text = _ci()
    for marker in EXISTING_JOB_MARKERS:
        assert marker in text, f"existing CI command changed or removed: {marker!r}"
    # The only continue-on-error this workflow may have is the new report-only
    # mypy step. A second one would be an existing gate going soft.
    assert text.count("continue-on-error:") == 1
    assert "|| true" not in text


def test_ci_mypy_job_is_strict_on_three_files_and_report_only_elsewhere() -> None:
    text = _ci()
    assert "name: Backend — Mypy" in text
    assert STRICT_MYPY in text
    assert REPORT_MYPY in text

    strict_at = text.index(STRICT_MYPY)
    report_at = text.index(REPORT_MYPY)
    continue_at = text.index("continue-on-error: true")
    # The report-only step is the one marked continue-on-error, and it comes
    # after the blocking strict step so a strict failure stops the job first.
    assert strict_at < report_at
    assert report_at - 400 < continue_at < report_at


def test_ci_playwright_job_runs_the_suite_and_uploads_traces() -> None:
    text = _ci()
    package = json.loads(PACKAGE.read_text(encoding="utf-8"))
    e2e_script = package["scripts"]["test:e2e"]

    assert e2e_script == "playwright test"
    assert "name: Frontend — Playwright" in text
    # Installed Playwright accepts --trace and not --video. Video is config,
    # switched on with PLAYWRIGHT_VIDEO so the flag cannot be a no-op.
    assert "PLAYWRIGHT_VIDEO=on npm run test:e2e -- --trace on" in text
    assert 'video: process.env.PLAYWRIGHT_VIDEO === "on" ? "on" : "off"' in (
        ROOT / "frontend" / "playwright.config.ts"
    ).read_text(encoding="utf-8")
    assert "actions/upload-artifact@v7" in text
    assert "frontend/test-results/" in text
    assert "if: always()" in text
    # Naming a spec here would drop S-02/S-03 journeys when they land.
    assert "login-dashboard.spec.ts" not in text
    assert "accessibility.spec.ts" not in text
    assert "--host 127.0.0.1" in text


def test_verify_script_runs_the_full_harness() -> None:
    script = _verify()
    assert script.startswith("#!/usr/bin/env bash\n")
    assert "set -euo pipefail" in script
    assert VERIFY.stat().st_mode & 0o111, "scripts/verify.sh must be executable"

    for token in (
        "apply_cortex_schema.sh",
        "ruff check api core compliance db ontology tests --ignore E501",
        "bandit -r api core compliance db ontology -ll --skip B101",
        STRICT_MYPY,
        REPORT_MYPY,
        "pytest -q --tb=short",
        "npx tsc --noEmit",
        "npm run lint",
        "npm run test",
        "npm run build",
        "smoke_happy_path.sh",
        "playwright test",
        "--trace on",
        "PLAYWRIGHT_VIDEO=on",
        ".evidence",
        "127.0.0.1",
        "initdb",
        "postgres:16",
    ):
        assert token in script, f"verify.sh is missing {token!r}"

    assert "0.0.0.0" not in script
    assert "login-dashboard.spec.ts" not in script
    assert "accessibility.spec.ts" not in script
