from __future__ import annotations

import ast
from pathlib import Path

from fastapi import FastAPI

from api.main import app

ROOT = Path(__file__).resolve().parents[1]
PRODUCT_ROOTS = ("api", "core", "db", "frontend/src")


def _paths(application: FastAPI) -> set[str]:
    return set(application.openapi()["paths"])


def test_astra_api_exposes_learning_product_routes() -> None:
    paths = _paths(app)

    assert "/health" in paths
    assert "/ready" in paths
    assert "/api/v1/auth/token" in paths
    assert "/api/v1/auth/users" in paths
    assert "/api/v1/learning/scenarios" in paths
    assert "/api/v1/learning/competency" in paths
    assert "/api/v1/skills/practices" in paths
    assert "/api/v1/diagnostic/attempts" in paths
    assert "/api/v1/diagnostic/attempts/{attempt_id}/complete" in paths
    assert "/api/v1/curriculum/practices" in paths
    assert "/api/v1/curriculum/tracks" in paths
    assert "/api/v1/curriculum/me/learning-plan" in paths
    assert "/api/v1/organisations/{org_id}" in paths


def test_cortex_operational_routes_are_not_mounted() -> None:
    paths = _paths(app)

    blocked = {
        "/api/v1/assessments/run",
        "/api/v1/assessments/review-queue",
        "/api/v1/audit",
        "/api/audit/decision",
        "/api/v1/compliance/overview",
        "/api/v1/findings",
        "/api/v1/groups",
        "/api/v1/ingest",
        "/api/v1/system/agent-status",
        "/api/v1/system/ztaip-status",
    }

    assert paths.isdisjoint(blocked)


def test_product_trees_do_not_import_legacy() -> None:
    """A mounted module must not import the unpackaged legacy tree."""
    offenders: list[str] = []
    for relative in PRODUCT_ROOTS:
        root = ROOT / relative
        for path in root.rglob("*"):
            if path.suffix not in {".py", ".ts", ".tsx"} or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            if "legacy/" in text or "from legacy" in text or "import legacy" in text:
                offenders.append(str(path.relative_to(ROOT)))
            if path.suffix != ".py":
                continue
            tree = ast.parse(text)
            for node in ast.walk(tree):
                modules: list[str] = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules = [node.module]
                if any(module == "legacy" or module.startswith("legacy.") for module in modules):
                    offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_legacy_is_outside_image_build_contexts() -> None:
    """Nothing under legacy/ is a COPY source or survives the dockerignore."""
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert any(line.strip() == "legacy" for line in dockerignore.splitlines())
    frontend_ignore = (ROOT / "frontend" / ".dockerignore").read_text(encoding="utf-8")
    assert any(line.strip() == "legacy" for line in frontend_ignore.splitlines())

    for dockerfile in (ROOT / "Dockerfile", ROOT / "frontend" / "Dockerfile"):
        for line in dockerfile.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped.startswith("COPY "):
                continue
            assert "legacy" not in stripped

    copied_roots = ("api", "compliance", "core", "db", "ontology", "content", "contrib", "migrations", "frontend/src")
    leaked = [
        path.relative_to(ROOT).as_posix()
        for root_name in copied_roots
        for path in (ROOT / root_name).rglob("*")
        if path.is_file() and "legacy" in path.relative_to(ROOT).parts
    ]
    assert leaked == []
