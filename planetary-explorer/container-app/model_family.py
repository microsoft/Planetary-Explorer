"""Shared helper for mapping a model/deployment name to the correct
``reasoning_effort`` kwarg, for identifying reasoning-family models (so
callers know NOT to send ``temperature`` to them), and for validating a
client-supplied model id against a live models list.

This module is self-contained and not yet wired into any caller --
intended as the shared foundation for follow-up work that will add live
model discovery and fix a per-model agent concurrency issue. Written as
its own module from the start, rather than copy-pasted per call site, so
this logic only ever needs to be reviewed/fixed in one place. Also makes
it independently unit-testable without needing to mock any Azure client
or import fastapi_app (which has heavy module-level Azure client
initialization side effects).

Two separate questions, two separate functions -- do not conflate them:

1. "Is this a reasoning model at all?" -- ``is_reasoning_family()``. This
   must be broad: per Microsoft Learn
   (learn.microsoft.com/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure),
   the entire gpt-5.x family (gpt-5, gpt-5-mini, gpt-5-nano, gpt-5-pro,
   gpt-5-codex, gpt-5.1, gpt-5.1-codex, gpt-5.2, gpt-5.2-codex, gpt-5.3-
   codex, gpt-5.4(-mini/-nano/-pro), gpt-5.5, gpt-5.6-*, and GPT-6
   variants) lists "Reasoning" as a capability -- EXCEPT the "*-chat"
   variants, which are historical/retired and (per Learn's own
   capability tables, checked per-model, NOT a uniform rule) mostly
   non-reasoning. The one confirmed exception is ``gpt-5.1-chat``, whose
   capability row explicitly lists "Reasoning" unlike ``gpt-5-chat``,
   ``gpt-5.2-chat``, and ``gpt-5.3-chat`` (none of which list it) -- see
   ``_REASONING_CHAT_EXCEPTION_RE`` below. An exact allowlist here is
   actively wrong -- it silently misclassifies every newer/variant
   reasoning model (gpt-5.1, gpt-5-pro, gpt-5-codex, etc.) as
   non-reasoning. Per Microsoft Learn's "Azure OpenAI reasoning models"
   doc, reasoning models (other than GPT-6 Astra, per that doc's own
   explicit wording) reject ``temperature``/``top_p``/etc. outright --
   so misclassifying a reasoning model as non-reasoning doesn't just
   pick the wrong value, it sends a parameter the model rejects
   entirely.

   ``gpt-chat-latest`` is a separate special case: Learn confirms it has
   "Reasoning" but uses "a fixed, nonzero reasoning level" that can't be
   configured via ``reasoning_effort``. It doesn't match the gpt-5/gpt-6
   prefix or the o-series prefix, so it needs its own explicit check --
   see below.

2. "What ``reasoning_effort`` string is verified-safe to send?" --
   ``reasoning_effort_for_model()``. This is intentionally narrow (an
   allowlist, not a prefix match): Learn confirms "minimal" works for
   the base gpt-5/gpt-5-mini/gpt-5-nano models, but newer variants
   (gpt-5.1, gpt-5-pro, etc.) have NOT been individually verified here
   to accept the same value (gpt-5.1 in particular defaults
   ``reasoning_effort`` to "none", per Learn). Returning ``None`` from
   this function does NOT mean "not a reasoning model, safe to use
   temperature" -- callers MUST check ``is_reasoning_family()``
   separately before ever falling back to ``temperature``, and should
   omit BOTH kwargs for a reasoning-family model this function doesn't
   have a verified effort value for, rather than guessing either one.
   ``o1-mini`` is a confirmed carve-out here: Learn explicitly states
   "o1-mini doesn't support reasoning_effort", so it returns ``None``
   despite matching the o-series prefix (it's still reasoning-family,
   per ``is_reasoning_family()`` -- just with no effort param to send).

o-series (o1/o3/o4) models (other than o1-mini) only accept
"low"/"medium"/"high" for reasoning_effort and reject "minimal" with an
HTTP 400 -- sending the same value to both the gpt-5 and o-series
families was the original bug this module exists to prevent.

Deployment name vs. real model name: a deployment can be named anything
(e.g. "analyst", "chat-prod") regardless of which underlying model backs
it. Matching on the *deployment* name is only a heuristic fallback for
when the real model name isn't available (e.g. static-fallback mode with
no ARM access). Both ``reasoning_effort_for_model()`` and
``is_reasoning_family()`` are the deployment-name-only heuristics;
``reasoning_effort_for_deployment()`` and
``is_reasoning_family_for_deployment()`` are the preferred entry points
that use the real ARM-reported model name when available -- always
prefer those when a model name is available, since a deployment named
e.g. "analyst" backed by "gpt-5.1" would otherwise be invisible to the
heuristic (neither function has any way to know it's reasoning-family
from the deployment name "analyst" alone).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

# Only these exact base gpt-5-family model names are confirmed (via
# Microsoft Learn) to accept reasoning_effort="minimal". Deliberately an
# allowlist of verified names, not a general "gpt-5"-prefix match --
# other gpt-5.x variants (gpt-5.1, gpt-5-pro, gpt-5-codex, etc.) are
# real reasoning models too (see is_reasoning_family below) but their
# accepted reasoning_effort values haven't been individually verified
# here, so this function intentionally returns None for them rather than
# guessing "minimal" is safe.
_GPT5_VERIFIED_MINIMAL_MODELS = {"gpt-5", "gpt-5-mini", "gpt-5-nano"}

# o-series names that are confirmed reasoning-family but do NOT accept
# reasoning_effort at all -- per Microsoft Learn: "o1-mini doesn't
# support reasoning_effort." Checked as an exact name, not a prefix,
# since "o1-mini-finetuned" or similar isn't a real/confirmed name.
_O_SERIES_NO_REASONING_EFFORT = {"o1-mini"}

# Matches "<anything>-chat", "<anything>-chat-latest", and dated
# snapshots like "<anything>-chat-2025-08-07" -- covers gpt-5-chat,
# gpt-5.1-chat, gpt-5.2-chat, gpt-5.3-chat, and their "-latest"/dated
# variants, anchored to the end of the string so it does NOT match e.g.
# "gpt-5-chat-prod". Only ever consulted from within the gpt-5-prefix
# branch below -- an o-series name like "o3-chat" (if it existed) would
# never reach this check, avoiding any ambiguity about whether the
# exclusion is meant to apply there too.
_CHAT_VARIANT_RE = re.compile(r"-chat(-latest|-\d{4}-\d{2}-\d{2})?$")

# Exception to the chat-variant exclusion: per Microsoft Learn,
# "gpt-5.1-chat"'s capability row explicitly lists "Reasoning", unlike
# "gpt-5-chat"/"gpt-5.2-chat"/"gpt-5.3-chat" (none of which list it) --
# this is NOT a uniform "all *-chat variants are non-reasoning" rule,
# each name was checked individually against Learn's own tables.
_REASONING_CHAT_EXCEPTION_RE = re.compile(r"^gpt-5\.1-chat(-latest|-\d{4}-\d{2}-\d{2})?$")


def _is_non_reasoning_chat_variant(name_lc: str) -> bool:
    if _REASONING_CHAT_EXCEPTION_RE.match(name_lc):
        return False
    return bool(_CHAT_VARIANT_RE.search(name_lc))


def _normalize(model: Optional[str]) -> str:
    # Guards against non-string input (e.g. a client sending a number,
    # list, or dict for a model field that eventually reaches here) --
    # `(5 or "").lower()` raises AttributeError since `5` is truthy and
    # has no `.lower()`. Treat anything that isn't a string as "no model
    # name available" rather than crashing.
    if not isinstance(model, str):
        return ""
    return model.lower()


def is_reasoning_family(model: Optional[str]) -> bool:
    """True if ``model`` is any gpt-5.x-family reasoning model (gpt-5,
    gpt-5-mini, gpt-5-nano, gpt-5-pro, gpt-5-codex, gpt-5.1, gpt-5.2,
    gpt-5.4, gpt-5.5, gpt-5.6-*, GPT-6 variants, etc. -- broad prefix
    match, EXCLUDING the confirmed non-reasoning "*-chat" variants but
    INCLUDING the "gpt-5.1-chat" exception -- see module docstring), an
    o-series model (o1*/o3*/o4*, including o1-mini even though it
    doesn't accept reasoning_effort), or ``gpt-chat-latest`` (confirmed
    "Reasoning" with a fixed, non-configurable effort level).

    Callers MUST use this -- not ``reasoning_effort_for_model() is not
    None`` -- to decide whether sending ``temperature`` is safe. Per
    Microsoft Learn, reasoning models (other than GPT-6 Astra) reject
    ``temperature`` outright, regardless of whether this module has a
    verified ``reasoning_effort`` value for the specific variant.

    Accepts non-string input safely (returns False) -- see
    ``validate_and_resolve_model`` for why untrusted input must never be
    assumed to already be a string.
    """
    model_lc = _normalize(model)
    if not model_lc:
        return False
    if model_lc == "gpt-chat-latest":
        return True
    if model_lc.startswith("gpt-5") or model_lc.startswith("gpt-6"):
        return not _is_non_reasoning_chat_variant(model_lc)
    return model_lc.startswith(("o1", "o3", "o4"))


def is_reasoning_family_for_deployment(
    deployment_id: Optional[str], model_name: Optional[str] = None
) -> bool:
    """Preferred entry point for ``is_reasoning_family``: resolve using
    the real ARM-reported model name when available, falling back to
    the deployment-name heuristic otherwise.

    Without this, a deployment named e.g. "analyst" backed by the real
    model "gpt-5.1" would be invisible to ``is_reasoning_family()`` if a
    caller only had the deployment id on hand -- "analyst" matches no
    prefix, so it would incorrectly fall through to False and a caller
    might send ``temperature`` to a model that rejects it.
    """
    return is_reasoning_family(model_name or deployment_id)


def reasoning_effort_for_model(model: Optional[str]) -> Optional[str]:
    """Return a verified-safe ``reasoning_effort`` value for ``model``
    (a deployment name OR a real model name -- this function has no way
    to distinguish the two, which is exactly why it's a heuristic, not
    the preferred entry point), or ``None`` if either (a) the model isn't
    a reasoning model at all, (b) it IS a reasoning model but this
    module doesn't have an individually-verified effort value for it
    (e.g. gpt-5.1, gpt-5-pro), or (c) it's a reasoning model confirmed to
    not accept the parameter at all (o1-mini, gpt-chat-latest).

    These ``None`` cases are NOT the same thing -- see the module
    docstring. Callers must check ``is_reasoning_family()`` separately
    before deciding whether ``temperature`` is safe to send instead.

    Accepts non-string input safely (returns None) -- see
    ``validate_and_resolve_model`` for why untrusted input must never be
    assumed to already be a string.

    Prefer ``reasoning_effort_for_deployment()`` when a real ARM-reported
    model name is available.
    """
    model_lc = _normalize(model)
    if model_lc == "gpt-chat-latest":
        # Confirmed reasoning (is_reasoning_family is True), but Learn
        # states it "uses a fixed, nonzero reasoning level... you can't
        # configure this level with the reasoning_effort parameter."
        return None
    if model_lc.startswith("gpt-5"):
        if model_lc in _GPT5_VERIFIED_MINIMAL_MODELS:
            return "minimal"
        # Deliberately NOT re-checking _is_non_reasoning_chat_variant
        # here -- none of the *-chat names (including the gpt-5.1-chat
        # exception) are in the verified-minimal allowlist above, so
        # they already fall through to None either way. Re-checking
        # would be dead code.
        return None
    if model_lc in _O_SERIES_NO_REASONING_EFFORT:
        return None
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
        deployment_id: The Azure OpenAI deployment name (what a model
            selector would send, and what's used for routing/caching).
        model_name: The real underlying model name from ARM (e.g.
            ``properties.model.name``), if resolved by the caller. When
            ``None`` or empty (static-fallback mode, or the caller
            couldn't resolve it), degrades to matching on
            ``deployment_id`` instead -- a deployment literally named
            "gpt-5" still gets capped correctly even with no ARM access.
    """
    return reasoning_effort_for_model(model_name or deployment_id)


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
    -- it originates from a raw JSON request body (``req_body.get('model')``
    in ``fastapi_app.py``'s ``/api/query`` handler, as of the PR that wired
    this in), so it can be any JSON type a client sends: a string, None, a
    number, a list, a dict, etc. A naive
    ``selected_model not in {m["id"]: m for m in models}`` dict-membership
    check raises ``TypeError: unhashable type`` if given a list or dict
    for "model" -- a real, client-reachable crash were this ever wired
    into a request handler without this guard. Guarded against here by
    treating anything that isn't a non-empty string as automatically
    invalid, coerced to the fallback path, rather than ever attempting a
    dict lookup with it.

    Returns:
        A ``(resolved_model_id, resolved_model_name)`` tuple. The caller
        is responsible for writing both values back into the shared
        request body (and/or exposing them to the client, e.g. via
        response headers) so every downstream consumer -- and the client
        itself -- sees the validated/resolved values rather than the
        raw, unvalidated one. ``fastapi_app.py``'s ``/api/query`` handler
        does both: it overwrites ``req_body['model']``/``req_body['model_name']``
        and sets ``X-Resolved-Model``/``X-Resolved-Model-Name`` response
        headers.
    """
    valid_models = [m for m in models if m.get("isAvailable", True)]
    valid_by_id = {m["id"]: m for m in valid_models}

    is_valid_candidate = isinstance(selected_model, str) and selected_model in valid_by_id
    if not is_valid_candidate:
        selected_model = resolve_fallback_model_id(valid_models, hard_default=hard_default)

    resolved_entry = valid_by_id.get(selected_model)
    model_name = (resolved_entry or {}).get("modelName")
    return selected_model, model_name
