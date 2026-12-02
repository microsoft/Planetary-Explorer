"""Shared helper for mapping a model/deployment name to the correct
``reasoning_effort`` (or ``temperature``) kwargs, and for validating a
client-supplied model id against a live models list.

This module is self-contained and not yet wired into any caller --
intended as the shared foundation for follow-up work that will add live
model discovery and fix a per-model agent concurrency issue. Written as
its own module from the start, rather than copy-pasted per call site, so
this logic only ever needs to be reviewed/fixed in one place. Also makes
it independently unit-testable without needing to mock any Azure client
or import fastapi_app (which has heavy module-level Azure client
initialization side effects).

Per-family effort value: the base gpt-5-family REASONING models (gpt-5,
gpt-5-mini, gpt-5-nano) accept "minimal" (and higher); o-series
(o1/o3/o4) models only accept "low"/"medium"/"high" and reject "minimal"
with an HTTP 400 -- sending the same value to both families is a real
bug. Only these exact base names are treated as "minimal"-eligible --
NOT every name that happens to start with "gpt-5" (see below).

IMPORTANT: "gpt-5-chat" (and dated/latest variants, e.g.
"gpt-5-chat-latest", "gpt-5-chat-2025-08-07") is a distinct,
non-reasoning model -- per Microsoft Learn
(learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure),
it does NOT list "Reasoning" as a capability and rejects
``reasoning_effort``, unlike "gpt-5"/"gpt-5-mini"/"gpt-5-nano" which are
reasoning models. A naive ``startswith("gpt-5")`` prefix match would
incorrectly classify "gpt-5-chat" as a reasoning model -- excluded
explicitly below via an exact allowlist, not a prefix match, since other
not-yet-released or hypothetical "gpt-5.x" names are unverified and
should not be assumed to behave like the base models.

Deployment name vs. real model name: a deployment can be named anything
(e.g. "analyst", "chat-prod") regardless of which underlying model backs
it. Matching on the *deployment* name is only a heuristic fallback for
when the real model name isn't available (e.g. static-fallback mode with
no ARM access). ``reasoning_effort_for_model()`` is the deployment-name-
only heuristic; ``reasoning_effort_for_deployment()`` is the preferred
entry point that uses the real ARM-reported model name when available.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# Only these exact base gpt-5-family model names are confirmed reasoning
# models that accept reasoning_effort="minimal". Deliberately an
# allowlist of verified names, not a "gpt-5"-prefix match -- other
# "gpt-5.x" names are unverified and must not be assumed to behave the
# same way (and "gpt-5-chat" variants are confirmed NOT to, see below).
_GPT5_REASONING_MODELS = {"gpt-5", "gpt-5-mini", "gpt-5-nano"}

# Matches "gpt-5-chat", "gpt-5-chat-latest", and dated snapshots like
# "gpt-5-chat-2025-08-07", but NOT "gpt-5-chat-prod" or "o3-chat-demo" --
# anchored to the end of the string, with only "-latest" or a
# "-YYYY-MM-DD" date suffix allowed after "-chat".
_NON_REASONING_CHAT_VARIANT_RE = re.compile(r"-chat(-latest|-\d{4}-\d{2}-\d{2})?$")


def _is_non_reasoning_chat_variant(name_lc: str) -> bool:
    return bool(_NON_REASONING_CHAT_VARIANT_RE.search(name_lc))


def reasoning_effort_for_model(model: Optional[str]) -> Optional[str]:
    """Return the ``reasoning_effort`` value for ``model`` (a deployment
    name OR a real model name -- this function has no way to distinguish
    the two, which is exactly why it's a heuristic, not the preferred
    entry point), or ``None`` if the model family doesn't support/need the
    parameter (callers should use ``temperature`` instead in that case).

    Prefer ``reasoning_effort_for_deployment()`` when a real ARM-reported
    model name is available.
    """
    model_lc = (model or "").lower()
    if _is_non_reasoning_chat_variant(model_lc):
        return None
    if model_lc in _GPT5_REASONING_MODELS:
        return "minimal"
    if model_lc.startswith(("o1", "o3", "o4")):
        return "low"
    return None


def reasoning_effort_for_deployment(
    deployment_id: Optional[str], model_name: Optional[str] = None
) -> Optional[str]:
    """Preferred entry point: resolve ``reasoning_effort`` using the real
    ARM-reported model name when available, falling back to the
    deployment-name heuristic otherwise.

    Args:
        deployment_id: The Azure OpenAI deployment name (what the frontend
            model selector sends, and what's used for routing/caching).
        model_name: The real underlying model name from ARM (e.g.
            ``properties.model.name``), if resolved by the caller. When
            ``None`` or empty (static-fallback mode, or the caller
            couldn't resolve it), degrades to matching on
            ``deployment_id`` instead -- a deployment literally named
            "gpt-5" still gets capped correctly even with no ARM access.
    """
    return reasoning_effort_for_model(model_name or deployment_id)


def is_reasoning_family(model: Optional[str]) -> bool:
    """True if ``model`` is a reasoning-family model (the base gpt-5/
    gpt-5-mini/gpt-5-nano names, or o1*/o3*/o4*, excluding non-reasoning
    "-chat" variants) that accepts ``reasoning_effort`` instead of
    ``temperature``.
    """
    return reasoning_effort_for_model(model) is not None


def resolve_fallback_model_id(
    models: List[Dict[str, Any]], *, hard_default: str = "gpt-4o-mini"
) -> str:
    """Pick the model id to rewrite an invalid/missing selection to.

    Precedence: whichever entry is marked isDefault=True AND isAvailable
    (the intent is that both an ARM discovery path and a static fallback
    list would always set exactly one isDefault), else the first
    *available* entry in the list, else ``hard_default`` if no entry is
    available. A deployment that's still provisioning (isAvailable=False)
    must never be returned as a fallback, since routing a request to it
    would just fail immediately.

    Intended to be the SINGLE fallback-precedence rule used everywhere a
    model needs validating (both a "happy path" and any exception-
    handling path) -- there must never be two divergent rules.
    """
    available = [m for m in models if m.get("isAvailable", True)]
    default_entry = next((m for m in available if m.get("isDefault")), None)
    if default_entry is not None:
        return default_entry["id"]
    if available:
        return available[0]["id"]
    return hard_default


def validate_and_resolve_model(
    selected_model: Any, models: List[Dict[str, Any]], *, hard_default: str = "gpt-4o-mini"
) -> "tuple[str, Optional[str]]":
    """Validate a client-supplied deployment id against a live models list
    and resolve its real model name, in one place.

    ``selected_model`` is intentionally typed ``Any``, not ``Optional[str]``
    -- it's expected to originate from a raw JSON request body in a
    future caller (e.g. ``req_body.get('model')`` in a FastAPI handler),
    so it can be any JSON type a client sends: a string, None, a number,
    a list, a dict, etc. A naive
    ``selected_model not in {m["id"]: m for m in models}`` dict-membership
    check raises ``TypeError: unhashable type`` if given a list or dict
    for "model" -- a real, client-reachable crash were this ever wired
    into a request handler without this guard. Guarded against here by
    treating anything that isn't a non-empty string as automatically
    invalid, coerced to the fallback path, rather than ever attempting a
    dict lookup with it.

    Returns:
        A ``(resolved_model_id, resolved_model_name)`` tuple. A future
        caller wiring this into a request handler is responsible for
        writing both values back into the shared request body so every
        downstream consumer sees the validated/resolved values.
    """
    valid_models = [m for m in models if m.get("isAvailable", True)]
    valid_by_id = {m["id"]: m for m in valid_models}

    is_valid_candidate = isinstance(selected_model, str) and selected_model in valid_by_id
    if not is_valid_candidate:
        selected_model = resolve_fallback_model_id(valid_models, hard_default=hard_default)

    resolved_entry = valid_by_id.get(selected_model)
    model_name = (resolved_entry or {}).get("modelName")
    return selected_model, model_name
