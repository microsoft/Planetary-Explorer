"""End-to-end test (via FastAPI's TestClient) that ``/api/query``'s
``X-Resolved-Model``/``X-Resolved-Model-Name`` response headers survive
the real ASGI response cycle.

This is the gap the unit tests in ``test_query_model_resolution.py``
can't catch: those call ``_resolve_and_apply_query_model`` directly and
observe its mutation of the injected ``Response`` object in isolation,
which is correct but doesn't prove anything about what actually reaches
an HTTP client. FastAPI/Starlette silently DROP any headers set on an
injected ``Response`` parameter when a route handler returns a
``Response`` subclass (e.g. ``JSONResponse``) directly instead of a
plain dict/model -- only a real request/response round-trip through the
ASGI app can catch that class of bug, which is exactly what happened
here: the three ``JSONResponse(...)`` returns inside
``unified_query_processor`` (the pipeline-error path, ``ANALYZE``/
``LOAD_AND_ANALYZE``, and ``NAVIGATE``) were dropping the headers until
``headers=dict(response.headers)`` was added to each of them.

Uses ``fastapi.testclient.TestClient`` -- not a new dependency, FastAPI
already depends on Starlette's TestClient (httpx-backed) as of the
versions this project already pins in ``requirements.txt``.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import fastapi_app
from fastapi.testclient import TestClient


def _client() -> TestClient:
    # Module-level import of fastapi_app only declares globals (e.g.
    # semantic_translator = None) -- real Azure client initialization
    # happens in startup_event(), which only runs on ASGI lifespan
    # startup. Neutralize it explicitly rather than relying on
    # TestClient's lifespan-triggering behavior (which has differed
    # across Starlette/FastAPI versions) to avoid ever attempting a real
    # Azure call in a test.
    fastapi_app.app.router.on_startup.clear()
    fastapi_app.app.router.on_shutdown.clear()
    return TestClient(fastapi_app.app, raise_server_exceptions=False)


def test_pipeline_error_response_includes_resolved_model_headers():
    # Forces unified_query_processor's pipeline-error JSONResponse path
    # (fastapi_app.py's unified_query_processor, the
    # `except Exception as _v2_err: return JSONResponse(status_code=500, ...)`
    # branch) by making run_pipeline_v2 raise. A query guaranteed not to
    # hit the greeting short-circuit or the quickstart fast path, so
    # control actually reaches run_pipeline_v2.
    #
    # run_pipeline_v2 is imported locally inside unified_query_processor
    # (`from pipeline import run_pipeline_v2`), not at fastapi_app module
    # scope -- the patch target must therefore be the real source
    # module (`pipeline.run_pipeline_v2`), which the local import
    # re-fetches at call time. is_quickstart_query, by contrast, IS
    # imported at fastapi_app module scope (`from quickstart_cache
    # import is_quickstart_query`), so patching `fastapi_app.
    # is_quickstart_query` is correct for that one.
    with patch("pipeline.run_pipeline_v2", new=AsyncMock(side_effect=RuntimeError("boom"))), patch(
        "fastapi_app.is_quickstart_query", return_value=False
    ), patch("model_discovery.get_cached_arm_credential", return_value=None):
        client = _client()
        resp = client.post(
            "/api/query",
            json={"query": "analyze this region in exhaustive scientific detail"},
        )

    assert resp.status_code == 500
    assert "X-Resolved-Model" in resp.headers
    # No live ARM credential (patched to None above) -- resolves via the
    # static fallback, so the default id is whatever
    # AZURE_OPENAI_DEPLOYMENT_NAME/hard_default resolves to; we only
    # assert the header is present and non-empty, not its exact value,
    # since that depends on env vars this test doesn't control.
    assert resp.headers["X-Resolved-Model"]
