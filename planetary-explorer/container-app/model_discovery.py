"""Live Azure OpenAI deployment discovery via ARM, with a static fallback.

This module backs the ``/api/models`` endpoint. It is intentionally kept
free of any FastAPI import so the discovery logic (the part worth
testing) can be exercised directly in tests without needing to spin up
the app or mock a request/response cycle.

Deployment wiring: both ``planetary-explorer/infra/app/web.bicep``
(IaC/azd path) and ``scripts/deploy-backend.sh`` (GitHub Actions path)
set ``AZURE_SUBSCRIPTION_ID``, ``AZURE_RESOURCE_GROUP``, and
``AZURE_OPENAI_ACCOUNT_NAME`` on the container app, so
``discover_models_via_arm()`` below is reachable in every deployment path
this repo ships -- it still degrades cleanly to
``static_fallback_models()`` for a bring-your-own-OpenAI deployment
(``deployAIFoundry=false`` in ``web.bicep``, or any environment where the
Foundry account genuinely isn't resolvable) or when the container app's
managed identity isn't granted the needed role. No new RBAC is required
for ARM discovery itself: the "Cognitive Services OpenAI User" role
already granted to the managed identity elsewhere in this repo's bicep
includes the ``Microsoft.CognitiveServices/*/read`` action ARM's
``Deployments_List`` operation needs. Until this module is actually
wired into a caller's request flow and observed against a live
environment, treat the static fallback as the proven path and ARM
discovery as implemented-and-tested-but-not-yet-field-verified.

Two paths, by design:

1. ``discover_models_via_arm(credential)`` -- calls the ARM Cognitive
   Services "list deployments" REST API
   (``GET .../accounts/{account}/deployments``) to get the live list of
   deployments actually provisioned in this environment, each carrying
   its real underlying model name (``properties.model.name``) separate
   from its deployment id. Follows ``nextLink`` for paged results (ARM's
   ``Deployments_List`` operation pages results; a single-page read
   would silently truncate the list on any account with enough
   deployments to page). Filters out deployments whose underlying model
   isn't a chat/completions model (e.g. ``text-embedding-3-small``,
   which ``ai-foundry.bicep`` also deploys) -- an embedding deployment
   is a real, "Succeeded" ARM deployment, so without this filter it
   would be offered as a selectable chat model, and could even become
   the default if the configured default name doesn't match any live
   deployment (reproduced during review). Returns ``None`` (NOT an
   empty list) when discovery couldn't be *attempted or completed*
   (missing env vars, credential/token failure, network error, non-2xx
   response, or a response whose top-level ``value`` isn't present/not a
   list -- e.g. an error body, or ``{}``). An empty list IS a
   meaningful, distinct result (a reachable account with
   zero *chat-capable* deployments) and must not be silently treated the
   same as "couldn't check" -- conflating the two would make a real
   zero-deployments account incorrectly fall back to the static list
   instead of correctly reporting "no models available".

2. ``static_fallback_models()`` -- derived from
   ``AZURE_OPENAI_AVAILABLE_MODELS`` (comma-separated list of live
   deployment names; set today by ``deploy-backend.sh`` at deploy time)
   when present, else from ``AZURE_OPENAI_DEPLOYMENT_NAME`` /
   ``AZURE_OPENAI_FAST_DEPLOYMENT`` alone -- the same env vars already
   used by ``fastapi_app.py``'s startup initialization, so the fallback
   never advertises a deployment name that doesn't match what the rest
   of the app is actually configured to call.

``get_models(credential)`` is the single entry point a caller (the
``/api/models`` endpoint) should use: it never raises. Any failure
during ARM discovery degrades to the static fallback -- but ONLY when
there is no previously-cached value at all (true cold start) -- rather
than breaking the endpoint; a client-facing model list must always
return *something* usable, even in a misconfigured or network-degraded
environment. A failed *refresh* of an already-cached value does NOT
regress to the static fallback: it keeps serving the last known good
(usually more accurate, ARM-sourced) list rather than discarding it for
a transient discovery hiccup -- see ``_refresh_models``. Results are
cached process-wide for ``_RESULT_CACHE_TTL_SECONDS`` -- without a
cache, N concurrent ``/api/models`` requests (the endpoint has no auth
requirement unless ``enableAuthentication``/the in-process Entra
middleware is turned on) would each trigger their own ARM round-trip
(or, in static-fallback mode, needlessly re-parse the same env vars
every time). The cache additionally single-flights the cold-start case
(no cached value yet -- an ``asyncio.Lock`` ensures only the first of N
concurrent cold callers actually performs discovery; the rest wait for
that result rather than each firing their own request) and serves a
stale cached value immediately once one exists, kicking off at most one
background refresh task rather than blocking the caller (or every
concurrent caller) on a fresh ARM round-trip for every cache-expiry
boundary.

Each returned model dict has the shape
``{"id": str, "modelName": str, "isAvailable": bool, "isDefault": bool,
"source": "arm" | "static"}`` -- the first four keys match the shape
``model_family.resolve_fallback_model_id`` and
``model_family.validate_and_resolve_model`` already expect (``id`` is
the deployment name used for routing/caching; ``modelName`` is the real
underlying model, used by ``model_family.reasoning_effort_for_deployment``
to pick the right ``reasoning_effort``/``temperature`` behavior).
``source`` lets a caller/UI distinguish a live ARM-verified entry from a
static placeholder -- a static entry's ``isAvailable: true`` is only an
assumption (this module never actually probes the deployment), whereas
an ``"arm"``-sourced entry's ``isAvailable`` reflects ARM's own
``provisioningState``. Note: a static entry does NOT get marked
unavailable on a 401/403/404/429 from ARM -- those failures mean
"couldn't check", which is exactly the case this module falls back for;
they say nothing about whether the configured deployment itself is
actually reachable.

NOTE for the eventual frontend wiring (no caller exists yet): the
current ``ModelSelector.tsx`` component's ``ModelOption`` interface
expects a display field named ``name`` (e.g. "GPT-5"), not
``modelName``. This module's ``modelName`` is the *real underlying
model name* (used for reasoning_effort/temperature routing), not a
human-friendly display label -- the two are different concepts that
happen to collide on name. Deliberately NOT resolved in this PR (no
caller exists yet, and guessing the UI's eventual display-name mapping
here would be premature); flagging so the follow-up PR that wires
``/api/models`` into the frontend doesn't assume this endpoint already
emits a ``name`` field.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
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

# Safety cap on pagination -- a real Cognitive Services account will
# never have anywhere near this many deployment pages; this exists only
# to guarantee termination against a pathological/malicious nextLink
# loop rather than to reflect any expected real-world page count.
_MAX_ARM_PAGES = 20

# Result cache TTL for get_models(). 30-60s balances "stays reasonably
# fresh after a new deployment goes live" against "doesn't make a fresh
# ARM round-trip (or repeated env var parsing) for every single
# concurrent /api/models call" -- the endpoint has no inherent rate
# limit of its own and can be reached unauthenticated when
# enableAuthentication is left at its default (false).
_RESULT_CACHE_TTL_SECONDS = 45.0

# Model-name substrings that indicate a non-chat-completions model
# (embeddings, audio, image/video generation, moderation, etc.) --
# checked against the real underlying model name (not the deployment
# id), case-insensitively. These deployments are real and can be
# "Succeeded" in ARM (e.g. ai-foundry.bicep also deploys
# text-embedding-3-small alongside the chat deployments), but must never
# be offered as a selectable chat model or become a validate_and_resolve_
# model() default -- sending a chat request to an embeddings deployment
# fails outright, and silently becoming "the default" when the
# configured default name is stale is worse than a chat model simply
# being unavailable.
#
# Deliberately broad/generic substrings ("realtime", "transcribe",
# "audio"), NOT "gpt-realtime"/"gpt-transcribe"/"gpt-audio" -- a
# "gpt-"-prefixed check misses real Azure OpenAI model names like
# "gpt-4o-realtime-preview" and "gpt-4o-mini-transcribe"/
# "gpt-4o-transcribe", which don't have "gpt-" immediately before the
# capability word. No current gpt-5.x/gpt-6.x/o-series chat/reasoning
# model name contains any of these substrings, so broadening doesn't
# risk excluding a real chat model.
#
# NOTE: ARM's deployment resource also exposes ``properties.capabilities``
# as a string map per the Cognitive Services REST spec, which could in
# principle serve as a positive "is this chat-capable" signal instead of
# (or alongside) this deny-list. Deliberately NOT implemented here --
# the actual key names/values in that map haven't been confirmed against
# a live account, and guessing at an unconfirmed schema would risk
# silently breaking discovery (e.g. treating every deployment as
# non-chat-capable if the expected key is simply named differently).
# Left as a documented possible improvement for whoever can verify it
# against a real deployment.
_NON_CHAT_MODEL_NAME_SUBSTRINGS = (
    "embedding",
    "whisper",
    "tts",
    "dall-e",
    "gpt-image",
    "realtime",
    "audio",
    "transcribe",
    "sora",
    "computer-use",
    "text-moderation",
)


def _is_chat_capable_model_name(model_name: str) -> bool:
    name_lc = (model_name or "").lower()
    return not any(substr in name_lc for substr in _NON_CHAT_MODEL_NAME_SUBSTRINGS)


def static_fallback_models() -> List[Dict[str, Any]]:
    """Static model list used when ARM discovery is unavailable or
    not configured.

    Prefers ``AZURE_OPENAI_AVAILABLE_MODELS`` (a comma-separated list of
    live deployment names -- set today by ``deploy-backend.sh`` via
    ``az cognitiveservices account deployment list`` at deploy time) when
    present, since that reflects what's *actually* deployed, including
    names this module's static defaults don't otherwise know about (e.g.
    ``gpt-4o``). Falls back further to just
    ``AZURE_OPENAI_DEPLOYMENT_NAME`` (primary, default) and
    ``AZURE_OPENAI_FAST_DEPLOYMENT`` (secondary) when
    ``AZURE_OPENAI_AVAILABLE_MODELS`` isn't set. Either way, this list is
    only ever a *name*, not a guarantee the deployment exists -- using
    the same env vars the rest of the app already depends on means it
    can never drift from what the app is actually configured to call.

    ``AZURE_OPENAI_AVAILABLE_MODELS`` is sourced from
    ``az cognitiveservices account deployment list`` with no model-type
    filter, so it can include non-chat deployment names (e.g. an
    embeddings deployment named ``text-embedding-3-small``, which
    ``ai-foundry.bicep`` also provisions) -- filtered out here via the
    same ``_is_chat_capable_model_name`` check ``discover_models_via_arm``
    uses, for the same reason (never offer an embeddings deployment as a
    selectable chat model, never let it become "the default").

    The configured-default comparison (``AZURE_OPENAI_DEPLOYMENT_NAME``
    against each discovered name) is case-insensitive -- Azure resource/
    deployment names aren't guaranteed to round-trip through every
    config surface (env var, bicep param, CLI arg) with identical casing
    preserved, and a case mismatch here must not silently produce a
    models list with no ``isDefault`` entry at all for an otherwise
    correctly-configured deployment.
    """
    primary = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    primary_lc = primary.lower()
    available_raw = os.getenv("AZURE_OPENAI_AVAILABLE_MODELS", "")
    available_names = [
        n.strip() for n in available_raw.split(",") if n.strip() and _is_chat_capable_model_name(n.strip())
    ]

    if available_names:
        models: List[Dict[str, Any]] = []
        default_assigned = False
        for name in available_names:
            is_default = name.lower() == primary_lc
            default_assigned = default_assigned or is_default
            models.append(
                {
                    "id": name,
                    "modelName": name,
                    "isAvailable": True,
                    "isDefault": is_default,
                    "source": "static",
                }
            )
        if models and not default_assigned:
            # Configured default isn't in the discovered list (stale
            # config) -- fall back to the first entry rather than
            # leaving every entry isDefault=False (same precedence
            # rationale as the ARM path's reassignment below).
            models[0]["isDefault"] = True
        return models

    fast = os.getenv("AZURE_OPENAI_FAST_DEPLOYMENT", "gpt-4o-mini")
    models = [
        {"id": primary, "modelName": primary, "isAvailable": True, "isDefault": True, "source": "static"},
    ]
    if fast and fast != primary:
        models.append(
            {"id": fast, "modelName": fast, "isAvailable": True, "isDefault": False, "source": "static"}
        )
    return models


def _parse_arm_deployments_page(payload: Dict[str, Any], default_deployment: str) -> List[Dict[str, Any]]:
    """Map a single page of an ARM ``deployments.list`` response body to
    this module's model dict shape, filtering out non-chat-capable
    models.

    A deployment is considered available unless ARM explicitly reports
    a non-"Succeeded" ``provisioningState`` (e.g. "Creating",
    "Deleting", "Failed") -- a deployment that's still provisioning
    must never be offered as a routable model, since a request to it
    would just fail immediately.

    ``default_deployment`` reassignment across pages is handled by the
    caller (``discover_models_via_arm``), not here -- this function only
    ever sees one page at a time and can't know whether a later page
    contains the actual configured default. The comparison against
    ``default_deployment`` is case-insensitive for the same reason as
    ``static_fallback_models()``'s equivalent check -- see that
    docstring.
    """
    default_deployment_lc = (default_deployment or "").lower()
    models: List[Dict[str, Any]] = []
    for item in payload.get("value", []) or []:
        name = item.get("name")
        if not name:
            continue
        props = item.get("properties") or {}
        model_info = props.get("model") or {}
        model_name = model_info.get("name") or name
        if not _is_chat_capable_model_name(model_name):
            continue
        provisioning_state = (props.get("provisioningState") or "").lower()
        is_available = provisioning_state in ("", "succeeded")
        models.append(
            {
                "id": name,
                "modelName": model_name,
                "isAvailable": is_available,
                "isDefault": name.lower() == default_deployment_lc,
                "source": "arm",
            }
        )
    return models


async def discover_models_via_arm(credential: Any) -> Optional[List[Dict[str, Any]]]:
    """Attempt live model discovery via the ARM Cognitive Services
    "list deployments" REST API, following pagination.

    Args:
        credential: An azure-identity credential object (e.g.
            ``DefaultAzureCredential``) with a ``get_token(scope)``
            method. Required -- pass ``None`` to skip discovery
            entirely (returns ``None`` immediately).

    Returns:
        The live, chat-capable deployments list, or ``None`` if
        discovery couldn't be attempted/completed (missing config, no
        credential, auth failure, network error, non-2xx response, or a
        response whose top-level ``value`` key is missing or isn't a
        list). See the module docstring for why ``None`` and ``[]`` are
        deliberately different outcomes.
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
    params: Optional[Dict[str, str]] = {"api-version": _ARM_DEPLOYMENTS_API_VERSION}

    arm_endpoint_parsed = httpx.URL(cloud_cfg.arm_endpoint)
    default_deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5")
    all_models: List[Dict[str, Any]] = []
    next_url: Optional[str] = url
    pages_fetched = 0

    try:
        async with httpx.AsyncClient(timeout=_ARM_REQUEST_TIMEOUT_SECONDS) as client:
            while next_url is not None:
                if pages_fetched >= _MAX_ARM_PAGES:
                    # Exceeded the pagination safety cap without ever
                    # seeing a null nextLink -- treat as "couldn't
                    # complete discovery" (None), NOT as "here is the
                    # partial list gathered so far". Returning a partial
                    # list here would silently omit real deployments
                    # (indistinguishable from an account that genuinely
                    # only has that many), and -- since this loop would
                    # otherwise just stop accumulating mid-stream -- could
                    # leave default-reassignment operating on an
                    # incomplete/misleading view of what's actually
                    # deployed.
                    logger.warning(
                        "[MODEL-DISCOVERY] ARM pagination exceeded %d pages without "
                        "reaching the end of the list -- aborting discovery (treating "
                        "as unavailable rather than returning a partial, inaccurate list)",
                        _MAX_ARM_PAGES,
                    )
                    return None

                # Validate nextLink's scheme+host before ever attaching
                # the bearer token to it. ARM's own response controls
                # this value -- if a compromised/misbehaving proxy, cache
                # poisoning, or a future ARM bug ever returned a nextLink
                # pointing somewhere else, blindly following it would
                # exfiltrate the token to that host. Only ever follow a
                # same-host, https nextLink; anything else aborts
                # discovery (None) rather than silently dropping just the
                # token header (which could look like a working-but-
                # authless request and mask the problem) or silently
                # ignoring the extra pages (which reintroduces the
                # truncation this pagination support exists to fix).
                next_url_parsed = httpx.URL(next_url)
                if next_url_parsed.scheme != "https" or next_url_parsed.host != arm_endpoint_parsed.host:
                    logger.warning(
                        "[MODEL-DISCOVERY] ARM nextLink failed scheme/host validation "
                        "(scheme=%r host=%r, expected https + %r) -- aborting discovery "
                        "rather than following it with the bearer token",
                        next_url_parsed.scheme, next_url_parsed.host, arm_endpoint_parsed.host,
                    )
                    return None

                response = await client.get(next_url, headers=headers, params=params)
                response.raise_for_status()
                payload = response.json()
                pages_fetched += 1

                if not isinstance(payload, dict) or not isinstance(payload.get("value"), list):
                    logger.warning(
                        "[MODEL-DISCOVERY] unexpected ARM response shape (missing/non-list 'value'): %r",
                        payload if not isinstance(payload, dict) else payload.get("value"),
                    )
                    return None

                all_models.extend(_parse_arm_deployments_page(payload, default_deployment))

                next_url = payload.get("nextLink") or None
                # Only the first request needs the api-version query
                # param appended manually -- nextLink is a complete,
                # already-parameterized URL per ARM's paging contract.
                params = None
    except Exception as exc:
        logger.warning("[MODEL-DISCOVERY] ARM deployments request failed: %s", exc)
        return None

    if all_models and not any(m["isDefault"] for m in all_models):
        # AZURE_OPENAI_DEPLOYMENT_NAME didn't match any live deployment
        # name across any page (e.g. stale config after a deployment
        # rename) -- mark the first *available* entry default instead of
        # leaving every entry isDefault=False, which would make
        # model_family.resolve_fallback_model_id()'s precedence silently
        # degrade to "first available" on every single call instead of
        # respecting the configured intent when it's still resolvable.
        for m in all_models:
            if m["isAvailable"]:
                m["isDefault"] = True
                break

    return all_models


