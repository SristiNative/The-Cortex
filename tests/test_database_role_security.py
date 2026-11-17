from __future__ import annotations

import inspect

import pytest

from db.session import _validate_application_role_row, assert_application_role_is_rls_safe


def test_non_bypass_application_role_is_accepted() -> None:
    _validate_application_role_row(
        {
            "role_name": "cortex_app",
            "rolsuper": False,
            "rolbypassrls": False,
            "owns_tables": False,
        }
    )


@pytest.mark.parametrize(
    ("rolsuper", "rolbypassrls"),
    [(True, False), (False, True), (True, True)],
)
def test_privileged_application_role_is_rejected(
    rolsuper: bool,
    rolbypassrls: bool,
) -> None:
    with pytest.raises(RuntimeError, match="Unsafe DATABASE_URL"):
        _validate_application_role_row(
            {
                "role_name": "unsafe_role",
                "rolsuper": rolsuper,
                "rolbypassrls": rolbypassrls,
                "owns_tables": False,
            }
        )


def test_application_role_that_owns_tables_is_rejected() -> None:
    with pytest.raises(RuntimeError, match="owns database tables"):
        _validate_application_role_row(
            {
                "role_name": "cortex_app",
                "rolsuper": False,
                "rolbypassrls": False,
                "owns_tables": True,
            }
        )


def test_missing_table_ownership_metadata_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="Unable to verify"):
        _validate_application_role_row(
            {
                "role_name": "cortex_app",
                "rolsuper": False,
                "rolbypassrls": False,
            }
        )


def test_startup_assertion_queries_pg_class_ownership() -> None:
    source = inspect.getsource(assert_application_role_is_rls_safe)
    assert "pg_class" in source
    assert "owns_tables" in source


def test_missing_role_metadata_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="Unable to verify"):
        _validate_application_role_row(None)
