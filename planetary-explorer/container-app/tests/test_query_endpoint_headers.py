"""End-to-end test (via FastAPI's TestClient) that ``/api/query``'s
``X-Resolved-Model``/``X-Resolved-Model-Name`` response headers survive
the real ASGI response cycle, across all three ``JSONResponse`` return
paths inside ``unified_query_processor`` -- not just the pipeline-error
one.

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
``headers=dict(response.headers)`` was added to each of them. All three
are exercised below (not just the error path) -- removing ``headers=``
from any single one of them should now fail a test.

Uses ``fastapi.testclient.TestClient`` -- not a new dependency, FastAPI
already depends on Starlette's TestClient (httpx-backed) as of the
versions this project already pins in ``requirements.txt``.

Auth: ``/api/query`` is NOT in ``auth_middleware.OPEN_PATHS`` and auth
is enabled by default (``EntraAuthMiddleware._enabled`` is only False
when ``DISABLE_AUTH`` is explicitly ``true``/``1``/``yes``) -- an
unauthenticated request here gets a 401 from the middleware before the
route handler ever runs, which would make every assertion below about
the *handler's* behavior vacuously pass for the wrong reason (there's
no 500/response body to inspect; a 401 has none of the asserted
headers either, so a naive version of this test could appear to pass
or fail for a completely unrelated reason). Every test function below
patches ``DISABLE_AUTH=true`` into the environment via
``patch.dict(os.environ, ...)`` and forces Starlette to rebuild its
middleware stack (which reads ``DISABLE_AUTH`` once, in
``EntraAuthMiddleware.__init__``, and is normally built once lazily on
first dispatch then cached on ``app.middleware_stack`` for the
process's lifetime) so the patched value actually takes effect for
that request rather than being silently ignored because a prior
test/request already built and cached the stack with auth enabled.
"""

from __future__ import annotations

import os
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
    # Force a rebuild of the cached middleware stack so
    # EntraAuthMiddleware.__init__ re-reads DISABLE_AUTH from the
    # (already-patched, by the caller) environment, instead of reusing a
    # stack built by an earlier test/request with auth enabled. Starlette
    # builds `self.middleware_stack` lazily on first dispatch and caches
    # it on the app instance for its lifetime -- `fastapi_app.app` is a
    # single module-level object shared by every test in this process,
    # so without this reset only the very first test to ever dispatch a
    # request would have its DISABLE_AUTH patch actually take effect.
    fastapi_app.app.middleware_stack = None
    return TestClient(fastapi_app.app, raise_server_exceptions=False)


def _post_query_with_auth_disabled(payload: dict):
    with patch.dict(os.environ, {"DISABLE_AUTH": "true"}):
        client = _client()
        return client.post("/api/query", json=payload)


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
        resp = _post_query_with_auth_disabled(
            {"query": "analyze this region in exhaustive scientific detail"}
        )

    assert resp.status_code == 500
    assert resp.headers.get("X-Resolved-Model")


def test_analyze_response_includes_resolved_model_headers():
    # Forces the ANALYZE/LOAD_AND_ANALYZE JSONResponse branch --
    # `if v2_result.get("action") in ("ANALYZE", "LOAD_AND_ANALYZE"): return JSONResponse(...)`.
    # Removing `headers=dict(response.headers)` from specifically THIS
    # return would break no other test in this file -- this is the gap
    # the reviewer identified.
    with patch(
        "pipeline.run_pipeline_v2",
        new=AsyncMock(return_value={"action": "ANALYZE", "answer": "the answer"}),
    ), patch("fastapi_app.is_quickstart_query", return_value=False), patch(
        "model_discovery.get_cached_arm_credential", return_value=None
    ):
        resp = _post_query_with_auth_disabled(
            {"query": "analyze this region in exhaustive scientific detail"}
        )

    assert resp.status_code == 200
    assert resp.json().get("action") == "ANALYZE"
    assert resp.headers.get("X-Resolved-Model")


def test_navigate_response_includes_resolved_model_headers():
    # Forces the NAVIGATE JSONResponse branch --
    # `if v2_result.get("action") == "NAVIGATE": ... return JSONResponse(...)`.
    # Same rationale as the ANALYZE case above: this return's
    # `headers=dict(response.headers)` is otherwise untested.
    with patch(
        "pipeline.run_pipeline_v2",
        new=AsyncMock(
            return_value={
                "action": "NAVIGATE",
                "answer": "Flying to Tokyo",
                "navigate_to": {"bbox": [139.0, 35.0, 140.0, 36.0]},
                "location_name": "Tokyo",
            }
        ),
    ), patch("fastapi_app.is_quickstart_query", return_value=False), patch(
        "model_discovery.get_cached_arm_credential", return_value=None
    ):
        resp = _post_query_with_auth_disabled({"query": "show me Tokyo"})

    assert resp.status_code == 200
    assert resp.json().get("action") == "navigate_to"
    assert resp.headers.get("X-Resolved-Model")
