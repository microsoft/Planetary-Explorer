"""
Clarifier Agent — single-step LLM agent that returns a ClarifierDecision.

Pattern mirrors PostgresSQL-GraphRAG's QueryRouteDetector:
  1. A prompt template (in `prompts/clarifier_prompt.py`)
  2. A Pydantic structured-output schema (`ClarifierDecision`)
  3. One LLM call via Azure OpenAI

The work itself is wrapped in an `agent_framework.Executor` so this agent
can later be composed into a larger WorkflowBuilder graph alongside the
RouterAgent. For now it's invoked directly through `ClarifierAgent.decide()`
which is what `fastapi_app.py` calls per request.

If `agent_framework` is unavailable (e.g. during local dev with stripped
requirements), the agent falls back to calling the LLM directly without
the executor wrapper — same prompt, same schema, same outputs.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Optional

from openai import AsyncAzureOpenAI
from azure.identity import DefaultAzureCredential, get_bearer_token_provider

from prompts.clarifier_prompt import (
    CLARIFIER_SYSTEM_PROMPT,
    CLARIFIER_USER_PROMPT_TEMPLATE,
)

from .clarifier_models import ClarifierDecision, ClarifierInput

logger = logging.getLogger(__name__)


# ============================================================================
# JSON SCHEMA (mirrors ClarifierDecision Pydantic model)
# ============================================================================

CLARIFIER_DECISION_SCHEMA = {
    "name": "clarifier_decision",
    "strict": True,
    "schema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["passthrough", "clarify"],
            },
            "target_route": {
                "type": ["string", "null"],
                "enum": [
                    "navigate_to", "stac_search", "vision_analysis",
                    "contextual", "hybrid", None,
                ],
            },
            "analyzer_kind": {
                "type": ["string", "null"],
                "enum": ["text", "vision", "both", None],
            },
            "analyzer": {
                "type": ["string", "null"],
                "enum": [
                    "contextual", "graph_rag",
                    "vision", "raster_sampling", "terrain", "mobility",
                    "extreme_weather", "netcdf_computation", "building_damage",
                    "comparison", None,
                ],
            },
            "missing_slot": {
                "type": ["string", "null"],
                "enum": [
                    "intent", "location", "collection", "has_imagery",
                    "question", "analyzer_kind", "analysis_target",
                    "time_range", None,
                ],
            },
            "user_response": {"type": "string"},
            "options": {
                "type": "array",
                "items": {"type": "string"},
            },
            "reasoning": {"type": "string"},
        },
        "required": [
            "action", "target_route", "analyzer_kind", "analyzer",
            "missing_slot", "user_response", "options", "reasoning",
        ],
        "additionalProperties": False,
    },
}


# ============================================================================
# AGENT
# ============================================================================

class ClarifierAgent:
    """
    Layer-0 conversational router. Decides whether to PASSTHROUGH a
    request to the downstream router or to CLARIFY with the user.

    All behavior is defined by the prompt in `prompts/clarifier_prompt.py`
    plus the `ClarifierDecision` schema. No hard-coded word lists.
    """

    def __init__(
        self,
        *,
        deployment: Optional[str] = None,
        endpoint: Optional[str] = None,
        api_version: str = "2024-12-01-preview",
    ):
        self.deployment = deployment or os.getenv(
            "AZURE_OPENAI_CLARIFIER_DEPLOYMENT",
            os.getenv("AZURE_OPENAI_DEPLOYMENT_NAME", "gpt-5"),
        )
        # NOTE: ClarifierAgent talks to AzureOpenAI's plain chat-completions
        # API (not the Agent Service), so it must use the Cognitive
        # Services endpoint/token audience, not AZURE_AI_PROJECT_ENDPOINT
        # (an ai.azure.com Agent Service project endpoint used elsewhere,
        # e.g. by AnalystAgent). Using the project endpoint here caused a
        # silent 401 "audience is incorrect (https://ai.azure.com)" on
        # every greeting/identity short-circuit -- the code fell back to
        # a static passthrough on error, which masked the failure.
        self.endpoint = endpoint or os.getenv("AZURE_OPENAI_ENDPOINT")
        if not self.endpoint:
            # Compatibility fallback for deployments that only set
            # AZURE_OPENAI_ACCOUNT_NAME (the Cognitive Services account
            # name used elsewhere for ARM discovery, see
            # fastapi_app._compute_available_models) instead of the full
            # AZURE_OPENAI_ENDPOINT URL. Deliberately does NOT fall back to
            # AZURE_AI_PROJECT_ENDPOINT -- that's an ai.azure.com Agent
            # Service project endpoint with a different token audience and
            # reintroduces the silent 401 this fix exists to prevent
            # (PR #41 review finding: dropping that fallback entirely is a
            # breaking change for environments that only set the project
            # endpoint, so this gives them a correct-audience alternative
            # instead of just raising).
            _account_name = os.getenv("AZURE_OPENAI_ACCOUNT_NAME")
            if _account_name:
                self.endpoint = f"https://{_account_name}.cognitiveservices.azure.com/"
        if not self.endpoint:
            raise ValueError(
                "ClarifierAgent requires AZURE_OPENAI_ENDPOINT (or "
                "AZURE_OPENAI_ACCOUNT_NAME) to be set."
            )
        self.api_version = api_version
        self._client: Optional[AsyncAzureOpenAI] = None

    # ------------------------------------------------------------------
    # Lazy LLM client
    # ------------------------------------------------------------------
    def _get_client(self) -> AsyncAzureOpenAI:
        if self._client is not None:
            return self._client
        api_key = os.environ.get("AZURE_OPENAI_API_KEY") or None
        token_provider = None
        if not api_key:
            token_provider = get_bearer_token_provider(
                DefaultAzureCredential(),
                "https://cognitiveservices.azure.com/.default",
            )
        # api_key must be None (not "") so the OpenAI SDK falls through
        # to azure_ad_token_provider for managed-identity auth.
        self._client = AsyncAzureOpenAI(
            azure_endpoint=self.endpoint,
            api_key=api_key,
            azure_ad_token_provider=token_provider,
            api_version=self.api_version,
        )
        return self._client

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------
    async def decide(
        self,
        payload: ClarifierInput,
        model: Optional[str] = None,
        model_name: Optional[str] = None,
    ) -> ClarifierDecision:
        """
        Run the clarifier prompt and return a ClarifierDecision.

        Args:
            payload: The clarifier input.
            model: Optional per-call model override (the frontend's
                model selector). Falls back to ``self.deployment`` (the
                env-configured default) when not given, preserving prior
                behavior for callers that don't pass one. This mirrors
                the fix already applied to AnalystAgent.run(model=...) --
                without it, the greeting/identity short-circuit silently
                ignored the user's model selection.
            model_name: Optional real ARM-reported model name for
                ``model``, used only to resolve reasoning_effort correctly
                when the deployment name alone doesn't reveal the real
                model family (PR #43 review finding).

        Falls back to a deterministic passthrough on any error so the
        request keeps working even if the LLM is unreachable.
        """
        _deployment = model or self.deployment
        try:
            pin_lat_lng = (
                f"({payload.pin_lat:.4f}, {payload.pin_lng:.4f})"
                if payload.has_pin and payload.pin_lat is not None and payload.pin_lng is not None
                else "null"
            )
            user_prompt = CLARIFIER_USER_PROMPT_TEMPLATE.format(
                query=payload.query,
                has_rendered_map=payload.has_rendered_map,
                has_screenshot=payload.has_screenshot,
                has_last_bbox=payload.has_last_bbox,
                pending_clarification=payload.pending_clarification,
                has_pin=payload.has_pin,
                pin_lat_lng=pin_lat_lng,
                prior_action=payload.prior_action or "null",
                prior_target_route=payload.prior_target_route or "null",
                prior_location=payload.prior_location or "null",
                prior_collection=payload.prior_collection or "null",
            )

            client = self._get_client()
            # Per-family effort value: gpt-5-family models accept "minimal";
            # o-series (o1/o3/o4) models only accept "low"/"medium"/"high"
            # and reject "minimal" with an HTTP 400 (PR #31 review finding).
            # Shared helper (PR #41 review: "a single reasoning_kwargs(model)
            # helper would stop it drifting") -- see model_family.py.
            # Prefers the real ARM model name over the deployment id when
            # available (PR #43 review finding).
            from model_family import reasoning_effort_for_deployment
            _effort = reasoning_effort_for_deployment(_deployment, model_name)
            _sampling_kwargs = {"reasoning_effort": _effort} if _effort else {"temperature": 0.0}
            response = await client.chat.completions.create(
                model=_deployment,
                messages=[
                    {"role": "system", "content": CLARIFIER_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": CLARIFIER_DECISION_SCHEMA,
                },
                **_sampling_kwargs,
            )

            content = response.choices[0].message.content or "{}"
            data = json.loads(content)
            decision = ClarifierDecision.model_validate(data)
            logger.info(
                f"[CLARIFIER] action={decision.action} "
                f"route={decision.target_route} slot={decision.missing_slot} "
                f"reason={decision.reasoning[:120]}"
            )
            return decision

        except Exception as e:
            logger.warning(
                f"[CLARIFIER] LLM call failed ({e!r}); falling back to passthrough"
            )
            return ClarifierDecision(
                action="passthrough",
                target_route=None,
                missing_slot=None,
                user_response="",
                options=[],
                reasoning=f"fallback_passthrough_due_to_error: {e}",
            )


# ============================================================================
# Module-level singleton (cheap re-use across requests)
# ============================================================================

_singleton: Optional[ClarifierAgent] = None


def get_clarifier_agent() -> ClarifierAgent:
    """Return a process-wide ClarifierAgent instance."""
    global _singleton
    if _singleton is None:
        _singleton = ClarifierAgent()
    return _singleton
