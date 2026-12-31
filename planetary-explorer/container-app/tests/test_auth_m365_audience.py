"""Tests for the M365_APP_CLIENT_ID audience extension in auth_middleware.

The M365 declarative agent uses a separate Entra app registration. We
need to accept tokens whose ``aud`` matches that registration's client
id (or ``api://<client-id>``), but only when the env var is set —
otherwise prod gets a silently widened audience list.
"""

from __future__ import annotations

import importlib
import os

import pytest


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    # Strip any leaked test state
    monkeypatch.delenv("M365_APP_CLIENT_ID", raising=False)
    # Give CLIENT_ID / FABRIC_API_CLIENT_ID real-looking values so tests
    # exercise the normal (non-degenerate) path by default. Tests that
    # specifically care about the empty-env-var case set these to ""
    # explicitly and assert the degenerate entries are filtered out.
    monkeypatch.setenv("AZURE_AD_TENANT_ID", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    monkeypatch.setenv("AZURE_AD_CLIENT_ID", "99999999-8888-7777-6666-555555555555")
    monkeypatch.setenv("FABRIC_CLIENT_ID", "44444444-3333-2222-1111-000000000000")
    # The middleware reads env at import time, so each test re-imports.
    yield


def _reload_middleware():
    import auth_middleware

    return importlib.reload(auth_middleware)


def test_m365_audience_absent_by_default():
    mod = _reload_middleware()
    # Sanity: original audiences still there
    assert mod.CLIENT_ID in mod.VALID_AUDIENCES
    # No m365-app entries should leak in
    assert not any(a.startswith("00000000-m365") for a in mod.VALID_AUDIENCES)


def test_m365_audience_added_when_env_set(monkeypatch):
    monkeypatch.setenv("M365_APP_CLIENT_ID", "11111111-2222-3333-4444-555555555555")
    mod = _reload_middleware()
    assert "11111111-2222-3333-4444-555555555555" in mod.VALID_AUDIENCES
    assert "api://11111111-2222-3333-4444-555555555555" in mod.VALID_AUDIENCES


def test_original_audiences_preserved_when_m365_set(monkeypatch):
    monkeypatch.setenv("M365_APP_CLIENT_ID", "11111111-2222-3333-4444-555555555555")
    mod = _reload_middleware()
    # The five non-m365 base audiences are still present
    assert mod.CLIENT_ID in mod.VALID_AUDIENCES
    assert f"api://{mod.CLIENT_ID}" in mod.VALID_AUDIENCES
    assert mod.FABRIC_API_CLIENT_ID in mod.VALID_AUDIENCES
    assert mod.GRAPH_APP_ID in mod.VALID_AUDIENCES


def test_empty_client_ids_never_produce_degenerate_audiences(monkeypatch):
    """Regression test for the audience-bypass fix: an unset
    AZURE_AD_CLIENT_ID / FABRIC_CLIENT_ID must never result in "" or the
    bare "api://" scheme prefix being added to VALID_AUDIENCES, since
    either would let a token with that literal (degenerate) `aud` claim
    pass audience validation even though it was never issued for this
    application."""
    monkeypatch.setenv("AZURE_AD_CLIENT_ID", "")
    monkeypatch.setenv("FABRIC_CLIENT_ID", "")
    mod = _reload_middleware()
    assert "" not in mod.VALID_AUDIENCES
    assert "api://" not in mod.VALID_AUDIENCES
    assert mod.GRAPH_APP_ID in mod.VALID_AUDIENCES


def test_empty_m365_client_id_not_added(monkeypatch):
    monkeypatch.setenv("M365_APP_CLIENT_ID", "")
    mod = _reload_middleware()
    assert "" not in mod.VALID_AUDIENCES
    assert "api://" not in mod.VALID_AUDIENCES
