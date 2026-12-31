"""Regression tests for the EasyAuth-header deny-by-default gate and the
CORS wildcard+credentials fail-safe added in the backend auth hardening
fix.

Unlike an earlier version of this file, these tests exercise the REAL
request path through ``fastapi.testclient.TestClient`` against the real
``fastapi_app.app`` (which has ``EntraAuthMiddleware`` and
``CORSMiddleware`` actually registered), rather than calling isolated
helper functions directly or re-implementing the gating logic inline.
A test that only calls ``hmac.compare_digest`` or recomputes the CORS
boolean in Python proves nothing about whether the real middleware
stack behaves correctly -- it can keep passing even if the gate itself
is deleted. These tests hit ``/api/models`` (a protected, header-only
GET route) over real HTTP so a regression in the actual ``dispatch()``
body or the actual ``CORSMiddleware`` configuration will fail them.
"""

from __future__ import annotations

import base64
import importlib
import json
import os
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setenv("AZURE_AD_TENANT_ID", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    monkeypatch.setenv("AZURE_AD_CLIENT_ID", "99999999-8888-7777-6666-555555555555")
    monkeypatch.delenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", raising=False)
    monkeypatch.delenv("EASYAUTH_PROXY_SHARED_SECRET", raising=False)
    monkeypatch.delenv("DISABLE_AUTH", raising=False)
    monkeypatch.delenv("RESILIENCE_DEV_BYPASS_AUTH", raising=False)
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    yield


def _encode_principal(claims: dict) -> str:
    payload = {"claims": [{"typ": k, "val": v} for k, v in claims.items()]}
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def _client() -> TestClient:
    """Build a TestClient against the real app, forcing a fresh
    middleware stack so env vars patched by the calling test actually
    take effect (see test_query_endpoint_headers.py for why this reset
    is required -- Starlette caches `app.middleware_stack` for the
    process lifetime after the first dispatch).

    `middleware_stack` must be reset to None BEFORE calling
    `add_middleware()`, not after -- Starlette's `add_middleware()`
    raises `RuntimeError("Cannot add middleware after an application
    has started")` if it sees a already-built (non-None) stack, which
    it will be after any earlier test in this process has dispatched a
    request.
    """
    import auth_middleware
    import fastapi_app

    importlib.reload(auth_middleware)
    fastapi_app.EntraAuthMiddleware = auth_middleware.EntraAuthMiddleware
    fastapi_app.app.router.on_startup.clear()
    fastapi_app.app.router.on_shutdown.clear()
    fastapi_app.app.middleware_stack = None
    fastapi_app.app.user_middleware = [
        m for m in fastapi_app.app.user_middleware if m.cls is not auth_middleware.EntraAuthMiddleware
    ]
    fastapi_app.app.add_middleware(auth_middleware.EntraAuthMiddleware)
    return TestClient(fastapi_app.app, raise_server_exceptions=False)


def _get_models(client: TestClient, headers: dict):
    with patch("model_discovery.get_cached_arm_credential", return_value=None), patch(
        "model_discovery.get_models", new=AsyncMock(return_value=[])
    ):
        return client.get("/api/models", headers=headers)


# ---------------------------------------------------------------------------
# Deny-by-default gating -- real request/response round trip
# ---------------------------------------------------------------------------
def test_forged_header_rejected_when_opt_in_not_set():
    client = _client()
    header = _encode_principal(
        {
            "tid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            "oid": "attacker-controlled-oid",
            "sub": "attacker",
        }
    )
    resp = _get_models(client, {"X-MS-CLIENT-PRINCIPAL": header})
    assert resp.status_code == 401


def test_forged_header_rejected_with_wrong_secret(monkeypatch):
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.setenv("EASYAUTH_PROXY_SHARED_SECRET", "correct-secret")
    client = _client()
    header = _encode_principal({"tid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "sub": "attacker"})
    resp = _get_models(
        client, {"X-MS-CLIENT-PRINCIPAL": header, "X-EasyAuth-Proxy-Secret": "wrong-secret"}
    )
    assert resp.status_code == 401


def test_header_accepted_only_with_correct_secret_and_matching_tenant(monkeypatch):
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.setenv("EASYAUTH_PROXY_SHARED_SECRET", "correct-secret")
    client = _client()
    header = _encode_principal(
        {"tid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "oid": "real-user-oid", "sub": "real-user"}
    )
    resp = _get_models(
        client, {"X-MS-CLIENT-PRINCIPAL": header, "X-EasyAuth-Proxy-Secret": "correct-secret"}
    )
    assert resp.status_code == 200


def test_half_configured_opt_in_stays_safe(monkeypatch):
    # Flag on, secret left unset -> must behave exactly as if the opt-in
    # were never set (401 for a forged header, not silently accepted).
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.delenv("EASYAUTH_PROXY_SHARED_SECRET", raising=False)
    client = _client()
    header = _encode_principal({"tid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "sub": "attacker"})
    resp = _get_models(client, {"X-MS-CLIENT-PRINCIPAL": header})
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Tenant-claim enforcement -- real request/response round trip
# ---------------------------------------------------------------------------
def test_missing_tid_claim_rejected(monkeypatch):
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.setenv("EASYAUTH_PROXY_SHARED_SECRET", "correct-secret")
    client = _client()
    header = _encode_principal({"sub": "attacker-no-tid"})
    resp = _get_models(
        client, {"X-MS-CLIENT-PRINCIPAL": header, "X-EasyAuth-Proxy-Secret": "correct-secret"}
    )
    assert resp.status_code == 401


def test_mismatched_tid_claim_rejected(monkeypatch):
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.setenv("EASYAUTH_PROXY_SHARED_SECRET", "correct-secret")
    client = _client()
    header = _encode_principal({"tid": "foreign-tenant-id", "sub": "attacker"})
    resp = _get_models(
        client, {"X-MS-CLIENT-PRINCIPAL": header, "X-EasyAuth-Proxy-Secret": "correct-secret"}
    )
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Non-ASCII shared-secret header -- must not 500, and a correctly-paired
# non-ASCII secret must be accepted. HTTP header field values are Latin-1
# per RFC 7230 (and that's what ASGI/Starlette decode request headers
# as), so the secret comparison must treat the configured env-var secret
# the same way -- encoding it as UTF-8 instead would make a legitimate
# non-ASCII secret configured by an operator never match what arrives
# over the wire.
#
# The header value below is passed as raw UTF-8 *bytes*, not a Python
# str -- httpx/TestClient's header encoding otherwise ASCII-encodes a
# plain str header value (raising/mangling on non-ASCII input), which
# would never actually reach auth_middleware.py's comparison logic.
# Passing bytes bypasses that and reproduces what a real HTTP client
# puts on the wire: the exact UTF-8-encoded bytes, which Starlette then
# decodes as Latin-1 into a str on the server side -- the scenario the
# fix in auth_middleware.py targets.
# ---------------------------------------------------------------------------
def test_non_ascii_secret_mismatch_returns_401_not_500(monkeypatch):
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.setenv("EASYAUTH_PROXY_SHARED_SECRET", "correct-secret")
    client = _client()
    header = _encode_principal({"tid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "sub": "attacker"})
    resp = _get_models(
        client,
        {
            "X-MS-CLIENT-PRINCIPAL": header,
            "X-EasyAuth-Proxy-Secret": "sécret-€-wrong".encode("utf-8"),
        },
    )
    assert resp.status_code == 401


def test_non_ascii_secret_match_accepted(monkeypatch):
    monkeypatch.setenv("TRUST_EASYAUTH_PRINCIPAL_HEADER", "true")
    monkeypatch.setenv("EASYAUTH_PROXY_SHARED_SECRET", "sécret-€")
    client = _client()
    header = _encode_principal(
        {"tid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "oid": "real-user-oid", "sub": "real-user"}
    )
    resp = _get_models(
        client,
        {
            "X-MS-CLIENT-PRINCIPAL": header,
            "X-EasyAuth-Proxy-Secret": "sécret-€".encode("utf-8"),
        },
    )
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# CORS allow_credentials fail-safe -- inspect the real CORSMiddleware
# response headers instead of recomputing the boolean in the test.
# ---------------------------------------------------------------------------
def _cors_preflight(client: TestClient, origin: str):
    return client.options(
        "/api/models",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
        },
    )


@pytest.mark.parametrize(
    "cors_origins_env,request_origin",
    [
        ("*", "https://evil.example.com"),
        ("https://ui.example.com,*", "https://evil.example.com"),
    ],
)
def test_wildcard_cors_never_allows_credentials(monkeypatch, cors_origins_env, request_origin):
    monkeypatch.setenv("CORS_ORIGINS", cors_origins_env)
    import fastapi_app

    importlib.reload(fastapi_app)
    client = TestClient(fastapi_app.app, raise_server_exceptions=False)
    resp = _cors_preflight(client, request_origin)
    assert resp.headers.get("access-control-allow-credentials") != "true"


def test_explicit_origin_allows_credentials(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://ui.example.com")
    import fastapi_app

    importlib.reload(fastapi_app)
    client = TestClient(fastapi_app.app, raise_server_exceptions=False)
    resp = _cors_preflight(client, "https://ui.example.com")
    assert resp.headers.get("access-control-allow-credentials") == "true"
