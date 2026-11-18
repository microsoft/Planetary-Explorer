"""Unit tests for model_family.reasoning_effort_for_model /
reasoning_effort_for_deployment -- the per-model-family mapping used by
AnalystAgent, ContextualAgent, ClarifierAgent, and
semantic_translator.tile_selector_agent to decide between
``reasoning_effort`` and ``temperature`` kwargs.

gpt-5-family REASONING models accept "minimal" (and higher); o-series
(o1/o3/o4) models only accept "low"/"medium"/"high" and reject "minimal"
with an HTTP 400 -- using the same value for both families was the
original bug (PR #31 review finding). These tests lock in the per-family
mapping so a future refactor can't silently reintroduce that regression.

PR #43 review finding: "gpt-5-chat" (and other "*-chat" variants) is a
distinct NON-reasoning model per Microsoft Learn docs and must NOT
receive reasoning_effort, despite matching a naive "gpt-5" prefix check.
The original version of this test file incorrectly asserted
reasoning_effort_for_model("gpt-5-chat") == "minimal" -- that assertion
was wrong and has been corrected below to assert None.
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
        ("gpt-5.5", "minimal"),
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
        "gpt-5.5-chat",
        "GPT-5-CHAT",  # case-insensitive
        "gpt-5-chat-latest",
    ],
)
def test_reasoning_effort_none_for_non_reasoning_chat_variants(model):
    # Confirmed via Microsoft Learn docs (models-sold-directly-by-azure):
    # gpt-5-chat and its variants do not list "Reasoning" as a capability
    # and reject reasoning_effort, unlike gpt-5/gpt-5-mini/gpt-5-nano.
    assert reasoning_effort_for_model(model) is None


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

