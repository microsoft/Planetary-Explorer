"""Unit tests for model_family.is_reasoning_family /
reasoning_effort_for_model / reasoning_effort_for_deployment -- the
per-model-family mapping that will be used by AnalystAgent,
ContextualAgent, ClarifierAgent, and semantic_translator.tile_selector_
agent (in a follow-up PR) to decide between ``reasoning_effort`` and
``temperature`` kwargs.

Two separate questions:
  - is_reasoning_family(model): broad, prefix-based. The entire gpt-5.x
    family (gpt-5, gpt-5-mini, gpt-5-nano, gpt-5-pro, gpt-5-codex,
    gpt-5.1, gpt-5.2, gpt-5.4, gpt-5.5, gpt-5.6-*, GPT-6 variants, etc.)
    is confirmed "Reasoning" per Microsoft Learn, EXCEPT the "*-chat"
    variants (gpt-5-chat, gpt-5.2-chat, gpt-5.3-chat -- none of which
    list "Reasoning"), with ONE confirmed exception: gpt-5.1-chat's
    capability row DOES list "Reasoning", unlike the other *-chat
    variants -- each name was individually checked against Learn's
    tables, this is not a uniform rule. o-series (o1/o3/o4, including
    o1-mini) is always reasoning. gpt-chat-latest is also reasoning (a
    fixed, non-configurable effort level) despite matching neither
    prefix. Reasoning models (other than GPT-6 Astra) reject
    `temperature` outright per Learn, so this function must not
    under-report reasoning models -- an exact allowlist here is wrong.
  - reasoning_effort_for_model(model): narrow, allowlist-based. Only
    returns a specific effort value ("minimal") for the base
    gpt-5/gpt-5-mini/gpt-5-nano names that Learn confirms accept it; o1/
    o3/o4 (except o1-mini, which Learn confirms doesn't support
    reasoning_effort at all) accept "low" (using "minimal" for o-series
    causes an HTTP 400). Returns None for every other reasoning-family
    model (gpt-5.1, gpt-5-pro, o1-mini, gpt-chat-latest, etc.) -- that
    None does NOT mean "use temperature", it means "this module has no
    usable effort value for this model"; callers must check
    is_reasoning_family() separately.
"""

from __future__ import annotations

import pytest

from model_family import (
    is_reasoning_family,
    is_reasoning_family_for_deployment,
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
def test_reasoning_effort_for_verified_reasoning_models(model, expected):
    assert reasoning_effort_for_model(model) == expected


def test_o1_mini_is_reasoning_family_but_has_no_effort_value():
    # Per Microsoft Learn: "o1-mini doesn't support reasoning_effort."
    # It's still reasoning-family (must not get temperature), it just
    # has no usable reasoning_effort value -- a distinct carve-out from
    # the rest of the o-series prefix.
    assert is_reasoning_family("o1-mini") is True
    assert reasoning_effort_for_model("o1-mini") is None


def test_gpt_chat_latest_is_reasoning_family_but_has_no_effort_value():
    # Per Microsoft Learn: gpt-chat-latest lists "Reasoning" but "uses a
    # fixed, nonzero reasoning level... you can't configure this level
    # with the reasoning_effort parameter." Matches neither the gpt-5/
    # gpt-6 prefix nor the o-series prefix, so it needs its own check.
    assert is_reasoning_family("gpt-chat-latest") is True
    assert reasoning_effort_for_model("gpt-chat-latest") is None


@pytest.mark.parametrize(
    "model",
    [5, 5.0, True, ["gpt-5"], {"model": "gpt-5"}, object()],
)
def test_non_string_input_does_not_crash(model):
    # A client could send any JSON type for a "model" field; neither
    # function may raise on non-string input (matches the crash-safety
    # guard already established for validate_and_resolve_model).
    assert is_reasoning_family(model) is False
    assert reasoning_effort_for_model(model) is None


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
        # Real reasoning models per Microsoft Learn (gpt-5.1, gpt-5-pro,
        # gpt-5-codex, etc.) -- reasoning_effort_for_model() correctly
        # returns None for these (no individually-verified effort value),
        # but they are NOT "non-reasoning" -- see
        # test_is_reasoning_family_is_broad_for_gpt5_variants below.
        # Asserting None here only pins reasoning_effort_for_model()'s
        # narrow allowlist behavior, not a claim about reasoning status.
        "gpt-5.1",
        "gpt-5.2",
        "gpt-5-pro",
        "gpt-5-codex",
        "gpt-5.1-codex",
    ],
)
def test_reasoning_effort_none_for_unverified_gpt5_variants(model):
    assert reasoning_effort_for_model(model) is None


