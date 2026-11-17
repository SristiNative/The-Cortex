# tests/test_framework_claims.py — README live-framework claims must match scenario tags.
#
# The checker is standalone (stdlib only). These tests call the same CLI CI runs.

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_framework_claims.py"
README = ROOT / "README.md"
ARCHITECTURE = ROOT / "docs" / "ARCHITECTURE.md"
DEMO_GUIDE = ROOT / "docs" / "DEMO_GUIDE.md"
PLANNED = "GDPR mapping planned"


def _run(
    readme: Path | None = None,
    scenarios: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(SCRIPT)]
    if readme is not None:
        command.extend(["--readme", str(readme)])
    if scenarios is not None:
        command.extend(["--scenarios", str(scenarios)])
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )


def _write_corpus(directory: Path, frameworks: list[str]) -> Path:
    path = directory / "scenarios.json"
    path.write_text(
        json.dumps({"scenarios": [{"frameworks": frameworks}]}),
        encoding="utf-8",
    )
    return path


def test_shipped_readme_live_frameworks_have_tagged_practices() -> None:
    """The published README may not call a framework live when no scenario is tagged."""
    result = _run()
    assert result.returncode == 0, result.stderr + result.stdout
    assert "ISO 27001:" in result.stdout
    assert "GDPR" not in result.stdout

    readme = README.read_text(encoding="utf-8")
    architecture = ARCHITECTURE.read_text(encoding="utf-8")
    demo = DEMO_GUIDE.read_text(encoding="utf-8")
    assert PLANNED in readme
    assert PLANNED in architecture
    assert PLANNED in demo
    assert "GDPR is enabled" not in demo
    assert "or GDPR" not in architecture


def test_live_claim_with_zero_tagged_practices_fails(tmp_path: Path) -> None:
    """Failure path: a live README row for an untagged framework exits non-zero."""
    readme = tmp_path / "README.md"
    readme.write_text(
        "\n".join(
            [
                "| Framework | Status | Practices |",
                "|-----------|--------|-----------|",
                "| ISO 27001 | Live in the Practice Library | 1 |",
                "| GDPR | Live in the Practice Library | 15 |",
            ]
        ),
        encoding="utf-8",
    )
    scenarios = _write_corpus(tmp_path, ["iso27001"])

    result = _run(readme, scenarios)

    assert result.returncode == 1
    assert "GDPR" in result.stderr
    assert "0 tagged practices" in result.stderr
    assert "ISO 27001" not in result.stderr


def test_planned_status_is_not_a_live_claim(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text(
        "\n".join(
            [
                "| Framework | Status | Practices |",
                "|-----------|--------|-----------|",
                "| ISO 27001 | Live in the Practice Library | 1 |",
                "| GDPR | GDPR mapping planned | — |",
            ]
        ),
        encoding="utf-8",
    )
    scenarios = _write_corpus(tmp_path, ["iso27001-2022"])

    result = _run(readme, scenarios)

    assert result.returncode == 0, result.stderr
    assert "ISO 27001:" in result.stdout
    assert "GDPR" not in result.stdout


def test_ci_workflow_runs_framework_claim_check() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    marker = "python scripts/check_framework_claims.py"
    assert marker in text
    window = text[max(0, text.index(marker) - 400) : text.index(marker) + len(marker)]
    assert "continue-on-error" not in window
