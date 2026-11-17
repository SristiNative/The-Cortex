from __future__ import annotations

from fastapi import Request

from api.limits import authenticated_rate_limit_key, client_ip_rate_limit_key
from core.security import create_access_token


def _request(
    *,
    forwarded_for: str | None = None,
    authorization: str | None = None,
    api_key: str | None = None,
    client_host: str = "203.0.113.10",
) -> Request:
    headers = []
    if forwarded_for is not None:
        headers.append((b"x-forwarded-for", forwarded_for.encode()))
    if authorization is not None:
        headers.append((b"authorization", authorization.encode()))
    if api_key is not None:
        headers.append((b"x-api-key", api_key.encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": headers,
            "client": (client_host, 4321),
            "server": ("testserver", 80),
            "scheme": "http",
            "query_string": b"",
        }
    )


def test_forwarded_for_is_ignored_by_default(monkeypatch) -> None:
    monkeypatch.delenv("CORTEX_TRUST_PROXY_HEADERS", raising=False)
    request = _request(forwarded_for="198.51.100.7")
    assert client_ip_rate_limit_key(request) == "203.0.113.10"


def test_forwarded_for_requires_explicit_trusted_proxy(monkeypatch) -> None:
    monkeypatch.setenv("CORTEX_TRUST_PROXY_HEADERS", "true")
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    # The trusted proxy attests the last hop. A caller-supplied prefix must not
    # select the bucket (nginx used to append that prefix).
    request = _request(forwarded_for="198.51.100.7, 203.0.113.2")
    assert client_ip_rate_limit_key(request) == "203.0.113.2"


def test_forged_forwarded_prefix_does_not_change_bucket(monkeypatch) -> None:
    monkeypatch.setenv("CORTEX_TRUST_PROXY_HEADERS", "1")
    monkeypatch.delenv("FORWARDED_ALLOW_IPS", raising=False)
    attested = "203.0.113.2"
    first = client_ip_rate_limit_key(_request(forwarded_for=f"198.51.100.7, {attested}"))
    forged = client_ip_rate_limit_key(_request(forwarded_for=f"203.0.113.99, {attested}"))
    assert first == forged == attested


def test_trusted_peer_skips_proxy_addresses_from_the_right(monkeypatch) -> None:
    monkeypatch.setenv("CORTEX_TRUST_PROXY_HEADERS", "1")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.28.10.0/24")
    request = _request(
        forwarded_for="198.51.100.7, 203.0.113.10, 172.28.10.5",
        client_host="172.28.10.8",
    )
    assert client_ip_rate_limit_key(request) == "203.0.113.10"


def test_untrusted_peer_cannot_spoof_forwarded_for(monkeypatch) -> None:
    monkeypatch.setenv("CORTEX_TRUST_PROXY_HEADERS", "1")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.28.10.0/24")
    request = _request(forwarded_for="198.51.100.7", client_host="203.0.113.10")
    assert client_ip_rate_limit_key(request) == "203.0.113.10"


def test_authenticated_key_is_tenant_and_principal_aware() -> None:
    request = _request(forwarded_for="198.51.100.7")
    request.state.rate_limit_principal = {
        "org_id": "org-a",
        "user_id": "user-42",
    }
    assert authenticated_rate_limit_key(request) == "org:org-a:principal:user-42"


def test_authenticated_key_verifies_token_before_dependency_resolution() -> None:
    token = create_access_token({"sub": "user-7", "org_id": "org-b"})
    request = _request(authorization=f"Bearer {token}")
    assert authenticated_rate_limit_key(request) == "org:org-b:principal:user-7"


def test_api_key_is_hashed_for_principal_bucket() -> None:
    request = _request(api_key="cortex-secret-service-key")
    key = authenticated_rate_limit_key(request)
    assert key.startswith("api-key:")
    assert "cortex-secret-service-key" not in key
