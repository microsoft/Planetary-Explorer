"""Live Azure OpenAI deployment discovery via ARM, with a static fallback.

This module backs the ``/api/models`` endpoint. It is intentionally kept
free of any FastAPI import so the discovery logic (the part worth
testing) can be exercised directly in tests without needing to spin up
the app or mock a request/response cycle.

Two paths, by design:

1. ``discover_models_via_arm(credential)`` -- calls the ARM Cognitive
   Services "list deployments" REST API
   (``GET .../accounts/{account}/deployments``) to get the live list of
   deployments actually provisioned in this environment, each carrying
   its real underlying model name (``properties.model.name``) separate
   from its deployment id. Returns ``None`` (NOT an empty list) when
   discovery couldn't be *attempted* at all (missing
   AZURE_SUBSCRIPTION_ID/AZURE_RESOURCE_GROUP/AZURE_OPENAI_ACCOUNT_NAME,
   credential/token failure, network error, unexpected response shape).
   An empty list IS a meaningful, distinct result (a reachable account
   with zero deployments) and must not be silently treated the same as
   "couldn't check" -- conflating the two would make a real
   zero-deployments account incorrectly fall back to the static list
   instead of correctly reporting "no models available".

2. ``static_fallback_models()`` -- derived from the same
   ``AZURE_OPENAI_DEPLOYMENT_NAME`` / ``AZURE_OPENAI_FAST_DEPLOYMENT``
   env vars already used by ``fastapi_app.py``'s startup initialization,
   so the fallback never advertises a deployment name that doesn't
   match what the rest of the app is actually configured to call.

``get_models(credential)`` is the single entry point a caller (the
``/api/models`` endpoint) should use: it never raises. Any failure
during ARM discovery degrades to the static fallback rather than
breaking the endpoint -- a client-facing model list must always return
*something* usable, even in a misconfigured or network-degraded
environment.

Each returned model dict has the shape
``{"id": str, "modelName": str, "isAvailable": bool, "isDefault": bool}``
-- the same shape ``model_family.resolve_fallback_model_id`` and
``model_family.validate_and_resolve_model`` already expect (``id`` is
the deployment name used for routing/caching; ``modelName`` is the real
underlying model, used by ``model_family.reasoning_effort_for_deployment``
to pick the right ``reasoning_effort``/``temperature`` behavior).
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional

import httpx

from cloud_config import cloud_cfg

logger = logging.getLogger(__name__)

# Stable, documented ARM API version for the Cognitive Services
# "deployments" resource -- pinned explicitly rather than left to ARM's
# default, so a future ARM-side default-version bump can't silently
# change this endpoint's response shape out from under us.
_ARM_DEPLOYMENTS_API_VERSION = "2023-05-01"

_ARM_REQUEST_TIMEOUT_SECONDS = 10.0


def static_fallback_models() -> List[Dict[str, Any]]:
    """Static model list used when ARM discovery is unavailable or
    not configured.

    Mirrors the ``AZURE_OPENAI_DEPLOYMENT_NAME`` (primary, default)
    and ``AZURE_OPENAI_FAST_DEPLOYMENT`` (secondary) env vars already
    read by ``fastapi_app.py``'s startup initialization -- this static
    list is only ever a *name*, not a guarantee the deployment exists,
    but using the same env vars the rest of the app already depends on
    means it can never drift from what the app is actually configured
    to call.
    """
    primary = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    fast = os.getenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")

    models: List[Dict[str, Any]] = [
        {"id": primary, "modelName": primary, "isAvailable": True, "isDefault": True},
    ]
    if fast and fast != primary:
        models.append(
            {"id": fast, "modelName": fast, "isAvailable": True, "isDefault": False}
        )
    return models


def _parse_arm_deployments(payload: Dict[str, Any], default_deployment: str) -> List[Dict[str, Any]]:
    """Map an ARM ``deployments.list`` response body to this module's
    model dict shape.

    A deployment is considered available unless ARM explicitly reports
    a non-"Succeeded" ``provisioningState`` (e.g. "Creating",
    "Deleting", "Failed") -- a deployment that's still provisioning
    must never be offered as a routable model, since a request to it
    would just fail immediately.
    """
    models: List[Dict[str, Any]] = []
    for item in payload.get("value", []) or []:
        name = item.get("name")
        if not name:
            continue
        props = item.get("properties") or {}
        model_info = props.get("model") or {}
        model_name = model_info.get("name") or name
        provisioning_state = (props.get("provisioningState") or "").lower()
        is_available = provisioning_state in ("", "succeeded")
        models.append(
            {
                "id": name,
                "modelName": model_name,
                "isAvailable": is_available,
                "isDefault": name == default_deployment,
            }
        )

    if models and not any(m["isDefault"] for m in models):
        # AZURE_OPENAI_DEPLOYMENT_NAME didn't match any live deployment
        # name (e.g. stale config after a deployment rename) -- mark the
        # first *available* entry default instead of leaving every entry
        # isDefault=False, which would make
        # model_family.resolve_fallback_model_id()'s precedence silently
        # degrade to "first available" on every single call instead of
        # respecting the configured intent when it's still resolvable.
        for m in models:
            if m["isAvailable"]:
                m["isDefault"] = True
                break

    return models


async def discover_models_via_arm(credential: Any) -> Optional[List[Dict[str, Any]]]:
    """Attempt live model discovery via the ARM Cognitive Services
    "list deployments" REST API.

    Args:
        credential: An azure-identity credential object (e.g.
            ``DefaultAzureCredential``) with a ``get_token(scope)``
            method. Required -- pass ``None`` to skip discovery
            entirely (returns ``None`` immediately).

    Returns:
        The live deployments list, or ``None`` if discovery couldn't be
        attempted/completed (missing config, no credential, auth
        failure, network error, or an unparseable response). See the
        module docstring for why ``None`` and ``[]`` are deliberately
        different outcomes.
    """
    if credential is None:
        return None

    subscription_id = os.getenv("AZURE_SUBSCRIPTION_ID", "")
    resource_group = os.getenv("AZURE_RESOURCE_GROUP", "")
    account_name = os.getenv("AZURE_OPENAI_ACCOUNT_NAME", "")
    if not (subscription_id and resource_group and account_name):
        logger.info(
            "[MODEL-DISCOVERY] ARM discovery skipped -- missing one or more of "
            "AZURE_SUBSCRIPTION_ID/AZURE_RESOURCE_GROUP/AZURE_OPENAI_ACCOUNT_NAME"
        )
        return None

    try:
        # get_token() is a blocking call (network round-trip to Entra
        # ID / IMDS) -- running it on the event loop thread would stall
        # every other in-flight request on this worker for its
        # duration. Offloaded to a worker thread since this runs on the
        # request path (unlike the one-time startup credential use
        # elsewhere in this app, where blocking briefly at startup is
        # harmless).
        token = await asyncio.to_thread(credential.get_token, f"{cloud_cfg.arm_endpoint}/.default")
    except Exception as exc:
        logger.warning("[MODEL-DISCOVERY] failed to acquire ARM token: %s", exc)
        return None

    url = (
        f"{cloud_cfg.arm_endpoint}/subscriptions/{subscription_id}/resourceGroups/"
        f"{resource_group}/providers/Microsoft.CognitiveServices/accounts/"
        f"{account_name}/deployments"
    )
    headers = {"Authorization": f"Bearer {token.token}"}
    params = {"api-version": _ARM_DEPLOYMENTS_API_VERSION}

    try:
        async with httpx.AsyncClient(timeout=_ARM_REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.get(url, headers=headers, params=params)
            response.raise_for_status()
            payload = response.json()
    except Exception as exc:
        logger.warning("[MODEL-DISCOVERY] ARM deployments request failed: %s", exc)
        return None

    if not isinstance(payload, dict):
        logger.warning("[MODEL-DISCOVERY] unexpected ARM response shape (not an object): %r", type(payload))
        return None

    default_deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    try:
        return _parse_arm_deployments(payload, default_deployment)
    except Exception as exc:
        logger.warning("[MODEL-DISCOVERY] failed to parse ARM deployments response: %s", exc)
        return None


async def get_models(credential: Any = None) -> List[Dict[str, Any]]:
    """Resolve the live models list: ARM discovery with a static
    fallback. Never raises.

    Args:
        credential: An azure-identity credential to use for ARM
            discovery, or ``None`` to go straight to the static
            fallback (e.g. when managed identity isn't configured in
            this environment).
    """
    try:
        live = await discover_models_via_arm(credential)
    except Exception as exc:  # pragma: no cover - defensive; discover_models_via_arm already catches its own errors
        logger.warning("[MODEL-DISCOVERY] unexpected error during ARM discovery: %s", exc)
        live = None

    if live is not None:
        return live
    return static_fallback_models()
