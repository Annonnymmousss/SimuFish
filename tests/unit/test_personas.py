"""Mechanical effects under controlled identical proposals, not an LLM population eval."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from uuid import UUID, uuid4

import pytest
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, Mechanisms, RouterPolicy, TurnContext
from app.domain.actions import ActionContext, ActionTerms
from app.domain.memory import CoreMemory, Memory, MemoryScope
from app.domain.world import AgentProfile, Entity, World
from app.llm.cache import InMemoryCacheStore, ResponseCache
from app.llm.errors import CacheMissError
from app.llm.registry import TASK_MODELS
from app.memory.beliefs import BeliefChange
from app.memory.packing import pack
from app.memory.retrieval import RetrievalRequest, Retrieved
from app.memory.scoring import RetrievalWeights
from langchain_core.messages import AIMessage
from pydantic import ValidationError

from tests.unit.test_llm_router import build_router

SCOPE = MemoryScope(run_id=UUID(int=1), agent_id="investor_1")
MEMORY = Memory(
    id=UUID("12345678-0000-0000-0000-000000000001"),
    run_id=SCOPE.run_id,
    agent_id=SCOPE.agent_id,
    kind="observation",
    text="Beta Payroll won a large contract.",
    importance=10,
    round=0,
    valid_from=0,
    provenance={"actor_id": "seller_1"},
    dedupe_key="contract",
)
TAG = pack([MEMORY]).items[0].tag
INVEST = AIMessage(
    content=f'{{"action":"invest","reason":"Contract growth","citations":["{TAG}"],'
    '"target":{"kind":"entity","id":"Beta Payroll"},"amount":"100.00"}'
)
WAIT = AIMessage(content='{"action":"wait","reason":"Need more evidence"}')


def profile(**traits: float) -> AgentProfile:
    return AgentProfile(
        agent_id=SCOPE.agent_id,
        name="Investor",
        archetype="investor",
        goals=("Back sustainable growth",),
        traits=traits,
        action_set=("wait", "invest"),
        trust={"seller_1": 1.0},
    )


def action_context(round_number: int = 0, scope: MemoryScope = SCOPE) -> ActionContext:
    return ActionContext(
        scope=scope,
        round_number=round_number,
        world=World(
            id=UUID(int=2),
            scenario_id=UUID(int=3),
            version=1,
            entities=(
                Entity(
                    name="Beta Payroll",
                    type="company",
                    summary="Payroll vendor",
                    confidence=1,
                    evidence="Beta Payroll",
                ),
            ),
            agent_profiles=(
                profile(),
                AgentProfile(
                    agent_id="seller_1",
                    name="Seller",
                    archetype="startup",
                    goals=("Grow sustainably",),
                    action_set=("wait",),
                ),
            ),
            approved_by_human=True,
        ),
        resources={"budget": "1000.00", "attention": "10.00", "headcount": "5.00"},
        terms={"invest": ActionTerms()},
    )


class MemoryHandle:
    scope = SCOPE

    def __init__(self, memories: Sequence[Memory] = (MEMORY,)) -> None:
        self.memories = list(memories)
        self.core_block = CoreMemory(
            run_id=SCOPE.run_id,
            agent_id=SCOPE.agent_id,
            block="Prefer sustainable growth.",
            updated_round=0,
        )
        self.requests: list[RetrievalRequest] = []
        self.weights: list[RetrievalWeights] = []
        self.revisions: list[tuple[Sequence[Memory], float]] = []

    async def recall(
        self, request: RetrievalRequest, *, weights: RetrievalWeights, trust: Mapping[str, float]
    ) -> list[Retrieved]:
        self.requests.append(request)
        self.weights.append(weights)
        return [Retrieved(memory, 1.0) for memory in self.memories]

    async def core(self) -> CoreMemory:
        return self.core_block

    async def revise(
        self,
        evidence: Sequence[Memory],
        *,
        round_number: int,
        skepticism: float,
        trust: Mapping[str, float],
    ) -> list[BeliefChange]:
        self.revisions.append((evidence, skepticism))
        return []


def factory(*script: AIMessage):
    router, models = build_router(
        {TASK_MODELS["persona_turn"]: list(script or (INVEST,))},
        llm_mode="live",
        llm_failover=False,
    )
    return AgentFactory(LLMPipeline(router)), models


def context(round_number: int = 0, risk: float = 0.1) -> TurnContext:
    return TurnContext(
        round_number=round_number,
        question="Should we invest in Beta Payroll?",
        action_risks={"invest": risk},
        validation=action_context(round_number),
    )


async def test_risk_trait_changes_controlled_action_distribution() -> None:
    """Same profile, 20 identical proposal scripts and risk sweep; only tolerance changes."""
    counts = []
    for tolerance in (0.2, 0.8):
        invested = 0
        for index in range(20):
            creator, _ = factory()
            agent = creator.create(
                profile(risk_tolerance=tolerance),
                MemoryHandle(),
                policy=RouterPolicy(max_repairs=0),
            )
            result = await agent.turn(context(risk=(index + 0.5) / 20))
            invested += result.proposal.action == "invest"
        counts.append(invested)
    assert counts == [4, 16]  # 20% versus 80%; deterministic gate effect only.


async def test_skepticism_needs_independent_sources_and_forwards_alpha_input() -> None:
    low_factory, _ = factory()
    high_factory, _ = factory()
    low, high = MemoryHandle(), MemoryHandle()
    a = low_factory.create(profile(skepticism=0), low, policy=RouterPolicy(max_repairs=0))
    b = high_factory.create(profile(skepticism=1), high, policy=RouterPolicy(max_repairs=0))
    assert (await a.turn(context())).proposal.action == "invest"
    assert (await b.turn(context())).proposal.action == "wait"
    assert low.revisions[0][1] == 0 and high.revisions[0][1] == 1
    assert a.mechanisms.alpha > b.mechanisms.alpha


async def test_low_credibility_is_not_revised_or_citable() -> None:
    creator, _ = factory()
    memory = MemoryHandle([MEMORY.model_copy(update={"importance": 2})])
    agent = creator.create(profile(skepticism=0.5), memory, policy=RouterPolicy(max_repairs=0))
    assert (await agent.turn(context())).proposal.action == "wait"
    assert memory.revisions == [([], 0.5)]


async def test_repair_known_citations_and_hard_output_cap() -> None:
    bad = AIMessage(
        content='{"action":"invest","reason":"Trust me","citations":["fake"],'
        '"target":{"kind":"entity","id":"Beta Payroll"},"amount":"100.00"}'
    )
    creator, models = factory(bad, INVEST)
    agent = creator.create(profile(verbosity=0, temperature=1), MemoryHandle())
    result = await agent.turn(context())
    assert result.source == "repair" and result.evidence_ids == (str(MEMORY.id),)
    assert models[TASK_MODELS["persona_turn"]].calls == 2
    assert agent.mechanisms.temperature == 0.4
    assert agent.mechanisms.output_tokens == 1024
    assert agent.mechanisms.content_chars == 80
    assert "fake" in str(result.violations) or "threshold" in str(result.violations)


async def test_verbose_proposal_is_rejected_and_wait_has_no_payload() -> None:
    noisy = AIMessage(content='{"action":"wait","reason":"Waiting","content":"untrusted"}')
    creator, _ = factory(noisy)
    result = await creator.create(
        profile(), MemoryHandle(), policy=RouterPolicy(max_repairs=0)
    ).turn(context())
    assert result.source == "fallback" and not result.proposal.content


async def test_patience_enforces_cadence_and_serializes_concurrent_turns() -> None:
    creator, models = factory(WAIT)
    memory = MemoryHandle()
    agent = creator.create(profile(patience=1), memory)
    first, duplicate = await asyncio.gather(agent.turn(context()), agent.turn(context()))
    assert {first.source, duplicate.source} == {"model", "not_due"}
    assert agent.next_due_round == 5
    assert (await agent.turn(context(4))).source == "not_due"
    assert (await agent.turn(context(5))).source == "model"
    assert models[TASK_MODELS["persona_turn"]].calls == 2
    assert [request.as_of_round for request in memory.requests] == [0, 5]


async def test_herd_bias_controls_actual_recall_weights_and_legacy_alias() -> None:
    creator, _ = factory(WAIT)
    a, b = MemoryHandle(), MemoryHandle()
    await creator.create(profile(herd_bias=0), a).turn(context())
    await creator.create(profile(herd_bias=1), b).turn(context())
    assert a.weights[0].social == 0 and b.weights[0].social == 0.3
    legacy = Mechanisms.from_profile(profile(trend_following=1), RouterPolicy())
    assert legacy.weights == b.weights[0]


@pytest.mark.parametrize(
    "update",
    [
        {"agent_id": "other"},
        {"run_id": UUID(int=9)},
        {"round": 1},
        {"valid_from": 1},
        {"valid_to": 0},
    ],
)
async def test_no_private_future_or_expired_memory_reaches_model(update) -> None:
    creator, models = factory()
    memory = MemoryHandle([MEMORY.model_copy(update=update)])
    with pytest.raises(ValueError, match=r"boundary|invalid"):
        await creator.create(profile(), memory).turn(context())
    assert not models and not memory.revisions


async def test_foreign_or_future_core_is_rejected() -> None:
    for update in ({"agent_id": "other"}, {"updated_round": 1}):
        creator, models = factory()
        memory = MemoryHandle()
        memory.core_block = memory.core_block.model_copy(update=update)
        with pytest.raises(ValueError, match="core memory"):
            await creator.create(profile(), memory).turn(context())
        assert not models


def test_factory_rejects_expansion_duplicates_missing_wait_and_foreign_scope() -> None:
    creator, _ = factory()
    for actions in (("wait", "buy"), ("wait", "wait"), ("invest",), ()):
        with pytest.raises(ValueError):
            creator.create(profile(), MemoryHandle(), action_set=actions)
    memory = MemoryHandle()
    memory.scope = MemoryScope(run_id=uuid4(), agent_id="other")
    with pytest.raises(ValueError, match="same agent"):
        creator.create(profile(), memory)


async def test_missing_risk_is_excluded_and_profile_snapshot_is_owned() -> None:
    creator, _ = factory()
    original = profile(risk_tolerance=0.8)
    agent = creator.create(original, MemoryHandle(), policy=RouterPolicy(max_repairs=0))
    original.traits["risk_tolerance"] = 0.0  # type: ignore[index]
    assert agent.mechanisms.risk_tolerance == 0.8
    result = await agent.turn(
        TurnContext(round_number=0, question="Invest?", validation=action_context())
    )
    assert result.proposal.action == "wait"


async def test_replay_miss_is_never_disguised_as_safe_success() -> None:
    router, _ = build_router({}, llm_mode="replay_only", llm_failover=False)
    router._cache = ResponseCache("replay_only", InMemoryCacheStore())
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    with pytest.raises(CacheMissError):
        await agent.turn(context())
    assert agent.next_due_round == 0


@pytest.mark.parametrize("risks", [{"invest": -0.1}, {"invest": 1.1}, {"invest": float("nan")}])
def test_invalid_risk_inputs_fail_closed(risks) -> None:
    with pytest.raises(ValidationError):
        TurnContext(
            round_number=0, question="Invest?", action_risks=risks, validation=action_context()
        )


async def test_sampling_seed_is_repeatable_and_round_scoped() -> None:
    from app.agents.middleware import MiddlewareContext, Next
    from app.llm.base import ChatRequest, ChatResponse

    requests: list[ChatRequest] = []

    async def capture(
        request: ChatRequest, context: MiddlewareContext, next_: Next
    ) -> ChatResponse:
        requests.append(request)
        return await next_(request)

    router, _ = build_router({TASK_MODELS["persona_turn"]: [WAIT]}, llm_mode="live")
    creator = AgentFactory(LLMPipeline(router, [capture]))
    for _ in range(2):
        agent = creator.create(
            profile(patience=0, verbosity=1, temperature=1),
            MemoryHandle(),
            policy=RouterPolicy(seed=19, temperature_cap=0.3),
        )
        await agent.turn(context(0))
        await agent.turn(context(1))
    assert requests[0].seed == requests[2].seed != requests[1].seed
    assert requests[1].seed == requests[3].seed
    assert all(request.temperature == 0.3 for request in requests)
    assert all(request.max_output_tokens == 2048 for request in requests)
    assert all((request.prompt_version or "").startswith("persona.turn@") for request in requests)


async def test_valid_but_truncated_reply_cannot_become_an_action() -> None:
    creator, _ = factory(
        AIMessage(content=INVEST.content, response_metadata={"finish_reason": "length"})
    )
    result = await creator.create(profile(), MemoryHandle()).turn(context())
    assert result.proposal.action == "wait" and result.source == "fallback"
    assert "Truncated model output." in result.violations


async def test_provider_failure_is_an_explicit_wait() -> None:
    from app.llm.errors import ProviderAuthError

    router, _ = build_router(
        {TASK_MODELS["persona_turn"]: [ProviderAuthError()]},
        llm_mode="live",
        llm_failover=False,
    )
    agent = AgentFactory(LLMPipeline(router)).create(profile(), MemoryHandle())
    result = await agent.turn(context())
    assert result.source == "provider_error" and result.proposal.action == "wait"
    assert result.provider_failure == "provider_auth_error"
    assert result.violations and agent.next_due_round > 0


async def test_content_limit_is_enforced_on_non_wait_actions() -> None:
    import json

    creator, _ = factory(
        AIMessage(
            content=json.dumps(
                {
                    "action": "invest",
                    "reason": "Strong contract",
                    "citations": [TAG],
                    "content": "x" * 81,
                }
            )
        )
    )
    agent = creator.create(profile(verbosity=0), MemoryHandle(), policy=RouterPolicy(max_repairs=0))
    assert (await agent.turn(context())).source == "fallback"


async def test_corroborating_reports_can_satisfy_skeptical_persona() -> None:
    """The source threshold applies to available provenance, not unique wording."""
    other = MEMORY.model_copy(update={"id": UUID(int=2), "provenance": {"actor_id": "auditor_2"}})
    persona = profile(skepticism=0.9, risk_tolerance=0.9).model_copy(
        update={"trust": {"seller_1": 1.0, "auditor_2": 1.0}}
    )
    memories = MemoryHandle([MEMORY, other])
    tags = [item.tag for item in pack([MEMORY, other], preserve_sources=True).items]
    answer = AIMessage(
        content='{"action":"invest","reason":"Two independent audited reports support growth",'
        f'"citations":{json.dumps(tags)},'
        '"target":{"kind":"entity","id":"Beta Payroll"},"amount":"100.00"}'
    )
    creator, _ = factory(answer)
    agent = creator.create(persona, memories, policy=RouterPolicy(max_repairs=0))
    result = await agent.turn(context(risk=0.1))
    assert result.source == "model" and result.proposal.action == "invest"
    assert len(result.evidence_ids) == 2
    baseline, _ = factory(answer)
    old = baseline.create(
        persona,
        MemoryHandle([MEMORY, other]),
        policy=RouterPolicy(max_repairs=0, preserve_sources=False),
    )
    assert (await old.turn(context(risk=0.1))).proposal.action == "wait"


async def test_retaining_an_untrusted_second_source_cannot_satisfy_corroboration() -> None:
    other = MEMORY.model_copy(update={"id": UUID(int=2), "provenance": {"actor_id": "auditor_2"}})
    persona = profile(skepticism=0.9, risk_tolerance=0.9).model_copy(
        update={"trust": {"seller_1": 1.0, "auditor_2": 0.0}}
    )
    tags = [item.tag for item in pack([MEMORY, other], preserve_sources=True).items]
    answer = AIMessage(
        content=json.dumps(
            {
                "action": "invest",
                "reason": "Two reports say growth",
                "citations": tags,
                "target": {"kind": "entity", "id": "Beta Payroll"},
                "amount": "100.00",
            }
        )
    )
    creator, _ = factory(answer)
    agent = creator.create(
        persona, MemoryHandle([MEMORY, other]), policy=RouterPolicy(max_repairs=0)
    )
    result = await agent.turn(context())
    assert result.proposal.action == "wait"


async def test_turn_records_everything_retrieved_and_what_was_citable() -> None:
    # 13.3's decision inspector needs what retrieval returned, not only what the
    # model cited: a passed-over memory is part of why the agent chose as it did.
    rumour = MEMORY.model_copy(
        update={
            "id": UUID("87654321-0000-0000-0000-000000000002"),
            "importance": 1,
            "text": "A rumour about pricing.",
            "dedupe_key": "rumour",
        }
    )
    creator, _ = factory(INVEST)
    agent = creator.create(profile(), MemoryHandle([MEMORY, rumour]))
    result = await agent.turn(context())
    assert result.evidence_ids == (str(MEMORY.id),)
    assert [item.memory_id for item in result.retrieved] == [str(MEMORY.id), str(rumour.id)]
    # Below the evidence threshold, so retrieved and shown nothing citable.
    assert [item.citable for item in result.retrieved] == [True, False]
    assert [item.score for item in result.retrieved] == [1.0, 1.0]
