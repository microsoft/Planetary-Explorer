"""Unit tests for model_family.validate_and_resolve_model -- the full
/api/query model-validation + model-name-resolution logic, extracted so
it's testable without importing fastapi_app.

This is the exact logic responsible for 3 rounds of review findings
across PR #41/#43:
  - round 2: validation failing open with the unvalidated model still
    written to req_body when _compute_available_models() raised.
  - round 2: the invalid-model fallback was hardcoded to "gpt-4o-mini"
    instead of using the live list's isDefault entry.
  - round 3: the fallback could point at a model the tenant doesn't
    actually have (isDefault entry demoted only when a custom deployment
    is configured).
  - round 4 (this round): validation didn't filter isAvailable, and used
    two DIFFERENT precedence rules between the happy path and the
    exception-handling path.

None of the previous 3 rounds had a test directly exercising this
validation block -- these tests close that gap.
"""

from __future__ import annotations

from model_family import validate_and_resolve_model


def test_valid_model_passes_through_unchanged_with_its_model_name():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
        {"id": "gpt-5", "isDefault": False, "isAvailable": True, "modelName": "gpt-5"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model("gpt-5", models)
    assert resolved_id == "gpt-5"
    assert resolved_name == "gpt-5"


def test_unknown_model_falls_back_to_default_and_resolves_its_name():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
        {"id": "gpt-5", "isDefault": False, "isAvailable": True, "modelName": "gpt-5"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model("not-a-real-model", models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"


def test_unavailable_model_is_rejected_even_if_the_id_matches():
    # A deployment that's still provisioning must not pass validation just
    # because its id is a known entry -- PR #43 review finding.
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
        {"id": "provisioning-model", "isDefault": False, "isAvailable": False, "modelName": "gpt-5"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model("provisioning-model", models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"


def test_deployment_name_can_differ_from_real_model_name():
    # A deployment named something generic, backed by a real reasoning
    # model -- the resolved model name must reflect the REAL model, not
    # the deployment id, so callers can correctly pick reasoning_effort.
    models = [
        {"id": "analyst", "isDefault": True, "isAvailable": True, "modelName": "gpt-5"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model("analyst", models)
    assert resolved_id == "analyst"
    assert resolved_name == "gpt-5"


def test_empty_models_list_falls_back_to_hard_default_with_no_model_name():
    resolved_id, resolved_name = validate_and_resolve_model("anything", [])
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name is None


def test_custom_hard_default_is_respected():
    resolved_id, resolved_name = validate_and_resolve_model(
        "anything", [], hard_default="custom-default"
    )
    assert resolved_id == "custom-default"
    assert resolved_name is None


def test_none_selected_model_is_treated_as_invalid_and_falls_back():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model(None, models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"
