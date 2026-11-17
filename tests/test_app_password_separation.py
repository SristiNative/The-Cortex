"""S-01: the API must not receive the migration superuser password."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _anchor(compose_path: Path) -> str:
    text = compose_path.read_text(encoding="utf-8")
    anchor, separator, _services = text.partition("\nservices:\n")
    assert separator, f"{compose_path} has no services block"
    return anchor


def test_release_api_anchor_does_not_use_migration_password() -> None:
    anchor = _anchor(ROOT / "release" / "compose.yml")
    assert "CORTEX_APP_PASSWORD" in anchor
    assert "POSTGRES_PASSWORD" not in anchor


def test_dev_api_anchor_does_not_use_migration_password() -> None:
    anchor = _anchor(ROOT / "compose.dev.yml")
    assert "CORTEX_APP_PASSWORD" in anchor
    assert "POSTGRES_PASSWORD" not in anchor


def test_schema_apply_does_not_copy_migration_password() -> None:
    text = (ROOT / "scripts" / "apply_cortex_schema.sh").read_text(encoding="utf-8")
    assert '--set=app_password="$PGPASSWORD"' not in text
    assert "app_password=\"$PGPASSWORD\"" not in text
    assert "CORTEX_APP_PASSWORD" in text
    assert "NOBYPASSRLS" in text
    assert "NOCREATEROLE" in text


def test_install_generates_a_separate_app_password() -> None:
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "POSTGRES_PASSWORD=${db_password}" in text
    assert "CORTEX_APP_PASSWORD=${app_password}" in text
    assert "require_distinct_app_password" in text


def test_upgrade_rotates_app_password_after_backup() -> None:
    text = (ROOT / "scripts" / "upgrade.sh").read_text(encoding="utf-8")
    assert "ensure_distinct_app_password" in text
    assert text.index("backup.sh") < text.index("compose up")
    assert "http://127.0.0.1:8000/ready" in text


def test_release_gate_password_probe_is_not_loopback_trust() -> None:
    text = (ROOT / "scripts" / "ci-release-gates.sh").read_text(encoding="utf-8")
    assert "-h 127.0.0.1" not in text
    assert "-h postgres" in text


def test_playwright_job_sets_app_role_password() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    playwright = text.split("name: Frontend — Playwright", 1)[1].split("name: Backend — Mypy", 1)[0]
    assert "CORTEX_APP_PASSWORD:" in playwright


def test_verify_sh_sets_app_password_before_schema_apply() -> None:
    text = (ROOT / "scripts" / "verify.sh").read_text(encoding="utf-8")
    assert 'export CORTEX_APP_PASSWORD="$PG_PASSWORD"' in text
    assert "migration script copies" not in text


def test_role_boundary_sql_checks_attributes_and_ownership() -> None:
    text = (ROOT / "scripts" / "assert_cortex_app_boundary.sql").read_text(encoding="utf-8")
    assert "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb" in text
    assert "FROM pg_class c" in text
    assert "relkind IN ('r', 'p')" in text


def _run_password_helper(env_file: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && ensure_distinct_app_password',
            "bash",
            str(ROOT / "scripts" / "release-common.sh"),
        ],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "ASTRA_ENV_FILE": str(env_file)},
    )


def _app_password(env_file: Path) -> str:
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("CORTEX_APP_PASSWORD="):
            return line.split("=", 1)[1]
    raise AssertionError("CORTEX_APP_PASSWORD was not written")


def test_missing_app_password_is_generated_distinct_from_migration_password(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("POSTGRES_PASSWORD=shared-secret\n", encoding="utf-8")
    completed = _run_password_helper(env_file)
    assert completed.returncode == 0, completed.stderr
    generated = _app_password(env_file)
    assert generated != "shared-secret"
    assert len(generated) == 48
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600


def test_shared_app_password_is_rotated(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "POSTGRES_PASSWORD=shared-secret\nCORTEX_APP_PASSWORD=shared-secret\n",
        encoding="utf-8",
    )
    completed = _run_password_helper(env_file)
    assert completed.returncode == 0, completed.stderr
    assert _app_password(env_file) != "shared-secret"


def test_distinct_app_password_is_kept(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "export CORTEX_APP_PASSWORD=app-secret-value\nPOSTGRES_PASSWORD=migration-secret\n",
        encoding="utf-8",
    )
    completed = _run_password_helper(env_file)
    assert completed.returncode == 0, completed.stderr
    text = env_file.read_text(encoding="utf-8")
    assert "CORTEX_APP_PASSWORD=app-secret-value\n" in text
    assert "export CORTEX_APP_PASSWORD" not in text
    assert text.count("CORTEX_APP_PASSWORD=") == 1


def _run_config_check(config: str, *, app_password: str, migration_password: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "assert_api_db_password.py")],
        check=False,
        capture_output=True,
        text=True,
        input=config,
        env={
            **os.environ,
            "CORTEX_APP_PASSWORD": app_password,
            "POSTGRES_PASSWORD": migration_password,
        },
    )


def test_resolved_api_config_accepts_separate_app_password() -> None:
    config = """
services:
  api:
    environment:
      DATABASE_URL: postgresql+asyncpg://cortex_app:app-secret@postgres:5432/cortex
      JWT_SECRET: not-a-database-password
  postgres:
    environment:
      POSTGRES_PASSWORD: migration-secret
"""
    completed = _run_config_check(
        config,
        app_password="app-secret",
        migration_password="migration-secret",
    )
    assert completed.returncode == 0, completed.stderr
    assert "POSTGRES_PASSWORD" not in completed.stdout


def test_resolved_api_config_rejects_superuser_password() -> None:
    config = """
services:
  api:
    environment:
      POSTGRES_PASSWORD: migration-secret
      DATABASE_URL: postgresql+asyncpg://cortex_app:migration-secret@postgres:5432/cortex
"""
    completed = _run_config_check(
        config,
        app_password="app-secret",
        migration_password="migration-secret",
    )
    assert completed.returncode != 0
    assert "POSTGRES_PASSWORD" in completed.stderr
