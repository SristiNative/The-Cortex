#!/usr/bin/env python3
"""Fail when a resolved Compose config gives the API the migration password.

Reads `docker compose config` YAML on stdin. The api service environment must
log in as cortex_app with CORTEX_APP_PASSWORD and must not define
POSTGRES_PASSWORD. The migration password is compared as the URL password,
not as a substring, because the app password may contain the same words.
"""

from __future__ import annotations

import os
import sys
from urllib.parse import unquote, urlparse


def _unquote(value: str) -> str:
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1]
    return text


def service_environments(config_text: str) -> dict[str, dict[str, str]]:
    """Parse the service environment maps from `docker compose config` output."""
    environments: dict[str, dict[str, str]] = {}
    service: str | None = None
    in_environment = False
    environment_indent = 0
    for raw_line in config_text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        line = raw_line.strip()
        if indent == 2 and line.endswith(":") and not line.startswith("-"):
            service = line[:-1]
            in_environment = False
            environments.setdefault(service, {})
            continue
        if service is None:
            continue
        if indent == 4 and line == "environment:":
            in_environment = True
            environment_indent = indent
            continue
        if not in_environment:
            continue
        if indent <= environment_indent:
            in_environment = False
            continue
        if line.startswith("- "):
            item = line[2:]
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            environments[service][_unquote(key)] = _unquote(value)
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        environments[service][_unquote(key)] = _unquote(value)
    return environments


def assert_api_password_separated(
    environments: dict[str, dict[str, str]],
    *,
    app_password: str,
    migration_password: str,
) -> None:
    api_env = environments.get("api")
    if api_env is None:
        raise SystemExit("resolved compose config has no api service")
    if "POSTGRES_PASSWORD" in api_env:
        raise SystemExit("api service environment contains POSTGRES_PASSWORD")
    database_url = api_env.get("DATABASE_URL", "")
    parsed = urlparse(database_url.replace("postgresql+asyncpg://", "postgresql://", 1))
    password = unquote(parsed.password or "")
    if parsed.username != "cortex_app":
        raise SystemExit("api DATABASE_URL does not log in as cortex_app")
    if not app_password or password != app_password:
        raise SystemExit("api DATABASE_URL does not use CORTEX_APP_PASSWORD")
    if password == migration_password:
        raise SystemExit("api DATABASE_URL contains the migration password")


def main() -> None:
    app_password = os.environ.get("CORTEX_APP_PASSWORD", "")
    migration_password = os.environ.get("POSTGRES_PASSWORD", "")
    if not app_password or not migration_password:
        raise SystemExit("CORTEX_APP_PASSWORD and POSTGRES_PASSWORD must be set")
    environments = service_environments(sys.stdin.read())
    assert_api_password_separated(
        environments,
        app_password=app_password,
        migration_password=migration_password,
    )
    keys = ", ".join(sorted(environments["api"]))
    print(f"api environment keys: {keys}")


if __name__ == "__main__":
    main()
