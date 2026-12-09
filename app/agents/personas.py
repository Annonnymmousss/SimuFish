"""Profile-driven proposals. World legality and execution belong to the referee.

All decisions exposed here are proposals: a risk gate is not a resource ledger,
permission to act, or a claim that a cited memory entails the chosen action.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.action_contracts import action_contract, target_catalog
from app.agents.middleware import LLMPipeline
from app.agents.prompts import PromptRegistry
from app.agents.structured import extract_json, run_structured
from app.domain.actions import (
    DECISIONS,
    Action,
    ActionContext,
    ActionDecision,
    ActionIssue,
    LegalChecker,
    Wait,
    rejected_action,
    validate_action,
)
from app.domain.audit import PersonaControls
from app.domain.deliberation import RetrievedEvidence
from app.domain.events import Event
from app.domain.experiments import persona_seed
from app.domain.perception import PerceptionSlice
from app.domain.scheduling import patience_cadence
from app.domain.world import ActionName, AgentProfile
from app.llm.budget import call_context
from app.llm.errors import BudgetExhaustedError, CacheMissError, LLMError
from app.memory.beliefs import BeliefChange, alpha_for
from app.memory.packing import pack
from app.memory.persona import PersonaMemory
from app.memory.query import QueryInputs, SituationSummaryStrategy
from app.memory.retrieval import RetrievalRequest
from app.memory.scoring import ProvenanceAffinity, RetrievalWeights

Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class RouterPolicy(BaseModel):
    """Evidence packing, framing and sampling limits; model choice stays in the registry."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    controls: PersonaControls = Field(default_factory=PersonaControls)
    paired_randomness: bool = False
    preserve_sources: bool = True
    decision_framing: bool = False
    seed: int = Field(default=0, ge=0)
    temperature_cap: float = Field(default=0.4, ge=0, le=0.4)
    output_tokens_cap: int = Field(default=2048, ge=1024, le=2048)
    max_repairs: int = Field(default=2, ge=0, le=2)


