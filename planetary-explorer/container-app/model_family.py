"""Shared helper for mapping a model/deployment name to the correct
``reasoning_effort`` (or ``temperature``) kwargs, and for validating a
client-supplied model id against a live models list.

Extracted so this logic lives in exactly one place instead of being
copy-pasted across analyst_agent.py, contextual_agent.py,
clarifier_agent.py, and semantic_translator.py. Centralizing it also
makes the logic independently unit-testable without needing to mock any
Azure client or import fastapi_app (which has heavy module-level Azure
client initialization side effects).

Per-family effort value: gpt-5-family REASONING models accept "minimal"
(and higher); o-series (o1/o3/o4) models only accept "low"/"medium"/
"high" and reject "minimal" with an HTTP 400 -- sending the same value to
both families is a real bug.

IMPORTANT: "gpt-5-chat" (and other "*-chat" variants, e.g.
"gpt-5.5-chat", "gpt-chat-latest") is a distinct, non-reasoning model --
per Microsoft Learn
(learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure),
it does NOT list "Reasoning" as a capability and rejects
``reasoning_effort``, unlike "gpt-5"/"gpt-5-mini"/"gpt-5-nano" which are
reasoning models. A naive ``startswith("gpt-5")`` prefix match would
incorrectly classify "gpt-5-chat" as a reasoning model -- excluded
explicitly below.

Deployment name vs. real model name: a deployment can be named anything
(e.g. "analyst", "chat-prod") regardless of which underlying model backs
it. Matching on the *deployment* name is only a heuristic fallback for
when the real model name isn't available (e.g. static-fallback mode with
no ARM access). ``reasoning_effort_for_model()`` is the deployment-name-
only heuristic; ``reasoning_effort_for_deployment()`` is the preferred
entry point that uses the real ARM-reported model name when available.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

# Non-reasoning chat-completion variants that would otherwise match the
# "gpt-5"/"o1"/"o3"/"o4" prefix checks below but must NOT receive
# reasoning_effort (confirmed via Microsoft Learn docs).
_NON_REASONING_CHAT_SUFFIXES = ("-chat", "-chat-latest")


def _is_non_reasoning_chat_variant(name_lc: str) -> bool:
    return any(
        name_lc.endswith(suffix) or f"{suffix}-" in name_lc
        for suffix in _NON_REASONING_CHAT_SUFFIXES
    )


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
    if model_lc.startswith("gpt-5"):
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
    """True if ``model`` is a reasoning-family model (gpt-5*/o1*/o3*/o4*,
    excluding non-reasoning "*-chat" variants) that accepts
    ``reasoning_effort`` instead of ``temperature``.
    """
    return reasoning_effort_for_model(model) is not None


def resolve_fallback_model_id(
    models: List[Dict[str, Any]], *, hard_default: str = "gpt-4o-mini"
) -> str:
    """Pick the model id to rewrite an invalid/missing selection to.

    Precedence: whichever entry is marked isDefault=True AND isAvailable
    (both the ARM discovery path and the static fallback list always set
    exactly one isDefault), else the first *available* entry in the list,
    else ``hard_default`` if no entry is available. A deployment that's
    still provisioning (isAvailable=False) must never be returned as a
    fallback, since routing a request to it would just fail immediately.

    This is also the SINGLE fallback-precedence rule used everywhere a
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
    -- it originates from a raw JSON request body (``req_body.get('model')``
    in fastapi_app.py's /api/query), so it can be any JSON type a client
    sends: a string, None, a number, a list, a dict, etc. A naive
    ``selected_model not in {m["id"]: m for m in models}`` dict-membership
    check raises ``TypeError: unhashable type`` if the client sends a list
    or dict for "model" -- a real, client-reachable crash. Guard against
    that here by treating anything that isn't a non-empty string as
    automatically invalid, coerced to the fallback path, rather than ever
    attempting a dict lookup with it.

    Returns:
        A ``(resolved_model_id, resolved_model_name)`` tuple. The caller
        is responsible for writing both values back into the shared
        request body so every downstream consumer sees the validated/
        resolved values.
    """
    valid_models = [m for m in models if m.get("isAvailable", True)]
    valid_by_id = {m["id"]: m for m in valid_models}

    is_valid_candidate = isinstance(selected_model, str) and selected_model in valid_by_id
    if not is_valid_candidate:
        selected_model = resolve_fallback_model_id(valid_models, hard_default=hard_default)

    resolved_entry = valid_by_id.get(selected_model)
    model_name = (resolved_entry or {}).get("modelName")
    return selected_model, model_name