@pytest.mark.parametrize(
    "model",
    [
        "gpt-5-chat",
        "GPT-5-CHAT",  # case-insensitive
        "gpt-5-chat-latest",
        "gpt-5-chat-2025-08-07",  # dated snapshot
        # gpt-5.1-chat is deliberately excluded here -- see
        # test_gpt_5_1_chat_is_the_reasoning_chat_exception below.
        "gpt-5.2-chat",
        "gpt-5.3-chat",
    ],
)
def test_reasoning_effort_none_for_non_reasoning_chat_variants(model):
    # Confirmed via Microsoft Learn docs (models-sold-directly-by-azure):
    # these *-chat variants are historical/retired and do not list
    # "Reasoning" as a capability.
    assert reasoning_effort_for_model(model) is None
    assert is_reasoning_family(model) is False


@pytest.mark.parametrize(
    "model",
    ["gpt-5.1-chat", "GPT-5.1-CHAT", "gpt-5.1-chat-latest", "gpt-5.1-chat-2025-11-13"],
)
def test_gpt_5_1_chat_is_the_reasoning_chat_exception(model):
    # Unlike gpt-5-chat/gpt-5.2-chat/gpt-5.3-chat, Microsoft Learn's
    # capability row for gpt-5.1-chat explicitly lists "Reasoning" --
    # confirmed NOT a uniform "all *-chat variants are non-reasoning"
    # rule. is_reasoning_family() must return True; there's no verified
    # reasoning_effort value for it, so that stays None.
    assert is_reasoning_family(model) is True
    assert reasoning_effort_for_model(model) is None


def test_chat_variant_regex_does_not_match_unrelated_suffix():
    # "-chat-prod" is NOT a recognized "-chat" variant suffix (only bare
    # "-chat", "-chat-latest", or a dated "-chat-YYYY-MM-DD" snapshot
    # are). Pins the regex boundary on BOTH functions -- an unanchored
    # regex would incorrectly exclude this name, but it isn't in the
    # verified-minimal allowlist either way, so reasoning_effort_for_
    # model() returning None here doesn't by itself prove the regex is
    # anchored correctly (that's why is_reasoning_family must be
    # asserted True here too).
    assert reasoning_effort_for_model("gpt-5-chat-prod") is None
    assert is_reasoning_family("gpt-5-chat-prod") is True


def test_chat_variant_exclusion_is_scoped_to_gpt5_branch_only():
    # The chat-variant regex is only ever consulted inside the gpt-5
    # prefix branch of reasoning_effort_for_model/is_reasoning_family --
    # an o-series name is never passed through it, so a hypothetical
    # "o3-chat" is unaffected and still resolves via the o-series check.
    assert reasoning_effort_for_model("o3-chat-demo") == "low"
    assert is_reasoning_family("o3-chat-demo") is True


# ---------------------------------------------------------------------------
# is_reasoning_family -- broad, prefix-based; decoupled from
# reasoning_effort_for_model (which is intentionally narrow -- see
# module docstring for why conflating the two is a correctness bug).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model",
    [
        "gpt-5",
        "gpt-5-mini",
        "gpt-5-nano",
        "gpt-5-pro",
        "gpt-5-codex",
        "gpt-5.1",
        "gpt-5.1-codex",
        "gpt-5.2",
        "gpt-5.2-codex",
        "gpt-5.4",
        "gpt-5.4-pro",
        "gpt-5.5",
        "gpt-5.6-sol",
        "gpt-6-astra",
        "gpt-6.1-sol",
        "o1",
        "o3",
        "o4-mini",
    ],
)
def test_is_reasoning_family_is_broad_for_all_known_reasoning_models(model):
    # Every one of these is confirmed "Reasoning" per Microsoft Learn --
    # is_reasoning_family() must return True for all of them, even though
    # reasoning_effort_for_model() only has a verified value for the base
    # gpt-5/gpt-5-mini/gpt-5-nano/o-series names.
    assert is_reasoning_family(model) is True


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "gpt-5-chat",
        "gpt-5.2-chat",
        "gpt-5.3-chat",
        "",
        None,
    ],
)
def test_is_reasoning_family_false_for_non_reasoning_models(model):
    assert is_reasoning_family(model) is False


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


def test_is_reasoning_family_for_deployment_closes_the_deployment_name_footgun():
    # Deployment named "analyst" backed by the real model "gpt-5.1" --
    # is_reasoning_family("analyst") alone is False (no prefix match on
    # the deployment name), which would let a caller incorrectly send
    # temperature. is_reasoning_family_for_deployment() must resolve
    # through the real model name instead, same pattern as
    # reasoning_effort_for_deployment().
    assert is_reasoning_family("analyst") is False
    assert is_reasoning_family_for_deployment("analyst", model_name="gpt-5.1") is True
    assert is_reasoning_family_for_deployment("analyst") is False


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
