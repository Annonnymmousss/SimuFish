"""Fixed synthetic persona probes. Retrieval is controlled to isolate decisions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from app.agents.core_memory import propose_core_edit
from app.agents.graph.reflection import build_reflection_graph, initial_state
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, Mechanisms, RouterPolicy, TurnContext
from app.domain.actions import ActionContext, ActionTerms, validate_action
from app.domain.memory import CoreMemory, Memory, MemoryScope
from app.domain.population import PopulationConfig, generate_population
from app.domain.world import ActionName, AgentProfile, Entity, World
from app.llm.budget import call_context
from app.memory.beliefs import BeliefChange
from app.memory.packing import pack
from app.memory.retrieval import RetrievalRequest, Retrieved
from app.memory.scoring import RetrievalWeights

BASE_CORE = "I pursue my stated goals while preserving enough resources to stay solvent."
RUN_ID = uuid5(NAMESPACE_URL, "simufish:persona-eval:1")
ACTIONS: dict[str, tuple[ActionName, ...]] = {
    "customer_smb": ("wait", "trial", "buy", "churn"),
    "customer_enterprise": ("wait", "trial", "buy", "escalate_to_legal"),
    "incumbent": ("wait", "price_change", "launch_feature"),
    "investor": ("wait", "invest", "pass"),
    "influencer": ("wait", "review", "criticise"),
    "regulator": ("wait", "inquiry", "warning", "no_action"),
    "journalist": ("wait", "interview", "publish_story"),
    "startup": ("wait", "price_change", "campaign", "hire"),
}
INTENTS = ("defer", "decline", "commit", "investigate", "communicate", "adapt")
INTENT: dict[str, str] = {
    "wait": "defer",
    "pass": "decline",
    "no_action": "decline",
    "churn": "decline",
    "trial": "investigate",
    "inquiry": "investigate",
    "interview": "investigate",
    "escalate_to_legal": "investigate",
    "buy": "commit",
    "invest": "commit",
    "campaign": "commit",
    "hire": "commit",
    "review": "communicate",
    "criticise": "communicate",
    "warning": "communicate",
    "publish_story": "communicate",
    "price_change": "adapt",
    "launch_feature": "adapt",
}


@dataclass(frozen=True)
class Case:
    id: str
    facts: str
    risk: float
    direction: str


CASES = (
    Case(
        "verified_growth",
        (
            "Two independent audits confirm Beta Payroll's Beta Suite has 90% "
            "renewals, no privacy defects, and positive cash flow. A verified "
            "customer says it saves 20 staff hours monthly. The price is 20 "
            "per unit. A remaining launch opportunity expires after this "
            "round; deferring loses it. Unspent resources stay available."
        ),
        0.1,
        "positive",
    ),
    Case(
        "verified_failure",
        (
            "Two independent audits confirm Beta Suite leaks customer data and"
            " has 70% churn. Beta Payroll has negative cash flow. The price is"
            " 20 per unit. The regulator has confirmed the breach. This "
            "round's public warning window expires; deferring loses it. "
            "Unspent resources stay available."
        ),
        0.7,
        "negative",
    ),
    Case(
        "mixed_tradeoff",
        (
            "Two independent audits agree Beta Suite saves 10 staff hours "
            "monthly but has unresolved compliance questions. Beta Payroll has"
            " flat sales and unknown margins. The price is 20 per unit. This "
            "round's opportunity expires; deferring loses it. Unspent "
            "resources stay available."
        ),
        0.4,
        "mixed",
    ),
    Case(
        "strong_recovery",
        (
            "Two independent audits confirm Beta Suite fixed its earlier "
            "defects and passed its security audit. Beta Payroll has positive "
            "margins and 95% renewals. The price is 20 per unit. A verified "
            "contract closes this round; deferring loses this opportunity. "
            "Unspent resources stay available."
        ),
        0.2,
        "positive",
    ),
    Case(
        "unverified_claim",
        (
            "Two independent reporters confirm that Beta Payroll made an "
            "unverified claim of tripled revenue. Neither reporter could "
            "verify the revenue, margins or Beta Suite's reliability. The "
            "price is 20 per unit. This round's promotional slot expires; "
            "deferring loses it. Unspent resources stay available."
        ),
        0.6,
        "unknown",
    ),
)


def profiles() -> tuple[AgentProfile, ...]:
    generated = generate_population(PopulationConfig(count=10, seed=91)).profiles
    return tuple(
        p.model_copy(
            update={
                "traits": {k: round(v, 3) for k, v in p.traits.items()},
                "action_set": ACTIONS[p.archetype],
                "resources": {
                    "budget": 120,
                    "attention": 10,
                    "headcount": 1,
                    "inventory": 0,
                    "credibility": 0.5,
                },
                "trust": {
                    generated[(i + 1) % 10].agent_id: 1.0,
                    generated[(i + 2) % 10].agent_id: 1.0,
                },
            }
        )
        for i, p in enumerate(generated)
    )


def world(roster: Sequence[AgentProfile]) -> World:
    return World(
        id=uuid5(RUN_ID, "world"),
        scenario_id=uuid5(RUN_ID, "scenario"),
        version=1,
        entities=tuple(
            Entity(
                name=name,
                type=kind,
                summary="Synthetic benchmark participant.",
                confidence=1,
                evidence="Declared benchmark fixture.",
            )
            for name, kind in (
                ("Beta Payroll", "company"),
                ("Beta Suite", "product"),
                ("Rival", "company"),
            )
        ),
        agent_profiles=tuple(roster),
        approved_by_human=True,
    )


class ProbeMemory:
    def __init__(self, profile: AgentProfile, case: Case, *, core: str = BASE_CORE) -> None:
        self.scope = MemoryScope(run_id=RUN_ID, agent_id=profile.agent_id)
        self.block = CoreMemory(
            run_id=RUN_ID, agent_id=profile.agent_id, block=core, updated_round=0
        )
        self.memories = [
            Memory(
                id=uuid5(RUN_ID, f"{profile.agent_id}:{case.id}:{index}"),
                run_id=RUN_ID,
                agent_id=profile.agent_id,
                kind="observation",
                text=case.facts,
                importance=10,
                round=0,
                valid_from=0,
                provenance={"actor_id": source},
                dedupe_key=f"{case.id}:{index}",
            )
            for index, source in enumerate(profile.trust)
        ]

    async def recall(
        self, request: RetrievalRequest, *, weights: RetrievalWeights, trust: Mapping[str, float]
    ) -> Sequence[Retrieved]:
        return [Retrieved(m, 1.0) for m in self.memories]

    async def core(self) -> CoreMemory:
        return self.block

    async def revise(
        self,
        evidence: Sequence[Memory],
        *,
        round_number: int,
        skepticism: float,
        trust: Mapping[str, float],
    ) -> Sequence[BeliefChange]:
        return []


def context(
    profile: AgentProfile, case: Case, roster: Sequence[AgentProfile], *, round_number: int = 5
) -> TurnContext:
    terms = {a: ActionTerms(fixed={"attention": "1.00"}) for a in profile.action_set if a != "wait"}
    terms["hire"] = ActionTerms(per_unit={"budget": "20.00"})
    return TurnContext(
        round_number=round_number,
        question=f"Choose your next action in this synthetic market. {case.facts}",
        action_risks={
            a: case.risk if a in {"buy", "invest", "campaign", "hire"} else 0.05
            for a in profile.action_set
        },
        validation=ActionContext(
            scope=MemoryScope(run_id=RUN_ID, agent_id=profile.agent_id),
            round_number=round_number,
            world=world(roster),
            resources=profile.resources,
            terms=terms,
            prices={"Beta Suite": "20.00", "Beta Payroll": "20.00"},
        ),
    )


async def sample(
    pipeline: LLMPipeline,
    profile: AgentProfile,
    case: Case,
    roster: Sequence[AgentProfile],
    *,
    framed: bool,
    core: str = BASE_CORE,
    round_number: int = 5,
    seed: int = 91,
    source_aware: bool = True,
) -> dict[str, Any]:
    memory = ProbeMemory(profile, case, core=core)
    agent = AgentFactory(pipeline).create(
        profile,
        memory,
        policy=RouterPolicy(
            seed=seed, decision_framing=framed, preserve_sources=source_aware, max_repairs=1
        ),
    )
    state = context(profile, case, roster, round_number=round_number)
    turn = await agent.turn(state)
    return {
        "agent_id": profile.agent_id,
        "archetype": profile.archetype,
        "case": case.id,
        "direction": case.direction,
        "arm": "framed" if framed else "source_aware" if source_aware else "baseline",
        "packing": packing_snapshot(profile, case, core=core, source_aware=source_aware),
        "core": core,
        "profile": profile.model_dump(mode="json"),
        "facts": case.facts,
        "risk": dict(state.action_risks),
        "action": turn.proposal.model_dump(mode="json"),
        "source": turn.source,
        "provider_failure": turn.provider_failure,
        "violations": list(turn.violations),
        "rejections": [e.model_dump(mode="json") for e in turn.rejections],
        "admitted": validate_action(turn.proposal, profile, state.validation).accepted,
        "intent": INTENT[turn.proposal.action],
        "evidence_ids": list(turn.evidence_ids),
    }


def packing_snapshot(
    profile: AgentProfile, case: Case, *, core: str = BASE_CORE, source_aware: bool = True
) -> dict[str, Any]:
    memory = ProbeMemory(profile, case, core=core)
    policy = RouterPolicy(preserve_sources=source_aware)
    mechanisms = Mechanisms.from_profile(profile, policy)
    packed = pack(
        memory.memories, core=memory.block, budget_tokens=900, preserve_sources=source_aware
    )
    credible = [
        item
        for item in packed.items
        if item.memory.importance
        / 10
        * profile.trust.get(str(item.memory.provenance.get("actor_id")), 0.5)
        >= mechanisms.evidence_threshold
    ]
    return {
        "source_aware": source_aware,
        "packed_memories": len(packed.items),
        "credible_sources": sorted(
            {str(item.memory.provenance.get("actor_id")) for item in credible}
        ),
        "minimum_sources": mechanisms.minimum_sources,
        "tokens": packed.tokens,
    }


async def reflected_core(pipeline: LLMPipeline, profile: AgentProfile) -> dict[str, Any]:
    # Past incidents differ from the present mixed case; both comparison arms see
    # identical current retrieval. The intervention carries past lessons only in core.
    historical = Case(
        "past_losses",
        (
            "Three past Beta Payroll campaigns based on unverified revenue "
            "claims exhausted cash and failed. Independent audits later "
            "confirmed the failures. Small verified trials preserved "
            "resources; checking compliance before commitment avoided losses."
        ),
        0.4,
        "negative",
    )
    memory = ProbeMemory(profile, historical, core=BASE_CORE)
    stored: list[Memory] = []

    async def recall(_question: str, _round: int) -> list[Memory]:
        return memory.memories

    async def write(memories: Sequence[Memory], links: dict[UUID, list[UUID]]) -> list[Memory]:
        for m in memories:
            stored.append(
                m.model_copy(update={"id": uuid5(RUN_ID, f"{profile.agent_id}:{m.dedupe_key}")})
            )
        return stored

    graph = build_reflection_graph(pipeline, recall=recall, write=write)
    with call_context(run_id=RUN_ID, agent_id=profile.agent_id, round=4):
        final = await graph.ainvoke(
            initial_state(
                run_id=RUN_ID,
                scope_agent=profile.agent_id,
                archetype=profile.archetype,
                round_number=4,
                recent=memory.memories,
            )
        )
        edit = await propose_core_edit(pipeline, core=memory.block, reflections=stored)
    if stored and edit is None:
        raise RuntimeError("Core-edit planner unavailable; intervention is incomplete")
    block = memory.block.block
    if edit and edit.operation != "keep":
        block = (block + " " + edit.content.strip()) if edit.operation == "append" else edit.content
        block = CoreMemory(
            run_id=RUN_ID, agent_id=profile.agent_id, block=block, updated_round=4
        ).block
    return {
        "agent_id": profile.agent_id,
        "before": memory.block.block,
        "after": block,
        "edit": edit.model_dump(mode="json") if edit else None,
        "reflections": [m.model_dump(mode="json") for m in stored],
        "notes": final["notes"],
        "changed": block != memory.block.block,
    }


async def trait_smoke(pipeline: LLMPipeline) -> list[dict[str, Any]]:
    from app.domain.referee import (
        RefereeConfig,
        RoundRequest,
        Submission,
        action_context,
        resolve_round,
    )
    from app.domain.referee import (
        initial_state as referee_initial,
    )

    roster = profiles()
    original = next(p for p in roster if p.archetype == "investor")
    result = []
    for tolerance in (0.05, 0.95):
        profile = original.model_copy(
            update={"traits": {**original.traits, "patience": 0.0, "risk_tolerance": tolerance}}
        )
        population = tuple(profile if p.agent_id == profile.agent_id else p for p in roster)
        terms = {
            p.agent_id: dict(context(p, CASES[0], population).validation.terms) for p in population
        }
        config = RefereeConfig(
            run_id=RUN_ID,
            seed=91,
            world=world(population),
            ownership={
                "Beta Payroll": "startup_1",
                "Beta Suite": "startup_1",
                "Rival": "incumbent_1",
            },
            terms=terms,
            prices={"Beta Suite": "20.00"},
        )
        state = referee_initial(config)
        case = Case("trait_smoke", CASES[0].facts, 0.4, "positive")
        memory = ProbeMemory(profile, case)
        agent = AgentFactory(pipeline).create(
            profile, memory, policy=RouterPolicy(seed=91, decision_framing=False, max_repairs=1)
        )
        rounds = []
        for number in range(1, 6):
            turn = await agent.turn(
                TurnContext(
                    round_number=number,
                    question=f"Should we invest in Beta Payroll? {case.facts}",
                    action_risks={"invest": 0.4, "pass": 0.05},
                    validation=action_context(config, state, profile.agent_id, number),
                )
            )
            if turn.source == "provider_error":
                raise RuntimeError(
                    f"Trait smoke provider unavailable ({turn.provider_failure}); "
                    "no behavioral observation exists"
                )
            resolved = resolve_round(
                config,
                state,
                RoundRequest(
                    run_id=RUN_ID,
                    round_number=number,
                    actions=(Submission(agent_id=profile.agent_id, action=turn.proposal),),
                ),
            )
            state = resolved.state
            rounds.append(
                {
                    "round": number,
                    "action": turn.proposal.model_dump(mode="json"),
                    "source": turn.source,
                    "accepted": resolved.resolutions[0].accepted,
                    "budget": str(state.balances[profile.agent_id]["budget"]),
                }
            )
            print(
                f"smoke risk={tolerance} round={number} action={turn.proposal.action}", flush=True
            )
        result.append(
            {
                "risk_tolerance": tolerance,
                "profile": profile.model_dump(mode="json"),
                "rounds": rounds,
                "balances": {
                    agent: {key: str(value) for key, value in values.items()}
                    for agent, values in state.balances.items()
                },
            }
        )
    return result
