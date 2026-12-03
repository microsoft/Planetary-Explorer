"""Unit tests for model_discovery -- ARM-based Azure OpenAI deployment
discovery with a static fallback, backing the /api/models endpoint.

Uses unittest.mock (standard library) for the credential/httpx doubles
so these tests have no new runtime dependencies and can run in a
sandbox with no outbound network access.
"""

from __future__ import annotations

import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

from model_discovery import (
    discover_models_via_arm,
    get_models,
    static_fallback_models,
)


def _run(coro):
    """Run a coroutine to completion without depending on the
    pytest-asyncio plugin (not a listed project dependency) -- every
    test in this file is synchronous from pytest's point of view and
    simply drives its own event loop via asyncio.run().
    """
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# static_fallback_models
# ---------------------------------------------------------------------------


def test_static_fallback_uses_env_vars(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    models = static_fallback_models()
    assert models == [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
        {"id": "gpt-4o-mini", "modelName": "gpt-4o-mini", "isAvailable": True, "isDefault": False},
    ]


def test_static_fallback_omits_duplicate_fast_deployment(monkeypatch):
    # If AZURE_OPENAI_FAST_DEPLOYMENT happens to equal the primary
    # deployment, don't list the same id twice.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-5")
    models = static_fallback_models()
    assert len(models) == 1
    assert models[0]["id"] == "gpt-5"
    assert models[0]["isDefault"] is True


def test_static_fallback_defaults_when_env_vars_unset(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT_NAME", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_FAST_DEPLOYMENT", raising=False)
    models = static_fallback_models()
    assert models[0]["id"] == "gpt-5"
    assert models[1]["id"] == "gpt-4o-mini"


# ---------------------------------------------------------------------------
# discover_models_via_arm -- missing config / no credential short-circuits
# ---------------------------------------------------------------------------


def test_discover_returns_none_without_credential():
    assert _run(discover_models_via_arm(None)) is None


def test_discover_returns_none_when_env_vars_missing(monkeypatch):
    monkeypatch.delenv("AZURE_SUBSCRIPTION_ID", raising=False)
    monkeypatch.delenv("AZURE_RESOURCE_GROUP", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_ACCOUNT_NAME", raising=False)
    credential = MagicMock()
    assert _run(discover_models_via_arm(credential)) is None
    credential.get_token.assert_not_called()


def test_discover_returns_none_on_token_failure(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    credential = MagicMock()
    credential.get_token.side_effect = RuntimeError("no token")
    assert _run(discover_models_via_arm(credential)) is None


# ---------------------------------------------------------------------------
# discover_models_via_arm -- ARM response parsing
# ---------------------------------------------------------------------------


def _make_token():
    token = MagicMock()
    token.token = "fake-token"
    return token


def _arm_response(deployments):
    return {"value": deployments}


def test_discover_parses_deployments_and_marks_default(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "analyst")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    payload = _arm_response(
        [
            {
                "name": "analyst",
                "properties": {"model": {"name": "gpt-5.1"}, "provisioningState": "Succeeded"},
            },
            {
                "name": "fast",
                "properties": {"model": {"name": "gpt-4o-mini"}, "provisioningState": "Succeeded"},
            },
        ]
    )

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = payload

    mock_client = AsyncMock()
    mock_client.get.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result == [
        {"id": "analyst", "modelName": "gpt-5.1", "isAvailable": True, "isDefault": True},
        {"id": "fast", "modelName": "gpt-4o-mini", "isAvailable": True, "isDefault": False},
    ]


def test_discover_marks_provisioning_deployment_unavailable(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "analyst")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    payload = _arm_response(
        [
            {
                "name": "analyst",
                "properties": {"model": {"name": "gpt-5.1"}, "provisioningState": "Creating"},
            },
        ]
    )

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = payload

    mock_client = AsyncMock()
    mock_client.get.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result == [
        {"id": "analyst", "modelName": "gpt-5.1", "isAvailable": False, "isDefault": True},
    ]


def test_discover_reassigns_default_when_configured_name_is_stale(monkeypatch):
    # AZURE_OPENAI_DEPLOYMENT_NAME points at a name that no longer
    # exists among the live deployments (e.g. renamed) -- the first
    # *available* entry should become the default rather than leaving
    # every entry isDefault=False.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "stale-name")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    payload = _arm_response(
        [
            {
                "name": "provisioning-one",
                "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Creating"},
            },
            {
                "name": "available-one",
                "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"},
            },
        ]
    )

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = payload

    mock_client = AsyncMock()
    mock_client.get.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    by_id = {m["id"]: m for m in result}
    assert by_id["provisioning-one"]["isDefault"] is False
    assert by_id["available-one"]["isDefault"] is True


def test_discover_returns_empty_list_for_zero_deployments(monkeypatch):
    # An empty live result is meaningfully different from "couldn't
    # check" -- it must come back as [], not None, so get_models()
    # doesn't silently substitute the static fallback for it.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = _arm_response([])

    mock_client = AsyncMock()
    mock_client.get.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result == []


def test_discover_returns_none_on_http_error(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    mock_client = AsyncMock()
    mock_client.get.side_effect = RuntimeError("connection refused")
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result is None


def test_discover_returns_none_on_non_dict_response(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    mock_response = MagicMock()
    mock_response.raise_for_status.return_value = None
    mock_response.json.return_value = ["not", "a", "dict"]

    mock_client = AsyncMock()
    mock_client.get.return_value = mock_response
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result is None


# ---------------------------------------------------------------------------
# get_models -- the single entry point; never raises, ARM-first with
# static fallback.
# ---------------------------------------------------------------------------


def test_get_models_uses_arm_result_when_available(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    live = [{"id": "analyst", "modelName": "gpt-5.1", "isAvailable": True, "isDefault": True}]
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(return_value=live)):
        result = _run(get_models(credential=MagicMock()))
    assert result == live


def test_get_models_falls_back_to_static_when_arm_returns_none(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(return_value=None)):
        result = _run(get_models(credential=None))
    assert result == static_fallback_models()


def test_get_models_preserves_empty_arm_result_without_falling_back(monkeypatch):
    # An empty-but-real ARM result must NOT be replaced by the static
    # fallback -- see test_discover_returns_empty_list_for_zero_deployments.
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(return_value=[])):
        result = _run(get_models(credential=MagicMock()))
    assert result == []


def test_get_models_falls_back_when_discovery_raises_unexpectedly(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(side_effect=RuntimeError("boom"))):
        result = _run(get_models(credential=MagicMock()))
    assert result == static_fallback_models()


def test_get_models_with_no_credential_goes_straight_to_static(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    result = _run(get_models(credential=None))
    assert result == static_fallback_models()
