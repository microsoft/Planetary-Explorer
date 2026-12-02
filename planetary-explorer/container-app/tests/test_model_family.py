"""Unit tests for model_family.reasoning_effort_for_model /
reasoning_effort_for_deployment -- the per-model-family mapping that
will be used by AnalystAgent, ContextualAgent, ClarifierAgent, and
semantic_translator.tile_selector_agent (in a follow-up PR) to decide
between ``reasoning_effort`` and ``temperature`` kwargs.

Only the base gpt-5-family reasoning models (gpt-5, gpt-5-mini,
gpt-5-nano) accept "minimal" (and higher); o-series (o1/o3/o4) models
only accept "low"/"medium"/"high" and reject "minimal" with an HTTP 400
-- using the same value for both families is a real bug.

"gpt-5-chat" (and its "-latest"/dated-snapshot variants) is a distinct
NON-reasoning model per Microsoft Learn docs and must NOT receive
reasoning_effort, despite matching a naive "gpt-5" prefix check.
"""

from __future__ import annotations

import pytest

from model_family import (
    is_reasoning_family,
    reasoning_effort_for_deployment,
    reasoning_effort_for_model,
)


@pytest.mark.parametrize(
    "model,expected",
    [
        ("gpt-5", "minimal"),
        ("gpt-5-mini", "minimal"),
        ("gpt-5-nano", "minimal"),
        ("GPT-5", "minimal"),  # case-insensitive
        ("o1", "low"),
        ("o3", "low"),
        ("o3-mini", "low"),
        ("o4", "low"),
        ("o4-mini", "low"),
        ("O1-PREVIEW", "low"),  # case-insensitive
    ],
)
def test_reasoning_effort_for_reasoning_family_models(model, expected):
    assert reasoning_effort_for_model(model) == expected


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "gpt-4.1-mini",
        # Unverified -- NOT in the confirmed-reasoning allowlist, so must
        # NOT be assumed to accept reasoning_effort just because it
        # starts with "gpt-5".
        "gpt-5.5",
        "",
        None,
    ],
)
def test_reasoning_effort_none_for_non_reasoning_models(model):
    assert reasoning_effort_for_model(model) is None


@pytest.mark.parametrize(
    "model",
    [
        "gpt-5-chat",
        "GPT-5-CHAT",  # case-insensitive
        "gpt-5-chat-latest",
        "gpt-5-chat-2025-08-07",  # dated snapshot
    ],
)
def test_reasoning_effort_none_for_non_reasoning_chat_variants(model):
    # Confirmed via Microsoft Learn docs (models-sold-directly-by-azure):
    # gpt-5-chat and its variants do not list "Reasoning" as a capability
    # and reject reasoning_effort, unlike gpt-5/gpt-5-mini/gpt-5-nano.
    assert reasoning_effort_for_model(model) is None


@pytest.mark.parametrize(
    "model,expected",
    [
        # "-chat-prod" is NOT a recognized "-chat" variant suffix (only
        # bare "-chat", "-chat-latest", or a dated "-chat-YYYY-MM-DD"
        # snapshot are) -- falls through to the gpt-5 reasoning-model
        # check, but "gpt-5-chat-prod" isn't an exact base-name match
        # either, so it resolves to None via the allowlist, not via the
        # chat-variant exclusion. Included to pin the regex boundary.
        ("gpt-5-chat-prod", None),
        # "o3-chat-demo" is an o-series name, not a gpt-5 name -- the
        # chat-variant exclusion only applies to the gpt-5 check, so this
        # still correctly resolves via the o-series prefix match.
        ("o3-chat-demo", "low"),
    ],
)
def test_chat_variant_regex_boundary_cases(model, expected):
    assert reasoning_effort_for_model(model) == expected


def test_is_reasoning_family_matches_reasoning_effort_result():
    assert is_reasoning_family("gpt-5") is True
    assert is_reasoning_family("o3") is True
    assert is_reasoning_family("gpt-4o-mini") is False
    assert is_reasoning_family("gpt-5-chat") is False
    assert is_reasoning_family(None) is False


# ---------------------------------------------------------------------------
# reasoning_effort_for_deployment -- prefers the real ARM model name,
# falls back to the deployment-name heuristic when unavailable.
# ---------------------------------------------------------------------------


def test_prefers_model_name_over_deployment_name_when_given():
    # Deployment named something generic, but the real underlying model
    # is gpt-5 -- must still get "minimal", not fall through to None just
    # because the deployment name doesn't look like a model family.
    assert reasoning_effort_for_deployment("analyst", model_name="gpt-5") == "minimal"
    assert reasoning_effort_for_deployment("chat-prod", model_name="o3") == "low"


def test_model_name_overrides_misleading_deployment_name():
    # Deployment literally named "gpt-5" but actually backed by the
    # non-reasoning gpt-5-chat model -- model_name must win.
    assert reasoning_effort_for_deployment("gpt-5", model_name="gpt-5-chat") is None


def test_falls_back_to_deployment_name_when_model_name_unavailable():
    # Static-fallback mode (no ARM access): model_name is None, so this
    # degrades to the same heuristic reasoning_effort_for_model() uses.
    assert reasoning_effort_for_deployment("gpt-5", model_name=None) == "minimal"
    assert reasoning_effort_for_deployment("gpt-4o-mini", model_name=None) is None
    assert reasoning_effort_for_deployment("gpt-4o-mini", model_name="") is None


def test_falls_back_to_deployment_name_when_model_name_not_passed():
    assert reasoning_effort_for_deployment("o4-mini") == "low"
