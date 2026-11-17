# tests/test_production_dev_secrets.py — production must not boot on burned dev secrets.
#
# Import-time guards in core.security run in a subprocess. Assertions avoid
# printing secret values so a failure log stays free of them.

from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_STRIP = (
    "JWT_SECRET",
    "CORTEX_SECRET_KEY",
    "CORTEX_TESTING",
    "CORTEX_ALLOW_DEV_JWT_SECRET",
    "CORTEX_ENABLE_DEMO_USERS",
    "CORTEX_LEGACY_DEMO_PASSWORD",
    "CORTEX_ALLOW_TOKEN_BYPASS",
    "CORTEX_TOKEN_BYPASS_VALUE",
    "CORTEX_ENVIRONMENT",
    "CORTEX_ENV",
    "APP_ENV",
    "ENVIRONMENT",
)

_NON_DEV_SECRET = "unit-test-secret-minimum-32-characters-xx"

_DEV_INSTRUCTION_FILES = (
    "AGENTS.md",
    ".cursor/environment.json",
    "docs/CORTEX_SETUP.md",
    "scripts/run-api.sh",
)


def _run(code: str, **overrides: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in _STRIP}
    env["PYTHONPATH"] = "."
    env.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=60,
        check=False,
    )


def _assert_refused(result: subprocess.CompletedProcess[str], reason: str) -> None:
    if result.returncode == 0:
        raise AssertionError(reason)
    from core.burned_dev_secrets import BURNED_DEV_SECRETS

    combined = result.stdout + result.stderr
    for secret in BURNED_DEV_SECRETS:
        if secret and secret in combined:
            raise AssertionError("startup error echoed a secret value")


def test_production_rejects_missing_and_burned_jwt_secrets() -> None:
    """Production refuses no key, the built-in placeholder, and other burned values."""
    accepted = _run(
        "import core.security",
        CORTEX_ENVIRONMENT="production",
        JWT_SECRET=_NON_DEV_SECRET,
    )
    if accepted.returncode != 0:
        raise AssertionError("production rejected a non-dev JWT_SECRET")

    missing = _run(
        "import core.security",
        CORTEX_ENVIRONMENT="production",
        CORTEX_ALLOW_DEV_JWT_SECRET="1",
        CORTEX_TESTING="1",
    )
    _assert_refused(missing, "production started without JWT_SECRET")
    if "JWT_SECRET" not in missing.stderr:
        raise AssertionError("production refusal did not mention JWT_SECRET")

    from core.burned_dev_secrets import BURNED_DEV_SECRETS

    for secret in sorted(BURNED_DEV_SECRETS):
        as_jwt = _run(
            "import core.security",
            CORTEX_ENVIRONMENT="production",
            JWT_SECRET=secret,
        )
        _assert_refused(as_jwt, "production started with a burned dev JWT secret")
        as_alias = _run(
            "import core.security",
            CORTEX_ENVIRONMENT="production",
            CORTEX_SECRET_KEY=secret,
        )
        _assert_refused(as_alias, "production started with a burned dev CORTEX_SECRET_KEY")


def test_dev_instructions_have_no_burned_secrets_and_bind_loopback() -> None:
    from core.burned_dev_secrets import BURNED_DEV_SECRETS

    for rel in _DEV_INSTRUCTION_FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for secret in BURNED_DEV_SECRETS:
            if secret in text:
                raise AssertionError(f"{rel} contains a burned dev secret")
        if "0.0.0.0" in text:
            raise AssertionError(f"{rel} binds all interfaces")
        if rel != "docs/CORTEX_SETUP.md" and "127.0.0.1" not in text:
            raise AssertionError(f"{rel} does not mention the loopback address")
    setup = (ROOT / "docs/CORTEX_SETUP.md").read_text(encoding="utf-8")
    if "--host 127.0.0.1" not in setup:
        raise AssertionError("docs/CORTEX_SETUP.md does not bind the API to loopback")


