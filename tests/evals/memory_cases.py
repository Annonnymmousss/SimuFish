"""Frozen Phase 8 substrate. Loading validates labels; it does not score a model.

Phase 6's corpus and metric semantics deliberately remain independent. Readable
IDs are stable across machines; materialisation maps them into a caller's fresh
run namespace. No provider, embedding or database is needed to inspect labels.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid5

import yaml
from app.domain.events import Event, audience_for
from app.domain.memory import Memory, dedupe_key
from pydantic import BaseModel, ConfigDict, Field

CASES = Path(__file__).parent / "cases" / "memory_v1"
Split = Literal["dev", "test"]
Dimension = Literal["extraction", "multi_round", "temporal", "knowledge_updates", "abstention"]


class FixtureModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MemoryCase(FixtureModel):
    id: str
    agent: str
    event_id: str
    group: str
    split: Split
    round: int = Field(ge=1, le=20)
    text: str = Field(min_length=1, max_length=2000)
    importance: int = Field(ge=1, le=10)
    valid_from: int = Field(ge=1, le=20)
    valid_to: int | None
    superseded_by: str | None

    def eligible(self, agent: str, round_number: int) -> bool:
        return (
            self.agent == agent
            and self.round <= round_number
            and self.valid_from <= round_number
            and (self.valid_to is None or round_number < self.valid_to)
        )


class RoundCase(FixtureModel):
    round: int
    event_ids: tuple[str, ...]


class Corpus(FixtureModel):
    version: Literal["memory-v1"]
    origin: Literal["authored_reference_scenario"]
    round_count: Literal[20]
    agents: tuple[str, ...]
    rounds: tuple[RoundCase, ...]
    events: tuple[Event, ...]
    memories: tuple[MemoryCase, ...]


class QuestionScope(FixtureModel):
    id: str
    split: Split
    group: str
    agent: str
    round: int = Field(ge=1, le=20)
    rationale: str = Field(min_length=20)


class RetrievalCase(QuestionScope):
    query: str = Field(min_length=10)
    relevant: dict[str, Literal[1, 2]]
    forbidden: tuple[str, ...]


class AbilityCase(QuestionScope):
    dimension: Dimension
    question: str = Field(min_length=10)
    answer: str | None
    evidence: tuple[str, ...]
    abstention_reason: (
        Literal[
            "private_evidence",
            "future_evidence",
            "missing_fact",
            "unknown_identifier",
            "unsupported_cause",
        ]
        | None
    )


class RetrievalFile(FixtureModel):
    probes: tuple[RetrievalCase, ...]


class AbilityFile(FixtureModel):
    questions: tuple[AbilityCase, ...]


class MemorySuite(FixtureModel):
    corpus: Corpus
    probes: tuple[RetrievalCase, ...]
    questions: tuple[AbilityCase, ...]

    def validate_labels(self) -> None:
        """Fail closed on leakage, broken provenance or impossible gold labels."""
        c = self.corpus
        memories = {m.id: m for m in c.memories}
        events = {e.id: e for e in c.events}
        if len(memories) != len(c.memories) or len(events) != len(c.events):
            raise ValueError("duplicate corpus IDs")
        if len(set(c.agents)) != len(c.agents) or len(c.agents) != 4:
            raise ValueError("expected four distinct agents")
        if [r.round for r in c.rounds] != list(range(1, 21)):
            raise ValueError("expected ordered rounds 1..20")
        scheduled = [eid for r in c.rounds for eid in r.event_ids]
        if Counter(scheduled) != Counter(events.keys()):
            raise ValueError("round schedule must contain every event exactly once")
        for r in c.rounds:
            if not r.event_ids or any(events[eid].round != r.round for eid in r.event_ids):
                raise ValueError("event round differs from schedule")
        splits: dict[str, str] = {}

        def split_group(group: str, split: str) -> None:
            if splits.setdefault(group, split) != split:
                raise ValueError(f"split leakage in fact family {group}")

        for m in c.memories:
            e = events.get(m.event_id)
            if e is None or m.agent not in audience_for(e, c.agents):
                raise ValueError(f"invalid source audience: {m.id}")
            if m.round != e.round or m.valid_from != m.round or m.text != e.summary:
                raise ValueError(f"source/observation mismatch: {m.id}")
            split_group(m.group, m.split)
            if m.valid_to is not None and m.valid_to <= m.valid_from:
                raise ValueError("empty validity interval")
            if m.superseded_by is not None:
                successor = memories.get(m.superseded_by)
                if (
                    successor is None
                    or successor.agent != m.agent
                    or successor.group != m.group
                    or successor.round != m.valid_to
                ):
                    raise ValueError("invalid replacement chain")
            elif m.valid_to is not None:
                raise ValueError("closed fact needs replacement")
        expected_observations = {(e.id, a) for e in c.events for a in audience_for(e, c.agents)}
        if Counter((m.event_id, m.agent) for m in c.memories) != Counter(expected_observations):
            raise ValueError("source audience observations are missing or duplicated")
        if len(self.probes) < 40 or Counter(q.dimension for q in self.questions) != dict.fromkeys(
            ("extraction", "multi_round", "temporal", "knowledge_updates", "abstention"), 10
        ):
            raise ValueError("insufficient dimension/probe coverage")
        ids = [q.id for q in (*self.probes, *self.questions)]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate question IDs")
        all_questions: list[RetrievalCase | AbilityCase] = [*self.probes, *self.questions]
        for q in all_questions:
            if q.agent not in c.agents:
                raise ValueError("unknown question agent")
            split_group(q.group, q.split)
            evidence = tuple(q.relevant) if isinstance(q, RetrievalCase) else q.evidence
            if len(set(evidence)) != len(evidence):
                raise ValueError("duplicate evidence")
            for mid in evidence:
                gold = memories.get(mid)
                if gold is None or not gold.eligible(q.agent, q.round):
                    raise ValueError(f"ineligible gold evidence: {q.id}/{mid}")
                split_group(gold.group, q.split)
            if isinstance(q, RetrievalCase):
                if any(mid not in memories for mid in q.forbidden):
                    raise ValueError("unknown forbidden memory")
                if set(q.forbidden) & set(evidence):
                    raise ValueError("forbidden gold overlap")
            else:
                abstain = q.dimension == "abstention"
                if abstain:
                    if q.answer is not None or evidence or q.abstention_reason is None:
                        raise ValueError("abstention must have no answer/evidence and explain why")
                elif not q.answer or not evidence or q.abstention_reason is not None:
                    raise ValueError("answerable question needs answer and evidence")
        if {p.split for p in self.probes} != {"dev", "test"}:
            raise ValueError("both retrieval splits are required")
        if {q.split for q in self.questions} != {"dev", "test"}:
            raise ValueError("both ability splits are required")

    def materialize(self, run_id: UUID) -> dict[str, Memory]:
        """Domain rows ready for the future runner to insert and embed normally."""
        self.validate_labels()
        return {
            m.id: Memory(
                id=uuid5(run_id, m.id),
                run_id=run_id,
                agent_id=m.agent,
                kind="observation",
                text=m.text,
                importance=m.importance,
                round=m.round,
                source_event_ids=(m.event_id,),
                provenance={
                    "fixture": m.id,
                    "dataset": self.corpus.version,
                    "actor_id": next(e.actor_id for e in self.corpus.events if e.id == m.event_id),
                },
                valid_from=m.valid_from,
                valid_to=m.valid_to,
                superseded_by=uuid5(run_id, m.superseded_by) if m.superseded_by else None,
                dedupe_key=dedupe_key(m.agent, (m.event_id,), m.text),
            )
            for m in self.corpus.memories
        }


def load_suite(directory: Path = CASES) -> MemorySuite:
    manifest = json.loads((directory / "manifest.json").read_text())
    names = {"golden_run.yaml", "retrieval_probes.yaml", "ability_questions.yaml"}
    if manifest["version"] != "memory-v1" or set(manifest["sha256"]) != names:
        raise ValueError("invalid freeze manifest")
    for name in sorted(names):
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != manifest["sha256"][name]:
            raise ValueError(f"frozen fixture changed: {name}")
    corpus = Corpus.model_validate(yaml.safe_load((directory / "golden_run.yaml").read_text()))
    probes = RetrievalFile.model_validate(
        yaml.safe_load((directory / "retrieval_probes.yaml").read_text())
    ).probes
    questions = AbilityFile.model_validate(
        yaml.safe_load((directory / "ability_questions.yaml").read_text())
    ).questions
    suite = MemorySuite(corpus=corpus, probes=probes, questions=questions)
    suite.validate_labels()
    return suite
