"""Unit tests for model_family.resolve_fallback_model_id -- the
fallback-selection logic intended to be used, in a future caller, when a
client-supplied model id doesn't exist in a live model list. This module
is not yet wired into any request handler.

Locks in:
  - the fallback must not be a hardcoded id that may not exist in this
    tenant/mode -- it must come from whatever the live list marks
    isDefault=True.
  - when a models list is empty, fall back to the caller-supplied
    hard_default rather than raising.
  - a deployment that's still provisioning (isAvailable=False) must never
    be returned as a fallback, even if it's marked isDefault.
  - this is intended to be the single precedence rule used everywhere a
    model needs validating -- never two divergent rules.
"""

from __future__ import annotations

from model_family import resolve_fallback_model_id


def test_resolve_fallback_prefers_is_default_entry():
    models = [
        {"id": "gpt-4o", "isDefault": False},
        {"id": "gpt-4o-mini", "isDefault": True},
        {"id": "gpt-5", "isDefault": False},
    ]
    assert resolve_fallback_model_id(models) == "gpt-4o-mini"


def test_resolve_fallback_respects_custom_configured_default():
    models = [
        {"id": "gpt-4o-mini", "isDefault": False},
        {"id": "gpt-4o", "isDefault": False},
        {"id": "gpt-5", "isDefault": False},
        {"id": "my-custom-deployment", "isDefault": True},
    ]
    assert resolve_fallback_model_id(models) == "my-custom-deployment"


def test_resolve_fallback_falls_back_to_first_entry_if_no_default():
    models = [{"id": "only-model", "isDefault": False}]
    assert resolve_fallback_model_id(models) == "only-model"


def test_resolve_fallback_hard_default_when_list_empty():
    assert resolve_fallback_model_id([]) == "gpt-4o-mini"
    assert resolve_fallback_model_id([], hard_default="custom-default") == "custom-default"


def test_resolve_fallback_never_returns_unavailable_default_entry():
    models = [
        {"id": "gpt-4o", "isDefault": False, "isAvailable": True},
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": False},
        {"id": "gpt-5", "isDefault": False, "isAvailable": True},
    ]
    result = resolve_fallback_model_id(models)
    assert result != "gpt-4o-mini"
    assert result == "gpt-4o"


def test_resolve_fallback_never_returns_unavailable_first_entry():
    models = [
        {"id": "provisioning-model", "isDefault": False, "isAvailable": False},
        {"id": "ready-model", "isDefault": False, "isAvailable": True},
    ]
    assert resolve_fallback_model_id(models) == "ready-model"


def test_resolve_fallback_hard_default_when_all_entries_unavailable():
    models = [
        {"id": "a", "isDefault": True, "isAvailable": False},
        {"id": "b", "isDefault": False, "isAvailable": False},
    ]
    assert resolve_fallback_model_id(models) == "gpt-4o-mini"
    assert resolve_fallback_model_id(models, hard_default="x") == "x"


def test_resolve_fallback_treats_missing_isavailable_as_available():
    models = [{"id": "no-flag-set", "isDefault": True}]
    assert resolve_fallback_model_id(models) == "no-flag-set"