def test_compose_drops_stub_secrets_and_dev_ports_are_loopback() -> None:
    dev = (ROOT / "compose.dev.yml").read_text(encoding="utf-8")
    release = (ROOT / "release/compose.yml").read_text(encoding="utf-8")
    for name, text in (("compose.dev.yml", dev), ("release/compose.yml", release)):
        if "COMPLIANCE_ENGINE_STUB_" in text:
            raise AssertionError(f"{name} still references COMPLIANCE_ENGINE_STUB_")
    published = [
        line.strip()
        for line in dev.splitlines()
        if line.strip().startswith("- ") and ":" in line
    ]
    port_lines = [line for line in published if re.search(r":\d+", line)]
    if not port_lines:
        raise AssertionError("compose.dev.yml publishes no ports")
    for line in port_lines:
        if "127.0.0.1:" not in line:
            raise AssertionError("compose.dev.yml publishes a port outside loopback")
    # Application code must not read the unused stub settings. The assertion
    # text in this test mentions the variable prefix, so skip tests/.
    skipped = {".venv", "venv", "__pycache__", ".git", "tests"}
    for path in ROOT.rglob("*.py"):
        if skipped.intersection(path.parts):
            continue
        if "COMPLIANCE_ENGINE_STUB_" in path.read_text(encoding="utf-8", errors="ignore"):
            raise AssertionError(f"{path.relative_to(ROOT)} still references COMPLIANCE_ENGINE_STUB_")


def test_gitleaks_rule_matches_known_dev_strings() -> None:
    text = (ROOT / ".gitleaks.toml").read_text(encoding="utf-8")
    if "astra-burned-dev-credential" not in text:
        raise AssertionError("custom gitleaks rule id missing")
    match = re.search(r"regex\s*=\s*'''(.+?)'''", text, re.S)
    if match is None:
        raise AssertionError("custom gitleaks regex missing")
    pattern = re.compile(match.group(1))
    from core.burned_dev_secrets import GITLEAKS_DEV_STRINGS

    for secret in GITLEAKS_DEV_STRINGS:
        if pattern.search(secret) is None:
            raise AssertionError("custom gitleaks rule does not match a known dev string")
    if "useDefault = true" not in text:
        raise AssertionError("gitleaks config must keep the default rules")


def test_generate_dev_env_writes_gitignored_random_values() -> None:
    script = ROOT / "scripts" / "generate_dev_env.sh"
    if not script.is_file():
        raise AssertionError("scripts/generate_dev_env.sh is missing")
    destination = ROOT / ".env.local.s06-test"
    destination.unlink(missing_ok=True)
    try:
        first = subprocess.run(
            ["bash", str(script)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "DEV_ENV_FILE": str(destination)},
        )
        if first.returncode != 0:
            raise AssertionError("generate_dev_env.sh failed")
        mode = stat.S_IMODE(destination.stat().st_mode)
        if mode & 0o077:
            raise AssertionError("generated env file is group or world accessible")
        text = destination.read_text(encoding="utf-8")
        for key in ("POSTGRES_PASSWORD=", "JWT_SECRET=", "DATABASE_URL="):
            if key not in text:
                raise AssertionError(f"generated env file is missing {key.rstrip('=')}")
        from core.burned_dev_secrets import BURNED_DEV_SECRETS

        for secret in BURNED_DEV_SECRETS:
            if secret in text:
                raise AssertionError("generated env file reused a burned dev secret")
        second = subprocess.run(
            ["bash", str(script)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            env={**os.environ, "DEV_ENV_FILE": str(destination)},
        )
        if second.returncode != 0:
            raise AssertionError("generate_dev_env.sh failed on second run")
        if destination.read_text(encoding="utf-8") != text:
            raise AssertionError("generate_dev_env.sh rotated an existing env file")
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", ".env.local"],
            cwd=ROOT,
            check=False,
        )
        if ignored.returncode != 0:
            raise AssertionError(".env.local is not gitignored")
    finally:
        destination.unlink(missing_ok=True)
