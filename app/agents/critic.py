"""One bounded independent judgment of a claim and only its cited receipts."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agents.prompts import PromptRegistry
from app.agents.structured import StructuredCaller, run_structured
from app.domain.reports import CitationEvidence, ReportClaim
from app.llm.registry import ModelRegistry


class CriticVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["supported", "partially", "unsupported"]
    reason: str = Field(min_length=10, max_length=1000)


async def critique(
    caller: StructuredCaller,
    claim: ReportClaim,
    evidence: tuple[CitationEvidence, ...],
    *,
    excluded_families: tuple[str, ...],
    registry: ModelRegistry,
) -> tuple[CriticVerdict, str, str, str]:
    from app.llm.errors import MalformedResponseError

    data = json.dumps(
        {
            "claim": claim.model_dump(mode="json"),
            "evidence": [item.model_dump(mode="json") for item in evidence],
        },
        ensure_ascii=False,
    )
    if len(data) > 16_000:
        raise MalformedResponseError("Cited evidence exceeds the Critic input budget.")
    prompt = PromptRegistry().render(
        "report.critic", evidence=data.replace("{", "{{").replace("}", "}}")
    )
    result = await run_structured(
        caller,
        task="critic",
        prompt=prompt,
        output=CriticVerdict,
        max_repairs=0,
        max_output_tokens=1600,
        temperature=0,
        seed=0,
        excluded_families=excluded_families,
    )
    response = result.response
    if response is None or response.truncated or response.metadata.get("truncated"):
        raise MalformedResponseError("Critic input or output was truncated.")
    family = registry.get(response.model).family
    if family in excluded_families:
        raise MalformedResponseError("Critic responded from an excluded generator family.")
    return result.value, response.model, family, prompt.version