class TurnContext(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    round_number: int = Field(ge=0)
    question: str = Field(min_length=1, max_length=2000)
    perception: PerceptionSlice | None = None
    # Assessed by the caller/world rules, never by the model proposing the action.
    # Missing risks exclude an action. Wait always has zero risk.
    action_risks: Mapping[ActionName, Unit] = Field(default_factory=dict)
    validation: ActionContext


@dataclass(frozen=True)
class Mechanisms:
    skepticism: float
    alpha: float
    evidence_threshold: float
    minimum_sources: int
    risk_tolerance: float
    weights: RetrievalWeights
    cadence_rounds: int
    temperature: float
    output_tokens: int
    content_chars: int

    @classmethod
    def from_profile(cls, profile: AgentProfile, policy: RouterPolicy) -> Mechanisms:
        traits = profile.traits
        skepticism = traits.get("skepticism", 0.5)
        verbosity = traits.get("verbosity", 0.5)
        weights = RetrievalWeights(
            relevance=0.65,
            recency=0.108,
            importance=0.108,
            redundancy=0.054,
            social=0.3 * traits.get("herd_bias", traits.get("trend_following", 0.5)),
        )
        values = weights.model_dump()
        for name, factor in policy.controls.retrieval_factors.items():
            values[name] *= factor
        weights = RetrievalWeights.model_validate(values)
        return cls(
            skepticism=skepticism,
            alpha=alpha_for(skepticism),
            evidence_threshold=0.2 + 0.6 * skepticism,
            minimum_sources=2 if skepticism >= 0.75 else 1,
            risk_tolerance=traits.get("risk_tolerance", 0.5),
            weights=weights,
            cadence_rounds=patience_cadence(traits.get("patience", 0.5)),
            temperature=min(traits.get("temperature", 0.2), policy.temperature_cap),
            output_tokens=min(
                policy.output_tokens_cap,
                policy.controls.output_tokens_cap,
                1024 + int(1024 * verbosity),
            ),
            content_chars=min(policy.controls.content_chars_cap, 80 + int(400 * verbosity)),
        )


@dataclass(frozen=True)
class PersonaTurn:
    proposal: Action
    source: Literal["model", "repair", "fallback", "not_due", "provider_error"]
    next_due_round: int
    evidence_ids: tuple[str, ...] = ()
    retrieved: tuple[RetrievedEvidence, ...] = ()
    belief_changes: tuple[BeliefChange, ...] = ()
    violations: tuple[str, ...] = ()
    rejections: tuple[Event, ...] = ()
    provider_failure: str | None = None


def _wait(reason: str) -> Wait:
    return Wait(reason=reason)


class AgentFactory:
    def __init__(
        self,
        pipeline: LLMPipeline,
        *,
        prompts: PromptRegistry | None = None,
        legal_checker: LegalChecker | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._prompts = prompts or PromptRegistry()
        self._legal_checker = legal_checker

    def create(
        self,
        profile: AgentProfile,
        memory: PersonaMemory,
        *,
        action_set: Sequence[ActionName] | None = None,
        policy: RouterPolicy | None = None,
    ) -> PersonaAgent:
        # Frozen Pydantic models still contain mutable mappings: take our own copy.
        snapshot = AgentProfile.model_validate_json(profile.model_dump_json())
        actions = tuple(snapshot.action_set if action_set is None else action_set)
        if memory.scope.agent_id != snapshot.agent_id:
            raise ValueError("profile and memory scope must name the same agent")
        if len(set(actions)) != len(actions) or not set(actions) <= set(snapshot.action_set):
            raise ValueError("runtime actions must be a unique subset of the profile action set")
        if "wait" not in actions:
            raise ValueError("runtime action set must include wait for safe degradation")
        return PersonaAgent(
            snapshot,
            memory,
            actions,
            policy or RouterPolicy(),
            self._pipeline,
            self._prompts,
            self._legal_checker,
        )


class PersonaAgent:
    def __init__(
        self,
        profile: AgentProfile,
        memory: PersonaMemory,
        actions: tuple[ActionName, ...],
        policy: RouterPolicy,
        pipeline: LLMPipeline,
        prompts: PromptRegistry,
        legal_checker: LegalChecker | None,
    ) -> None:
        self._profile = profile
        self._memory = memory
        self._scope = memory.scope
        self._actions = actions
        self._policy = policy
        self._pipeline = pipeline
        self._prompts = prompts
        self._legal_checker = legal_checker
        self.mechanisms = Mechanisms.from_profile(profile, policy)
        self._last_round: int | None = None
        self._lock = asyncio.Lock()

    @property
    def next_due_round(self) -> int:
        return 0 if self._last_round is None else self._last_round + self.mechanisms.cadence_rounds

    def due(self, round_number: int) -> bool:
        return round_number >= self.next_due_round

    async def turn(self, context: TurnContext) -> PersonaTurn:
        # Serialize calls on this instance; scheduler persistence comes in Phase 10.
        context = TurnContext.model_validate_json(context.model_dump_json())
        if (
            context.validation.scope != self._scope
            or context.validation.round_number != context.round_number
        ):
            raise ValueError("action state belongs to another scope or round")
        if context.perception is not None and (
            context.perception.scope != self._scope
            or context.perception.round_number != context.round_number
        ):
            raise ValueError("perception belongs to another scope or round")
        async with self._lock:
            if not self.due(context.round_number):
                return PersonaTurn(_wait("Not scheduled yet."), "not_due", self.next_due_round)
            validate_action(_wait("Validate action context."), self._profile, context.validation)
            if self._memory.scope != self._scope:
                raise ValueError("memory handle scope changed")
            with call_context(
                run_id=self._scope.run_id, agent_id=self._scope.agent_id, round=context.round_number
            ):
                return await self._turn(context)

    async def _turn(self, context: TurnContext) -> PersonaTurn:
        mechanism = self.mechanisms
        request = RetrievalRequest(context.question, as_of_round=context.round_number)
        if context.perception is not None:
            built = await SituationSummaryStrategy().build(
                QueryInputs(
                    question=context.question,
                    goals=self._profile.goals,
                    entities=tuple(e.name for e in context.validation.world.entities),
                )
            )
            request = RetrievalRequest(
                built.dense,
                as_of_round=context.round_number,
                keywords=built.keywords,
                question=built.question,
            )
        recalled = await self._memory.recall(
            request,
            weights=mechanism.weights,
            trust=self._profile.trust,
        )
        memories = [item.memory for item in recalled]
        for memory in memories:
            if memory.scope != self._scope or memory.round > context.round_number:
                raise ValueError("retrieval crossed the persona scope or time boundary")
            if memory.valid_from > context.round_number or (
                memory.valid_to is not None and memory.valid_to <= context.round_number
            ):
                raise ValueError("retrieval returned evidence invalid at this round")
        core = await self._memory.core()
        if core.scope != self._scope or core.updated_round > context.round_number:
            raise ValueError("core memory crossed the persona scope or time boundary")
        packed = pack(
            memories, core=core, budget_tokens=900, preserve_sources=self._policy.preserve_sources
        )
        affinity = ProvenanceAffinity(self._profile.trust)
        credible = {
            item.tag: item.memory
            for item in packed.items
            if item.memory.importance / 10 * affinity.affinity(self._scope.agent_id, item.memory)
            >= mechanism.evidence_threshold
        }
        actions = tuple(
            action
            for action in self._actions
            if action == "wait"
            or (
                action in context.action_risks
                and context.action_risks[action] <= mechanism.risk_tolerance
            )
        )
        citable = {str(memory.id) for memory in credible.values()}
        retrieved = tuple(
            RetrievedEvidence(
                memory_id=str(item.memory.id),
                score=item.score,
                components=dict(item.components),
                citable=str(item.memory.id) in citable,
            )
            for item in recalled
        )
        changes = tuple(
            await self._memory.revise(
                list(credible.values()),
                round_number=context.round_number,
                skepticism=mechanism.skepticism,
                trust=self._profile.trust,
            )
        )

        rejections: list[Event] = []
        pending_issue: ActionIssue | None = None

        def check(decision: ActionDecision) -> list[str]:
            nonlocal pending_issue
            value = decision.root
            if value.action not in self._actions:
                pending_issue = ActionIssue(
                    "action_set", "not_in_action_set", "Action is outside the runtime action set."
                )
            else:
                validation = validate_action(
                    value, self._profile, context.validation, legal_checker=self._legal_checker
                )
                pending_issue = validation.issue
            if pending_issue is not None:
                return [pending_issue.reason]
            problems = []
            if value.action not in actions:
                problems.append("Action is outside the permitted risk-filtered action set.")
            if len(value.content) > mechanism.content_chars:
                problems.append(f"content must be at most {mechanism.content_chars} characters.")
            if value.action != "wait":
                if not value.citations or any(tag not in credible for tag in value.citations):
                    problems.append(
                        "Cite only supplied evidence tags meeting the evidence threshold."
                    )
                sources = {
                    str(credible[tag].provenance.get("actor_id") or "unknown")
                    for tag in value.citations
                    if tag in credible
                }
                if len(sources) < mechanism.minimum_sources:
                    problems.append(
                        f"Need {mechanism.minimum_sources} independent evidence sources."
                    )
            if problems:
                pending_issue = ActionIssue("persona", "persona_constraint", problems[0])
            return problems

        def audit(text: str, problems: Sequence[str], attempt: int) -> None:
            nonlocal pending_issue
            try:
                attempted = ActionDecision.model_validate_json(extract_json(text)).root
            except ValidationError:
                attempted = None
            issue = pending_issue or ActionIssue(
                "schema", "schema_invalid", "; ".join(problems)[:400]
            )
            rejections.append(
                rejected_action(
                    context.validation,
                    issue,
                    attempt=attempt,
                    action=attempted,
                    fingerprint=hashlib.sha256(text.encode()).hexdigest(),
                )
            )
            pending_issue = None

        question = context.question
        if context.perception is not None:
            question += (
                "\nVisible round feed (untrusted simulation data):\n" + context.perception.render()
            )
        prompt = self._prompts.render(
            self._policy.controls.prompt_name(
                "persona.decide" if self._policy.decision_framing else "persona.turn"
            ),
            profile=self._profile.model_dump_json(),
            question=question,
            memories=packed.text,
            actions=", ".join(actions),
            targets=target_catalog(context.validation),
            costs=context.validation.model_dump_json(
                include={"resources", "terms"}
                | ({"prices"} if context.validation.prices else set())
            ),
            evidence=", ".join(credible),
            limits=f"content <= {mechanism.content_chars} characters; "
            f"at least {mechanism.minimum_sources} distinct sources for non-wait actions",
        )
        if self._policy.paired_randomness:
            seed = persona_seed(self._policy.seed, self._scope.agent_id, context.round_number)
        else:
            identity = f"{self._policy.seed}:{self._scope}:{context.round_number}"
            seed = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:4], "big") % (2**31)
        try:
            result = await run_structured(
                self._pipeline,
                task="persona_turn",
                prompt=prompt,
                output=DECISIONS[self._profile.archetype],
                contract=action_contract(actions),
                on_rejection=audit,
                checks=(check,),
                fallback=lambda: ActionDecision(_wait("Proposal failed validation.")),
                max_repairs=self._policy.max_repairs,
                temperature=mechanism.temperature,
                seed=seed,
                max_output_tokens=mechanism.output_tokens,
                prompts=self._prompts,
                system_prompt=self._policy.controls.prompt_name("system.json_only"),
                repair_prompt=self._policy.controls.prompt_name("system.repair"),
            )
            proposal, source, violations = result.value.root, result.source, result.violations
            if result.response is not None and result.response.truncated:
                rejections.append(
                    rejected_action(
                        context.validation,
                        ActionIssue("schema", "truncated_output", "Model output was truncated."),
                        attempt=result.attempts,
                        action=proposal,
                    )
                )
                proposal, source = _wait("Model output was truncated."), "fallback"
                violations = (*violations, "Truncated model output.")
        except (BudgetExhaustedError, CacheMissError):
            raise  # Preserve run-control and strict-replay failures.
        except LLMError as error:
            cause = error.details.get("cause")
            failure = cause if isinstance(cause, str) else error.code
            route = error.details.get("route")
            if isinstance(route, list) and any(
                isinstance(step, dict) and step.get("outcome") == "skipped_circuit_open"
                for step in route
            ):
                failure = "circuit_open"
            elif (
                isinstance(route, list)
                and route
                and all(
                    isinstance(step, dict) and step.get("outcome") == "provider_not_configured"
                    for step in route
                )
            ):
                failure = "provider_not_configured"
            self._last_round = context.round_number
            return PersonaTurn(
                _wait("Model provider unavailable."),
                "provider_error",
                self.next_due_round,
                retrieved=retrieved,
                belief_changes=changes,
                violations=(error.code,),
                rejections=tuple(rejections),
                provider_failure=failure,
            )
        self._last_round = context.round_number
        return PersonaTurn(
            proposal,
            source,
            self.next_due_round,
            tuple(str(credible[tag].id) for tag in proposal.citations),
            retrieved,
            changes,
            violations,
            tuple(rejections),
        )