_cached_models: Optional[List[Dict[str, Any]]] = None
_cache_expires_at: float = 0.0
# Guards the cold-start path only (no cached value exists yet): ensures
# that N concurrent callers arriving before the first discovery
# completes all share its result instead of each firing their own ARM
# request / re-deriving the static fallback. Not used on the warm path
# (cache populated, possibly stale) -- see get_models().
_cold_start_lock = asyncio.Lock()
# At most one in-flight background refresh task at a time, for the
# stale-cache path (see get_models()). Tracked so concurrent callers
# hitting an expired-but-present cache don't each schedule their own
# redundant refresh.
_refresh_task: Optional["asyncio.Task[List[Dict[str, Any]]]"] = None


async def _refresh_models(credential: Any) -> List[Dict[str, Any]]:
    """Perform discovery (or fall back to static) and update the
    process-wide cache. Shared by both the cold-start and
    background-refresh paths in ``get_models()``.

    A failed refresh (``discover_models_via_arm`` returns ``None`` --
    couldn't complete discovery this time) does NOT discard an already-
    cached good list in favor of the static fallback: a previously
    successful ARM result is more accurate than the static list (it
    reflects real deployment names/availability, not just configured
    env vars), so a transient ARM hiccup shouldn't make ``/api/models``
    regress to worse data for a full TTL window just because the most
    recent refresh attempt happened to fail. The static fallback is only
    ever used when there is no prior cached value at all (true cold
    start with no history to fall back on).
    """
    global _cached_models, _cache_expires_at
    try:
        live = await discover_models_via_arm(credential)
    except Exception as exc:  # pragma: no cover - defensive; discover_models_via_arm already catches its own errors
        logger.warning("[MODEL-DISCOVERY] unexpected error during ARM discovery: %s", exc)
        live = None

    if live is not None:
        result = live
    elif _cached_models is not None:
        # debug, not info/warning: in any environment where ARM discovery
        # isn't configured at all (e.g. a bring-your-own-OpenAI deployment
        # with no AZURE_SUBSCRIPTION_ID/AZURE_RESOURCE_GROUP/
        # AZURE_OPENAI_ACCOUNT_NAME -- a normal, supported configuration,
        # not a failure), discover_models_via_arm returns None on every
        # single refresh by design, so this branch would otherwise log at
        # a visible level on every TTL expiry forever in a perfectly
        # healthy deployment. discover_models_via_arm already logs its own
        # specific reason (missing config / token failure / network error
        # / bad response) at info/warning -- this message only adds
        # context about the caching decision made as a result, which is
        # only interesting when actively debugging the cache itself.
        logger.debug(
            "[MODEL-DISCOVERY] refresh failed -- keeping last known good "
            "models list instead of regressing to the static fallback"
        )
        result = _cached_models
    else:
        result = static_fallback_models()

    _cached_models = result
    _cache_expires_at = time.monotonic() + _RESULT_CACHE_TTL_SECONDS
    return result


