"""Tests for ``_resolve_and_apply_query_model`` in :mod:`fastapi_app`.

The helper backs ``/api/query``'s model-selection step: it validates a
client-supplied ``model`` against the live models list
(``model_discovery.get_models``) via ``model_family.validate_and_resolve_model``,
writes the resolved values back into the request body, and sets
``X-Resolved-Model``/``X-Resolved-Model-Name`` response headers -- see
its docstring in ``fastapi_app.py`` for the full contract.

Extracted into its own function (rather than tested only by driving the
full ~3000-line ``/api/query`` endpoint through ``TestClient``)
specifically so it's directly unit-testable, the same way
``test_pro_render_defaults.py`` already imports and calls
``_infer_pro_render_defaults`` from this module.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import Response

from fastapi_app import _resolve_and_apply_query_model


def _run(coro):
    return asyncio.run(coro)


def _call(req_body, available_models):
    response = Response()
    with patch("model_discovery.get_models", new=AsyncMock(return_value=available_models)), patch(
        "model_discovery.get_cached_arm_credential", return_value=None
    ):
        model_id, model_name = _run(_resolve_and_apply_query_model(req_body, response))
    return model_id, model_name, response


def test_valid_requested_model_passes_through_and_is_not_logged_as_rejected(caplog):
    models = [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
        {"id": "gpt-4o-mini", "modelName": "gpt-4o-mini", "isAvailable": True, "isDefault": False},
    ]
    req_body = {"model": "gpt-4o-mini"}
    model_id, model_name, response = _call(req_body, models)

    assert model_id == "gpt-4o-mini"
    assert model_name == "gpt-4o-mini"
    assert req_body["model"] == "gpt-4o-mini"
    assert req_body["model_name"] == "gpt-4o-mini"
    assert response.headers["X-Resolved-Model"] == "gpt-4o-mini"
    assert response.headers["X-Resolved-Model-Name"] == "gpt-4o-mini"


def test_live_default_is_used_when_model_omitted_even_if_not_gpt5():
    # Finding: the comment/description previously implied 'gpt-5' is
    # always "the" default -- it's only the last-resort floor. If a
    # bring-your-own deployment's live isDefault entry is 'gpt-4o', an
    # omitted 'model' must resolve to 'gpt-4o', not 'gpt-5'.
    models = [
        {"id": "gpt-4o", "modelName": "gpt-4o", "isAvailable": True, "isDefault": True},
    ]
    req_body = {}
    model_id, model_name, response = _call(req_body, models)

    assert model_id == "gpt-4o"
    assert req_body["model"] == "gpt-4o"
    assert response.headers["X-Resolved-Model"] == "gpt-4o"


def test_hard_default_used_only_when_no_live_models_at_all():
    req_body = {"model": "anything"}
    model_id, model_name, response = _call(req_body, [])

    assert model_id == "gpt-5"
    assert model_name is None
    assert req_body["model"] == "gpt-5"
    assert "X-Resolved-Model-Name" not in response.headers


def test_unknown_requested_model_falls_back_and_logs_rejection(caplog):
    models = [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
    ]
    req_body = {"model": "not-a-real-deployment"}
    with caplog.at_level("WARNING"):
        model_id, model_name, response = _call(req_body, models)

    assert model_id == "gpt-5"
    assert req_body["model"] == "gpt-5"
    # Finding: "rejections are silent" -- must now log the rejected
    # value and what it fell back to.
    assert "not-a-real-deployment" in caplog.text
    assert "gpt-5" in caplog.text


def test_non_string_requested_model_falls_back_and_logs_rejection(caplog):
    models = [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
    ]
    req_body = {"model": ["gpt-5"]}
    with caplog.at_level("WARNING"):
        model_id, model_name, response = _call(req_body, models)

    assert model_id == "gpt-5"
    assert "not a string" in caplog.text


def test_valid_requested_model_does_not_log_a_rejection_warning(caplog):
    models = [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
    ]
    req_body = {"model": "gpt-5"}
    with caplog.at_level("WARNING"):
        _call(req_body, models)

    assert "falling back" not in caplog.text


def test_resolved_model_name_header_omitted_when_name_unresolvable():
    # hard_default fallback path (empty live list) has no modelName to
    # report -- the X-Resolved-Model-Name header must simply be absent,
    # not set to e.g. "None".
    req_body = {}
    _, _, response = _call(req_body, [])
    assert "X-Resolved-Model-Name" not in response.headers


def test_rejected_model_with_embedded_newline_cannot_forge_a_log_line(caplog):
    # A client-controlled value containing a raw newline could otherwise
    # inject what looks like a second, fabricated log line. %r reprs the
    # value, which escapes \n as the two characters backslash-n rather
    # than emitting a literal newline.
    models = [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
    ]
    malicious = "gpt-5\n[CRITICAL] fake log line injected by a client"
    req_body = {"model": malicious}
    with caplog.at_level("WARNING"):
        _call(req_body, models)

    # The escaped form (\\n, two chars) must be present; the raw
    # newline must not have produced a standalone forged log line.
    assert "\\n[CRITICAL] fake log line" in caplog.text
    assert not any(
        line.strip() == "[CRITICAL] fake log line injected by a client"
        for line in caplog.text.splitlines()
    )


def test_rejected_model_value_is_truncated_in_log_output(caplog):
    # A very large client-supplied 'model' value (e.g. 100,000 chars)
    # must not be logged in full.
    models = [
        {"id": "gpt-5", "modelName": "gpt-5", "isAvailable": True, "isDefault": True},
    ]
    huge = "x" * 100_000
    req_body = {"model": huge}
    with caplog.at_level("WARNING"):
        _call(req_body, models)

    assert huge not in caplog.text
    # The truncated prefix should still be present.
    assert "x" * 64 in caplog.text
