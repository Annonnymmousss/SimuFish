"""Connect scheduling and perception to isolated persona proposals for one round."""

from collections.abc import Callable, Mapping

from app.agents.graph.deliberation import BranchInput, build_deliberation_graph, initial_state
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, RouterPolicy, TurnContext
from app.domain.audit import PersonaControls
from app.domain.deliberation import AgentDeliberation, DeliberationBatch
from app.domain.events import Event, audience_for
from app.domain.memory import MemoryScope
from app.domain.perception import PerceptionConfig
from app.domain.referee import (
    RefereeConfig,
    RefereeState,
    RoundRequest,
    RuleEngine,
    Submission,
    action_context,
)
from app.domain.scheduling import Schedule, patience_cadence
from app.domain.world import ActionName
from app.memory.persona import PersonaMemory
from app.services.perception import PerceptionService

type MemoryFactory = Callable[[MemoryScope], PersonaMemory]


class DeliberationService:
    def __init__(
        self,
        pipeline: LLMPipeline,
        memory_for: MemoryFactory,
        *,
        perception_config: PerceptionConfig | None = None,
        policy: RouterPolicy | None = None,
    ) -> None:
        self._pipeline = pipeline
        self._memory_for = memory_for
        self._perception_config = perception_config or PerceptionConfig()
        self._policy = policy or RouterPolicy()

    @property
    def policy(self) -> RouterPolicy:
        return self._policy

    @property
    def perception_config(self) -> PerceptionConfig:
        return self._perception_config

    async def deliberate(
        self,
        run: RefereeConfig,
        snapshot: RefereeState,
        schedule: Schedule,
        *,
        action_risks: Mapping[str, Mapping[ActionName, float]],
        last_action_rounds: Mapping[str, int] | None = None,
        questions: Mapping[str, str] | None = None,
        paired_randomness: bool = False,
        persona_controls: PersonaControls | None = None,
    ) -> DeliberationBatch:
        # Clone before awaiting: callers and sibling branches own no shared mutable
        # profiles, resources, feed payloads, questions or risk dictionaries.
        run_json, state_json = run.model_dump_json(), snapshot.model_dump_json()
        run = RefereeConfig.model_validate_json(run_json)
        snapshot = RefereeState.model_validate_json(state_json)
        schedule = Schedule.model_validate_json(schedule.model_dump_json())
        history = dict(last_action_rounds or {})
        questions = dict(questions or {})
        risks = {a: dict(values) for a, values in action_risks.items()}
        active = [s.agent_id for s in schedule.selections]
        profiles = {p.agent_id: p for p in run.world.agent_profiles}
        if run.run_id != snapshot.run_id or schedule.round_number != snapshot.round_number + 1:
            raise ValueError("deliberation requires this run's next-round snapshot/schedule")
        if schedule.seed != run.seed:
            raise ValueError("scheduler seed must match the run seed")
        if len(active) > schedule.active_set_size or len(set(active)) != len(active):
            raise ValueError("schedule exceeds its cap or selects an agent twice")
        if (set(active) | set(history) | set(questions) | set(risks)) - profiles.keys():
            raise ValueError("deliberation inputs name an agent outside the run")
        for actor, last in history.items():
            if (
                isinstance(last, bool)
                or not isinstance(last, int)
                or not 1 <= last < schedule.round_number
            ):
                raise ValueError("action history must precede the requested round")
            if (
                actor in active
                and last + patience_cadence(profiles[actor].traits.get("patience", 0.5))
                > schedule.round_number
            ):
                raise ValueError("scheduled agent is still in patience cooldown")
        policy = self._policy.model_copy(
            update={
                "seed": run.seed,
                "paired_randomness": paired_randomness,
                "controls": persona_controls or self._policy.controls,
            }
        )

        async def turn(state: BranchInput) -> AgentDeliberation:
            branch_run = RefereeConfig.model_validate_json(run_json)
            branch_snapshot = RefereeState.model_validate_json(state_json)
            actor = state["agent_id"]
            profile = next(p for p in branch_run.world.agent_profiles if p.agent_id == actor)
            scope = MemoryScope(run_id=branch_run.run_id, agent_id=actor)
            perception = await PerceptionService(
                self._pipeline, config=self._perception_config
            ).for_agent(
                branch_run, branch_snapshot, agent_id=actor, last_action_round=history.get(actor)
            )
            memory = self._memory_for(scope)
            if memory.scope != scope:
                raise ValueError("memory capability belongs to another run or agent")
            validation = action_context(branch_run, branch_snapshot, actor, state["round_number"])
            # The prompt's event target catalog is bounded by the actual recent
            # feed, not every historical visible event or the shared raw log.
            recent_ids = {e.id for e in perception.recent}
            validation = validation.model_copy(
                update={
                    "events": tuple(
                        Event.model_validate(e.model_dump(exclude={"payload"}))
                        for e in branch_snapshot.events
                        if e.id in recent_ids
                        and (history.get(actor) or 0) <= e.round < state["round_number"]
                        and actor in audience_for(e, branch_run.world.agent_ids)
                    )
                }
            )
            agent = AgentFactory(
                self._pipeline, legal_checker=RuleEngine(branch_run, branch_snapshot, actor)
            ).create(profile, memory, policy=policy)
            result = await agent.turn(
                TurnContext(
                    round_number=state["round_number"],
                    question=questions.get(
                        actor, "Choose your next action using your goals and visible evidence."
                    ),
                    perception=perception,
                    action_risks=risks.get(actor, {}),
                    validation=validation,
                )
            )
            return AgentDeliberation(
                agent_id=actor,
                round_number=state["round_number"],
                proposal=result.proposal,
                source=result.source,
                next_due_round=result.next_due_round,
                evidence_ids=result.evidence_ids,
                retrieved=result.retrieved,
                rejections=result.rejections,
                error_code=result.provider_failure
                or (result.source if result.source in {"fallback", "not_due"} else None),
            )

        graph = build_deliberation_graph(turn)
        result = await graph.ainvoke(
            initial_state(
                run_id=run.run_id, round_number=schedule.round_number, active_agents=active
            )
        )
        turns = tuple(AgentDeliberation.model_validate(t) for t in result["batch"])
        return DeliberationBatch(
            request=RoundRequest(
                run_id=run.run_id,
                round_number=schedule.round_number,
                actions=tuple(Submission(agent_id=t.agent_id, action=t.proposal) for t in turns),
            ),
            turns=turns,
        )
