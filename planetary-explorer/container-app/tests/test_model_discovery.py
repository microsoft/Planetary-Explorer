"""Unit tests for model_discovery -- ARM-based Azure OpenAI deployment
discovery with a static fallback, backing the /api/models endpoint.

Uses unittest.mock (standard library) for credential doubles, and
httpx.MockTransport (part of the already-pinned httpx dependency, not a
new one) for the test that pins the exact outbound HTTP request shape
-- method, URL, query params, and headers -- rather than only asserting
on a mocked client's call args, which can't catch a bug in how httpx
itself would serialize the request.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

import model_discovery
from model_discovery import (
    discover_models_via_arm,
    get_cached_arm_credential,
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


def setup_function(_):
    # get_models() and get_cached_arm_credential() both cache
    # process-wide by design (see module docstring) -- each test needs a
    # clean slate regardless of test order.
    model_discovery._reset_cache_for_testing()
    model_discovery._reset_credential_cache_for_testing()


# ---------------------------------------------------------------------------
# static_fallback_models
# ---------------------------------------------------------------------------


def test_static_fallback_uses_env_vars_when_available_models_unset(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
    models = static_fallback_models()
    assert models == [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True, "source": "static"},
        {"id": "gpt-4o-mini", "modelName": "gpt-4o-mini", "isAvailable": True, "isDefault": False, "source": "static"},
    ]


def test_static_fallback_omits_duplicate_fast_deployment(monkeypatch):
    # If AZURE_OPENAI_FAST_DEPLOYMENT happens to equal the primary
    # deployment, don't list the same id twice.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-5")
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
    models = static_fallback_models()
    assert len(models) == 1
    assert models[0]["id"] == "gpt-5"
    assert models[0]["isDefault"] is True


def test_static_fallback_defaults_when_env_vars_unset(monkeypatch):
    monkeypatch.delenv("AZURE_OPENAI_DEPLOYMENT_NAME", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_FAST_DEPLOYMENT", raising=False)
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
    models = static_fallback_models()
    assert models[0]["id"] == "gpt-5"
    assert models[1]["id"] == "gpt-4o-mini"


def test_static_fallback_uses_available_models_env_var_when_set(monkeypatch):
    # deploy-backend.sh already sets this today (comma-separated live
    # deployment names from `az cognitiveservices account deployment
    # list`) -- the static fallback must reflect it, including names
    # (e.g. gpt-4o) this module's own hardcoded defaults don't know
    # about.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_AVAILABLE_MODELS", "gpt-5,gpt-4o,gpt-4o-mini")
    models = static_fallback_models()
    assert [m["id"] for m in models] == ["gpt-5", "gpt-4o", "gpt-4o-mini"]
    assert all(m["source"] == "static" and m["isAvailable"] is True for m in models)
    assert [m["isDefault"] for m in models] == [True, False, False]


def test_static_fallback_reassigns_default_when_available_models_stale(monkeypatch):
    # Configured default isn't in AZURE_OPENAI_AVAILABLE_MODELS (e.g. the
    # deployment was renamed/removed since the var was last set) -- the
    # first listed entry becomes the default instead of leaving every
    # entry isDefault=False.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "stale-name")
    monkeypatch.setenv("AZURE_OPENAI_AVAILABLE_MODELS", "gpt-4o,gpt-4o-mini")
    models = static_fallback_models()
    assert models[0]["id"] == "gpt-4o"
    assert models[0]["isDefault"] is True
    assert models[1]["isDefault"] is False


def test_static_fallback_filters_non_chat_models_from_available_models(monkeypatch):
    # az cognitiveservices account deployment list has no model-type
    # filter -- an embeddings deployment (ai-foundry.bicep also deploys
    # text-embedding-3-small) must never be offered as a selectable chat
    # model via this path either, same rationale as the ARM path.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_AVAILABLE_MODELS", "gpt-5,text-embedding-3-small,gpt-4o-mini")
    models = static_fallback_models()
    ids = [m["id"] for m in models]
    assert "text-embedding-3-small" not in ids
    assert ids == ["gpt-5", "gpt-4o-mini"]


def test_static_fallback_marks_default_when_present_but_not_first(monkeypatch):
    # The configured default DOES exist in AZURE_OPENAI_AVAILABLE_MODELS
    # but isn't the first entry -- must mark that entry (not entry[0])
    # as isDefault, and leave the others False. Distinct from the
    # "stale" reassignment test above, which covers the case where the
    # default ISN'T present at all.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-4o-mini")
    monkeypatch.setenv("AZURE_OPENAI_AVAILABLE_MODELS", "gpt-5,gpt-4o,gpt-4o-mini")
    models = static_fallback_models()
    assert [m["isDefault"] for m in models] == [False, False, True]


def test_static_fallback_default_match_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "GPT-4O-MINI")
    monkeypatch.setenv("AZURE_OPENAI_AVAILABLE_MODELS", "gpt-5,gpt-4o-mini")
    models = static_fallback_models()
    by_id = {m["id"]: m for m in models}
    assert by_id["gpt-4o-mini"]["isDefault"] is True
    assert by_id["gpt-5"]["isDefault"] is False


# ---------------------------------------------------------------------------
# _is_chat_capable_model_name -- the deny-list filter shared by both
# discover_models_via_arm and static_fallback_models.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model_name",
    [
        "text-embedding-3-small",
        "text-embedding-ada-002",
        "whisper",
        "tts-hd",
        "dall-e-3",
        "gpt-image-1",
        # Previously missed by a "gpt-"-prefixed deny-list entry (fixed):
        # these don't have "gpt-" immediately before the capability word.
        "gpt-4o-realtime-preview",
        "gpt-4o-mini-realtime-preview",
        "gpt-4o-transcribe",
        "gpt-4o-mini-transcribe",
        "gpt-realtime-mini",
        "gpt-realtime-whisper",
        "gpt-live-transcribe",
        "gpt-audio-mini",
        "gpt-4o-audio-preview",
        "sora-2",
        "computer-use-preview",
        "text-moderation-latest",
        # Case-insensitivity.
        "TEXT-EMBEDDING-3-SMALL",
        "Gpt-4o-Realtime-Preview",
    ],
)
def test_is_chat_capable_model_name_false_for_non_chat_models(model_name):
    assert model_discovery._is_chat_capable_model_name(model_name) is False


@pytest.mark.parametrize(
    "model_name",
    [
        "gpt-5",
        "gpt-5-mini",
        "gpt-5-pro",
        "gpt-5.1",
        "gpt-5-codex",
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "o1",
        "o3-mini",
        "analyst",  # an arbitrary deployment name, not a real model name
        "",
        None,
    ],
)
def test_is_chat_capable_model_name_true_for_chat_models(model_name):
    assert model_discovery._is_chat_capable_model_name(model_name) is True


# ---------------------------------------------------------------------------
# Constants -- pinned against hardcoded literals, NOT against
# themselves. A test that compares e.g. `_ARM_DEPLOYMENTS_API_VERSION`
# to itself (as a prior version of
# test_discover_sends_expected_arm_request_shape did) is a tautology
# that can never fail, regardless of what the constant's value is --
# these assertions exist specifically to catch an accidental/
# unintentional change to a value with real external meaning (the ARM
# API version, the pagination safety cap, the cache TTL).
# ---------------------------------------------------------------------------


def test_arm_api_version_is_pinned_to_a_real_literal():
    assert model_discovery._ARM_DEPLOYMENTS_API_VERSION == "2023-05-01"


def test_max_arm_pages_is_pinned_to_a_real_literal():
    assert model_discovery._MAX_ARM_PAGES == 20


def test_result_cache_ttl_is_pinned_to_a_real_literal():
    assert model_discovery._RESULT_CACHE_TTL_SECONDS == 45.0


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


def _arm_response(deployments, next_link=None):
    body = {"value": deployments}
    if next_link:
        body["nextLink"] = next_link
    return body


def _mock_client_returning(*payloads):
    """Build a mock httpx.AsyncClient whose .get() returns successive
    mock responses for each payload in ``payloads``, in order -- used to
    simulate ARM pagination across multiple .get() calls.
    """
    responses = []
    for payload in payloads:
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        resp.json.return_value = payload
        responses.append(resp)

    mock_client = AsyncMock()
    mock_client.get.side_effect = responses
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = None
    return mock_client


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

    mock_client = _mock_client_returning(payload)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result == [
        {"id": "analyst", "modelName": "gpt-5.1", "isAvailable": True, "isDefault": True, "source": "arm"},
        {"id": "fast", "modelName": "gpt-4o-mini", "isAvailable": True, "isDefault": False, "source": "arm"},
    ]


def test_discover_filters_out_non_chat_models(monkeypatch):
    # ai-foundry.bicep also deploys text-embedding-3-small alongside the
    # chat deployments -- it must never appear in the returned list, and
    # must never be eligible to become "the default" via the stale-
    # default-name reassignment.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "stale-name")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    payload = _arm_response(
        [
            {
                "name": "embeddings",
                "properties": {"model": {"name": "text-embedding-3-small"}, "provisioningState": "Succeeded"},
            },
            {
                "name": "analyst",
                "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"},
            },
        ]
    )

    mock_client = _mock_client_returning(payload)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    ids = [m["id"] for m in result]
    assert "embeddings" not in ids
    assert ids == ["analyst"]
    # The embeddings deployment must never become the default even
    # though the configured default name ("stale-name") matches nothing.
    assert result[0]["isDefault"] is True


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

    mock_client = _mock_client_returning(payload)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result == [
        {"id": "analyst", "modelName": "gpt-5.1", "isAvailable": False, "isDefault": True, "source": "arm"},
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

    mock_client = _mock_client_returning(payload)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    by_id = {m["id"]: m for m in result}
    assert by_id["provisioning-one"]["isDefault"] is False
    assert by_id["available-one"]["isDefault"] is True


def test_discover_default_match_is_case_insensitive(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    # Configured default is uppercase; the live deployment name is
    # lowercase (or vice versa in practice) -- must still match.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "GPT-5")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    payload = _arm_response(
        [{"name": "gpt-5", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"}}]
    )

    mock_client = _mock_client_returning(payload)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result[0]["isDefault"] is True


def test_discover_follows_next_link_pagination(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "page-two-deployment")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    page_one = _arm_response(
        [{"name": "page-one-deployment", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"}}],
        next_link="https://management.azure.com/fake-next-link?api-version=2023-05-01&%24skiptoken=abc",
    )
    page_two = _arm_response(
        [{"name": "page-two-deployment", "properties": {"model": {"name": "gpt-5.1"}, "provisioningState": "Succeeded"}}]
    )

    mock_client = _mock_client_returning(page_one, page_two)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert [m["id"] for m in result] == ["page-one-deployment", "page-two-deployment"]
    assert result[1]["isDefault"] is True
    # Exactly 2 .get() calls -- one per page -- and the second call must
    # use the nextLink verbatim without re-appending api-version (ARM's
    # nextLink is already fully parameterized).
    assert mock_client.get.call_count == 2
    second_call_args, second_call_kwargs = mock_client.get.call_args_list[1]
    assert second_call_args[0] == page_one["nextLink"]
    assert second_call_kwargs.get("params") is None


def test_discover_rejects_nextlink_pointing_at_a_different_host(monkeypatch):
    # ARM's own response controls nextLink -- blindly following it with
    # the bearer token attached would exfiltrate it to whatever host the
    # response named, if that host were ever anything other than ARM
    # itself (compromised/misbehaving proxy, cache poisoning, a future
    # ARM bug). Must abort discovery (None) rather than follow it.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    page_one = _arm_response(
        [{"name": "page-one-deployment", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"}}],
        next_link="https://evil.example.com/fake-next-link?api-version=2023-05-01",
    )

    mock_client = _mock_client_returning(page_one)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result is None
    # The malicious nextLink must never actually be requested -- only
    # the first (legitimate) page's .get() call happens.
    assert mock_client.get.call_count == 1


def test_discover_rejects_nextlink_with_non_https_scheme(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    page_one = _arm_response(
        [{"name": "page-one-deployment", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"}}],
        next_link="http://management.azure.com/fake-next-link?api-version=2023-05-01",
    )

    mock_client = _mock_client_returning(page_one)
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result is None
    assert mock_client.get.call_count == 1


def test_discover_returns_none_when_page_cap_exceeded(monkeypatch):
    # If the (capped) pagination loop never sees a null nextLink, the
    # accumulated partial list must NOT be returned as-is -- that would
    # be indistinguishable from an account that genuinely has exactly
    # that many deployments, silently omitting the rest.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")
    monkeypatch.setattr(model_discovery, "_MAX_ARM_PAGES", 2)

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    def _page(n):
        return _arm_response(
            [{"name": f"deployment-{n}", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"}}],
            next_link=f"https://management.azure.com/page-{n + 1}?api-version=2023-05-01",
        )

    # 3 pages offered, every one (including the last) still carries a
    # nextLink -- simulates an account/response that never terminates
    # pagination within the (monkeypatched) 2-page cap.
    mock_client = _mock_client_returning(_page(1), _page(2), _page(3))
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result is None
    # Exactly 2 pages fetched (the cap) before aborting -- not a 3rd.
    assert mock_client.get.call_count == 2


def test_discover_returns_empty_list_for_zero_deployments(monkeypatch):
    # An empty live result is meaningfully different from "couldn't
    # check" -- it must come back as [], not None, so get_models()
    # doesn't silently substitute the static fallback for it.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    mock_client = _mock_client_returning(_arm_response([]))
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

    mock_client = _mock_client_returning(["not", "a", "dict"])
    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
        result = _run(discover_models_via_arm(credential))

    assert result is None


def test_discover_returns_none_when_value_key_missing(monkeypatch):
    # {"error": "..."} or {} -- a 200 that isn't shaped like a
    # Deployments_List response must be treated the same as "couldn't
    # check", not silently read as "zero deployments".
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    for bad_payload in ({}, {"error": {"code": "Forbidden"}}, {"value": {}}, {"value": "not-a-list"}):
        mock_client = _mock_client_returning(bad_payload)
        with patch("model_discovery.httpx.AsyncClient", return_value=mock_client):
            result = _run(discover_models_via_arm(credential))
        assert result is None, f"expected None for payload {bad_payload!r}"


# ---------------------------------------------------------------------------
# discover_models_via_arm -- exact outbound request shape, via
# httpx.MockTransport (real httpx request construction + routing, not
# just assertions on a mocked client's call args).
# ---------------------------------------------------------------------------


def test_discover_sends_expected_arm_request_shape(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub-123")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg-456")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct-789")
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "analyst")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    captured_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        return httpx.Response(
            200,
            json=_arm_response(
                [{"name": "analyst", "properties": {"model": {"name": "gpt-5"}, "provisioningState": "Succeeded"}}]
            ),
        )

    real_async_client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), timeout=model_discovery._ARM_REQUEST_TIMEOUT_SECONDS
    )

    with patch("model_discovery.httpx.AsyncClient", return_value=real_async_client):
        result = _run(discover_models_via_arm(credential))

    assert result == [
        {"id": "analyst", "modelName": "gpt-5", "isAvailable": True, "isDefault": True, "source": "arm"},
    ]

    assert len(captured_requests) == 1
    req = captured_requests[0]
    assert req.method == "GET"
    assert req.url.scheme == "https"
    assert req.url.host == "management.azure.com"
    assert req.url.path == (
        "/subscriptions/sub-123/resourceGroups/rg-456/providers/"
        "Microsoft.CognitiveServices/accounts/acct-789/deployments"
    )
    assert dict(req.url.params) == {"api-version": model_discovery._ARM_DEPLOYMENTS_API_VERSION}
    assert req.headers["authorization"] == "Bearer fake-token"

    # Token scope -- must be the ARM default scope, not e.g. the
    # Cognitive Services scope used elsewhere in this app for the data
    # plane.
    credential.get_token.assert_called_once_with(f"{model_discovery.cloud_cfg.arm_endpoint}/.default")


def test_discover_offloads_token_acquisition_to_a_thread(monkeypatch):
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "sub")
    monkeypatch.setenv("AZURE_RESOURCE_GROUP", "rg")
    monkeypatch.setenv("AZURE_OPENAI_ACCOUNT_NAME", "acct")

    credential = MagicMock()
    credential.get_token.return_value = _make_token()

    mock_client = _mock_client_returning(_arm_response([]))

    with patch("model_discovery.httpx.AsyncClient", return_value=mock_client), patch(
        "model_discovery.asyncio.to_thread", new=AsyncMock(wraps=lambda fn, *a: fn(*a))
    ) as mock_to_thread:
        _run(discover_models_via_arm(credential))

    mock_to_thread.assert_called_once()
    args, _ = mock_to_thread.call_args
    assert args[0] == credential.get_token


def test_discover_uses_configured_timeout_and_calls_raise_for_status(monkeypatch):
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
    mock_client_cls = MagicMock(return_value=mock_client)

    with patch("model_discovery.httpx.AsyncClient", mock_client_cls):
        _run(discover_models_via_arm(credential))

    mock_client_cls.assert_called_once_with(timeout=model_discovery._ARM_REQUEST_TIMEOUT_SECONDS)
    mock_response.raise_for_status.assert_called_once()


# ---------------------------------------------------------------------------
# get_models -- the single entry point; never raises, ARM-first with
# static fallback, cached.
# ---------------------------------------------------------------------------


def test_get_models_uses_arm_result_when_available(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    live = [{"id": "analyst", "modelName": "gpt-5.1", "isAvailable": True, "isDefault": True, "source": "arm"}]
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(return_value=live)):
        result = _run(get_models(credential=MagicMock()))
    assert result == live


def test_get_models_falls_back_to_static_when_arm_returns_none(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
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
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(side_effect=RuntimeError("boom"))):
        result = _run(get_models(credential=MagicMock()))
    assert result == static_fallback_models()


def test_get_models_with_no_credential_goes_straight_to_static(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
    result = _run(get_models(credential=None))
    assert result == static_fallback_models()


def test_get_models_caches_result_without_recalling_discovery(monkeypatch):
    mock_discover = AsyncMock(
        return_value=[{"id": "a", "modelName": "a", "isAvailable": True, "isDefault": True, "source": "arm"}]
    )
    with patch("model_discovery.discover_models_via_arm", new=mock_discover):
        first = _run(get_models(credential=MagicMock()))
        second = _run(get_models(credential=MagicMock()))
    assert first == second
    mock_discover.assert_called_once()


def test_get_models_recalls_discovery_after_cache_expires(monkeypatch):
    mock_discover = AsyncMock(
        return_value=[{"id": "a", "modelName": "a", "isAvailable": True, "isDefault": True, "source": "arm"}]
    )

    async def _scenario():
        with patch("model_discovery.discover_models_via_arm", new=mock_discover):
            first = await get_models(credential=MagicMock())
            # Simulate TTL expiry without sleeping in the test.
            model_discovery._cache_expires_at = 0.0
            # Stale-but-present: this call must return the stale value
            # immediately (not block on a fresh ARM round-trip) and
            # merely schedule a background refresh.
            second = await get_models(credential=MagicMock())
            assert second == first
            assert mock_discover.call_count == 1
            # Let the scheduled background refresh actually run and
            # complete, within this same event loop (asyncio.run() would
            # otherwise cancel it as a dangling task the instant the
            # coroutine passed to it returns).
            task = model_discovery._refresh_task
            assert task is not None
            await task

    _run(_scenario())
    assert mock_discover.call_count == 2


def test_get_models_keeps_last_good_list_when_background_refresh_fails():
    # A failed refresh of an already-cached value must NOT regress to
    # the static fallback -- it should keep serving the last known good
    # (ARM-sourced) list. Only a true cold start (no cached value at
    # all) falls back to static on failure.
    good_live_result = [{"id": "analyst", "modelName": "gpt-5.1", "isAvailable": True, "isDefault": True, "source": "arm"}]
    call_results = [good_live_result, None]  # first call succeeds, refresh then fails

    async def _discover(credential):
        return call_results.pop(0)

    async def _scenario():
        with patch("model_discovery.discover_models_via_arm", new=_discover):
            first = await get_models(credential=MagicMock())
            assert first == good_live_result

            model_discovery._cache_expires_at = 0.0
            second = await get_models(credential=MagicMock())
            # Stale value still served immediately.
            assert second == good_live_result

            task = model_discovery._refresh_task
            assert task is not None
            refreshed = await task
            # The failed refresh must NOT have replaced the cache with
            # static_fallback_models() -- it keeps the prior good list.
            assert refreshed == good_live_result
            assert model_discovery._cached_models == good_live_result

    _run(_scenario())


def test_get_models_logs_routine_unconfigured_refresh_at_debug_only(caplog):
    # With ARM discovery never configured (a normal, supported bring-
    # your-own-OpenAI deployment -- NOT a failure), every single TTL
    # refresh forever calls discover_models_via_arm, which returns None
    # by design. Keeping the last-good (here: the static) list on that
    # "failure" must not spam info/warning-level logs on every refresh
    # cycle in an otherwise perfectly healthy deployment.
    good_static_result = [{"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True, "source": "static"}]

    async def _scenario():
        with patch("model_discovery.discover_models_via_arm", new=AsyncMock(return_value=None)), patch(
            "model_discovery.static_fallback_models", return_value=good_static_result
        ):
            await get_models(credential=None)
            model_discovery._cache_expires_at = 0.0
            await get_models(credential=None)
            task = model_discovery._refresh_task
            assert task is not None
            await task

    with caplog.at_level("DEBUG", logger="model_discovery"):
        _run(_scenario())

    warning_and_above = [r for r in caplog.records if r.levelname in ("INFO", "WARNING", "ERROR", "CRITICAL")]
    assert not any("refresh failed" in r.message for r in warning_and_above)
    assert any(
        r.levelname == "DEBUG" and "refresh failed" in r.message for r in caplog.records
    )


def test_get_models_cold_start_still_uses_static_fallback_on_failure(monkeypatch):
    # Distinguishing case from the test above: with NO prior cached
    # value at all, a failed discovery must still degrade to the static
    # fallback -- there's no "last known good" list to keep.
    monkeypatch.setenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    monkeypatch.setenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    monkeypatch.delenv("AZURE_OPENAI_AVAILABLE_MODELS", raising=False)
    with patch("model_discovery.discover_models_via_arm", new=AsyncMock(return_value=None)):
        result = _run(get_models(credential=MagicMock()))
    assert result == static_fallback_models()


def test_get_models_cold_start_single_flights_concurrent_callers():
    # Reproduces the reviewer's repro: N concurrent callers arriving
    # before the first discovery completes must share its result --
    # discover_models_via_arm must be called exactly once, not once per
    # concurrent caller.
    call_count = 0

    async def _slow_discover(credential):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0)  # yield control so concurrent callers actually overlap
        return [{"id": "a", "modelName": "a", "isAvailable": True, "isDefault": True, "source": "arm"}]

    async def _scenario():
        with patch("model_discovery.discover_models_via_arm", new=_slow_discover):
            results = await asyncio.gather(*(get_models(credential=MagicMock()) for _ in range(25)))
        return results

    results = _run(_scenario())
    assert call_count == 1
    assert all(r == results[0] for r in results)


# ---------------------------------------------------------------------------
# get_cached_arm_credential -- lives in model_discovery.py (not
# fastapi_app.py) specifically so this logic is unit-testable without
# importing fastapi_app.py, which pulls in a large dependency graph this
# sandbox (and possibly CI) can't install.
# ---------------------------------------------------------------------------


def test_get_cached_arm_credential_returns_none_without_managed_identity(monkeypatch):
    monkeypatch.setenv("USE_MANAGED_IDENTITY", "false")
    assert get_cached_arm_credential() is None


def test_get_cached_arm_credential_constructs_and_caches_credential(monkeypatch):
    monkeypatch.setenv("USE_MANAGED_IDENTITY", "true")
    fake_credential = MagicMock()
    fake_credential_cls = MagicMock(return_value=fake_credential)

    with patch("azure.identity.DefaultAzureCredential", fake_credential_cls):
        first = get_cached_arm_credential()
        second = get_cached_arm_credential()

    assert first is fake_credential
    assert second is fake_credential
    # Only constructed once despite two calls -- DefaultAzureCredential()
    # probes several auth sources and isn't free to recreate per call.
    fake_credential_cls.assert_called_once()


def test_get_cached_arm_credential_caches_failure_without_retrying(monkeypatch):
    monkeypatch.setenv("USE_MANAGED_IDENTITY", "true")
    fake_credential_cls = MagicMock(side_effect=RuntimeError("no identity available"))

    with patch("azure.identity.DefaultAzureCredential", fake_credential_cls):
        first = get_cached_arm_credential()
        second = get_cached_arm_credential()

    assert first is None
    assert second is None
    # A credential that failed once isn't going to succeed on a retry
    # within the same process -- construction must not be re-attempted.
    fake_credential_cls.assert_called_once()
