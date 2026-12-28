"""Unit tests for model_family.validate_and_resolve_model.

As of this PR, this function IS wired into /api/query
(fastapi_app.py's unified_query_processor): req_body.get('model') is
passed straight to validate_and_resolve_model() alongside the live
models list from model_discovery.get_models(), rather than being
trusted as-is. selected_model originates from a raw JSON request body
a client controls, so it can be ANY JSON type: a string, None, a
number, a list, a dict, etc. A naive
`selected_model not in {m["id"]: m for m in models}` dict-membership
check raises `TypeError: unhashable type` if given a list or dict for
"model" -- a real, client-reachable crash were this guard not in
place. The non-string-input tests below lock that guard in.

These tests exercise validate_and_resolve_model() directly, as a
standalone function -- they do not import fastapi_app.py (which pulls
in a large dependency graph not installable in every test environment)
and do not assert on the /api/query endpoint's request/response cycle.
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
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
        {"id": "provisioning-model", "isDefault": False, "isAvailable": False, "modelName": "gpt-5"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model("provisioning-model", models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"


def test_deployment_name_can_differ_from_real_model_name():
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


# ---------------------------------------------------------------------------
# Crash-safety: selected_model can be ANY JSON type from a raw client
# request body, not just a string. None of these must raise.
# ---------------------------------------------------------------------------


def test_list_selected_model_does_not_raise_and_falls_back():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model(["gpt-5"], models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"


def test_dict_selected_model_does_not_raise_and_falls_back():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model({"model": "gpt-5"}, models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"


def test_int_selected_model_does_not_raise_and_falls_back():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model(12345, models)
    assert resolved_id == "gpt-4o-mini"
    assert resolved_name == "gpt-4o-mini"


def test_bool_selected_model_does_not_raise_and_falls_back():
    # bool is technically hashable (True == 1, False == 0 in Python), but
    # it should still never be treated as a valid model id.
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model(True, models)
    assert resolved_id == "gpt-4o-mini"


def test_set_selected_model_does_not_raise_and_falls_back():
    models = [
        {"id": "gpt-4o-mini", "isDefault": True, "isAvailable": True, "modelName": "gpt-4o-mini"},
    ]
    resolved_id, resolved_name = validate_and_resolve_model({"gpt-5"}, models)
    assert resolved_id == "gpt-4o-mini"
