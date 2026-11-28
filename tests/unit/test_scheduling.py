"""Scheduling invariants over complete runs, adversarial scores and restart replay."""

import random

import pytest
from app.agents.personas import Mechanisms, RouterPolicy
from app.domain.population import PopulationConfig, generate_population
from app.domain.scheduling import (
    Schedule,
    Scheduler,
    SchedulerAgent,
    SchedulerConfig,
    patience_cadence,
)
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError


def roster(count=16, *, patience=0.0):
    return [SchedulerAgent(agent_id=f"agent-{i:02}", patience=patience) for i in range(count)]


def advance(agents, schedule):
    selected = {s.agent_id for s in schedule.selections}
    return [
        a.model_copy(update={"last_selected_round": schedule.round_number})
        if a.agent_id in selected
        else a
        for a in agents
    ]


def ids(schedule):
    return [s.agent_id for s in schedule.selections]


def test_round_robin_cycles_entire_roster_before_repeating():
    agents = roster()
    scheduler = Scheduler(SchedulerConfig())
    turns = []
    for round_number in range(1, 9):
        schedule = scheduler.select(agents, round_number=round_number)
        turns.append(ids(schedule))
        agents = advance(agents, schedule)
    assert turns[:4] == turns[4:]
    assert len({agent_id for turn in turns[:4] for agent_id in turn}) == 16
    assert turns[0] == [a.agent_id for a in roster(4)]


def test_salience_uses_relevance_and_patience_with_fairness_override():
    agents = [
        SchedulerAgent(agent_id=f"a{i}", relevance=1 if i < 4 else 0, patience=0) for i in range(8)
    ]
    scheduler = Scheduler(SchedulerConfig(policy="salience", max_wait_rounds=3))
    first = scheduler.select(agents, round_number=1)
    assert ids(first) == ["a0", "a1", "a2", "a3"]
    assert {s.reason for s in first.selections} == {"salience"}
    second = scheduler.select(advance(agents, first), round_number=2)
    assert ids(second) == ["a4", "a5", "a6", "a7"]
    assert {s.reason for s in second.selections} == {"fairness"}
    assert all(s.waited_rounds == 2 and s.score == 0 for s in second.selections)
    varied = [SchedulerAgent(agent_id=f"p{i}", relevance=1, patience=i / 7) for i in range(8)]
    assert ids(Scheduler(SchedulerConfig(policy="salience")).select(varied, round_number=1)) == [
        "p0",
        "p1",
        "p2",
        "p3",
    ]


def test_random_is_seeded_order_independent_and_does_not_touch_global_rng():
    agents = roster(32)
    config = SchedulerConfig(policy="random", max_wait_rounds=12)
    before = random.getstate()
    a = Scheduler(config).select(agents, round_number=1)
    assert a == Scheduler(config).select(list(reversed(agents)), round_number=1)
    assert random.getstate() == before
    assert ids(a) != ids(
        Scheduler(config.model_copy(update={"seed": 8})).select(agents, round_number=1)
    )
    assert ids(a) != ids(Scheduler(config).select(agents, round_number=2))


def test_patience_cooldown_can_leave_the_active_set_underfilled():
    agents = roster(4, patience=1)
    scheduler = Scheduler(SchedulerConfig())
    first = scheduler.select(agents, round_number=1)
    agents = advance(agents, first)
    for round_number in range(2, 6):
        result = scheduler.select(agents, round_number=round_number)
        assert not result.selections
        assert result.cooling_down == tuple(a.agent_id for a in agents)
    assert len(scheduler.select(agents, round_number=6).selections) == 4


@pytest.mark.parametrize("policy", ["round_robin", "salience", "random"])
def test_restart_replays_same_selection_and_reasons_without_mutation(policy):
    scheduler = Scheduler(SchedulerConfig(policy=policy))
    agents = roster()
    for round_number in range(1, 8):
        schedule = scheduler.select(agents, round_number=round_number)
        agents = advance(agents, schedule)
    saved_agents = [a.model_dump_json() for a in agents]
    expected = scheduler.select(agents, round_number=8)
    resumed = Scheduler(SchedulerConfig.model_validate_json(scheduler.config.model_dump_json()))
    restored = [SchedulerAgent.model_validate_json(a) for a in saved_agents]
    assert resumed.select(restored, round_number=8) == expected
    assert Schedule.model_validate_json(expected.model_dump_json()) == expected
    assert [a.model_dump_json() for a in agents] == saved_agents


@given(
    count=st.integers(4, 64),
    size=st.integers(4, 6),
    seed=st.integers(0, 2**32),
    policy=st.sampled_from(["round_robin", "salience", "random"]),
)
@settings(max_examples=100, deadline=None)
def test_no_starvation_or_early_reactivation_over_100_rounds(count, size, seed, policy):
    # High relevance keeps trying to monopolize salience; patience spans all cadences.
    agents = [
        SchedulerAgent(agent_id=f"a{i:02}", patience=(i % 5) / 4, relevance=float(i < size))
        for i in range(count)
    ]
    gap = max(patience_cadence(a.patience) for a in agents) + (count + size - 1) // size - 1
    scheduler = Scheduler(
        SchedulerConfig(policy=policy, active_set_size=size, max_wait_rounds=gap, seed=seed)
    )
    for round_number in range(1, 101):
        schedule = scheduler.select(agents, round_number=round_number)
        assert len(set(ids(schedule))) == len(schedule.selections) <= size
        selected = set(ids(schedule))
        for a in agents:
            age = round_number - (a.last_selected_round or 0)
            assert age <= gap
            if a.agent_id in selected and a.last_selected_round is not None:
                assert age >= patience_cadence(a.patience)
        agents = advance(agents, schedule)


def test_profiles_share_the_persona_runtime_cadence():
    for profile in generate_population(PopulationConfig()).profiles:
        candidate = SchedulerAgent.from_profile(profile, relevance=0.7)
        mechanism = Mechanisms.from_profile(profile, RouterPolicy())
        assert patience_cadence(candidate.patience) == mechanism.cadence_rounds
        assert candidate.agent_id == profile.agent_id
        assert candidate.relevance == 0.7


@pytest.mark.parametrize("size", [3, 7, True])
def test_invalid_active_set_sizes_fail(size):
    with pytest.raises(ValidationError):
        SchedulerConfig(active_set_size=size)


@pytest.mark.parametrize("value", [-0.1, 1.1, float("nan"), float("inf")])
def test_invalid_trait_or_score_fails(value):
    for field in ("patience", "relevance"):
        with pytest.raises(ValidationError):
            SchedulerAgent(agent_id="a", **{field: value})


def test_impossible_fairness_window_fails_before_selecting():
    with pytest.raises(ValueError, match="at least 8"):
        Scheduler(SchedulerConfig(max_wait_rounds=7)).select(roster(patience=1), round_number=1)


@pytest.mark.parametrize("round_number", [0, -1, True, 1.5])
def test_invalid_round_rejected(round_number):
    with pytest.raises(ValueError, match="positive integer"):
        Scheduler(SchedulerConfig()).select(roster(), round_number=round_number)


def test_inconsistent_roster_and_history_fail_closed():
    scheduler = Scheduler(SchedulerConfig())
    for agents in ([], [SchedulerAgent(agent_id="same")] * 2):
        with pytest.raises(ValueError, match="nonempty roster with unique"):
            scheduler.select(agents, round_number=1)
    with pytest.raises(ValueError, match="precede"):
        scheduler.select([SchedulerAgent(agent_id="a", last_selected_round=2)], round_number=2)
    with pytest.raises(ValueError, match="already violates"):
        scheduler.select(roster(), round_number=9)