async def get_models(credential: Any = None) -> List[Dict[str, Any]]:
    """Resolve the live models list: ARM discovery with a static
    fallback, cached process-wide for ``_RESULT_CACHE_TTL_SECONDS``.
    Never raises.

    Two distinct concurrency behaviors, by design:

    - Cold start (no cached value exists yet): single-flighted via
      ``_cold_start_lock``. Without this, N concurrent callers arriving
      before the first discovery completes would each independently
      call ``discover_models_via_arm``/hit ARM -- reproduced during
      review (20 concurrent cold-cache requests made 20 ARM calls).
      Every caller still *waits* for the first discovery to finish
      (this path has no cached value to serve in the meantime).
    - Warm-but-stale (a cached value exists, but its TTL has elapsed):
      the stale value is returned immediately without waiting, and at
      most one background refresh task is scheduled to repopulate the
      cache for subsequent callers -- avoids every caller paying a full
      ARM round-trip latency hit at each TTL boundary. NOTE this is NOT
      bounded to "at most one extra refresh cycle old": because a
      failed refresh keeps the last known good list rather than falling
      back to static (see ``_refresh_models``), if ARM discovery stays
      broken/unreachable indefinitely, the same stale list keeps being
      served indefinitely -- including a deployment that has since been
      deleted or renamed, which would incorrectly stay selectable via
      ``model_family.validate_and_resolve_model`` until ARM becomes
      reachable again. This is an accepted tradeoff (stale-but-plausible
      beats flapping to the static fallback on every transient ARM
      hiccup) but is NOT self-healing on its own within any particular
      bound -- there is currently no separate staleness ceiling that
      forces a fall-through to the static list after N consecutive
      failed refreshes. Flagged as a possible follow-up rather than
      implemented here, since picking a sensible N requires judgment
      about how long a real ARM outage should be tolerated before
      preferring a known-safe static list over an increasingly-stale
      live one -- a tradeoff this PR's reviewer should weigh in on
      rather than have silently decided for them.

    Args:
        credential: An azure-identity credential to use for ARM
            discovery, or ``None`` to go straight to the static
            fallback (e.g. when managed identity isn't configured in
            this environment).
    """
    global _refresh_task

    now = time.monotonic()
    if _cached_models is not None:
        if now < _cache_expires_at:
            return _cached_models
        # Stale but present -- serve it now, refresh in the background.
        # No `await` between the done-check and the reassignment below,
        # so this can't race with another concurrent call on the same
        # event loop (Python coroutines only yield at an `await`).
        if _refresh_task is None or _refresh_task.done():
            _refresh_task = asyncio.ensure_future(_refresh_models(credential))
        return _cached_models

    # Cold start: no cached value at all yet. Single-flight via the
    # lock -- the first caller performs discovery; any callers already
    # waiting on the lock re-check the cache once they acquire it (it
    # may have just been populated by whoever got there first) before
    # ever considering a discovery call of their own.
    async with _cold_start_lock:
        now = time.monotonic()
        if _cached_models is not None and now < _cache_expires_at:
            return _cached_models
        return await _refresh_models(credential)


def _reset_cache_for_testing() -> None:
    """Clear the process-wide ``get_models`` cache (and any in-flight
    background refresh tracking).

    Test-only: each ``get_models`` test needs a clean cache state since
    the cache is deliberately module-global (not per-request) in
    production. Not used by any non-test code.
    """
    global _cached_models, _cache_expires_at, _refresh_task
    _cached_models = None
    _cache_expires_at = 0.0
    _refresh_task = None


_arm_credential_cache: Any = None
_arm_credential_init_attempted = False


def get_cached_arm_credential() -> Any:
    """Lazily create and cache a single ``DefaultAzureCredential`` for
    ARM-based model discovery, returning ``None`` when managed identity
    isn't configured or credential creation fails.

    Constructing ``DefaultAzureCredential()`` probes several auth
    sources in sequence and isn't free -- creating a fresh one on every
    ``/api/models`` request would redo that probing on every call.
    Cached at module scope instead, mirroring the one-time credential
    setup already done in ``fastapi_app.py``'s ``startup_event()`` for
    the Azure OpenAI client. Only attempted once (even on failure) -- a
    credential that failed to initialize once (e.g. no managed identity
    available in this environment) isn't going to succeed on a retry
    within the same process, so there's no point re-attempting
    construction on every request.

    Lives here (not in fastapi_app.py) specifically so it's
    unit-testable without importing fastapi_app.py, which pulls in a
    large dependency graph not installable in every test environment.
    """
    global _arm_credential_cache, _arm_credential_init_attempted
    if _arm_credential_init_attempted:
        return _arm_credential_cache
    _arm_credential_init_attempted = True

    if os.getenv("USE_MANAGED_IDENTITY", "false").lower() != "true":
        return None
    try:
        from azure.identity import DefaultAzureCredential
        _arm_credential_cache = DefaultAzureCredential()
    except Exception as exc:
        logger.warning("[MODEL-DISCOVERY] failed to create ARM credential: %s", exc)
        _arm_credential_cache = None
    return _arm_credential_cache


def _reset_credential_cache_for_testing() -> None:
    """Clear the process-wide ARM credential cache. Test-only."""
    global _arm_credential_cache, _arm_credential_init_attempted
    _arm_credential_cache = None
    _arm_credential_init_attempted = False
