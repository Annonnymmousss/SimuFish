"""Belief revision: how much one piece of evidence should move a conviction.

5.1 gave beliefs a schema — subject, predicate, object, confidence, evidence —
and a repository keyed on `(subject, predicate)` so revision is an *update* to a
held belief rather than a second opinion filed beside the first. This is the
arithmetic of that update, and PRD §7.4's formulation:

    confidence +/- alpha * trust(source) * evidence_strength

with alpha from the agent's skepticism trait, clamped, and with hysteresis so a
belief does not flap.

**Why hysteresis, and what flapping actually costs.** Evidence arrives every
round and points both ways. Without a dead band, a belief sitting near the middle
crosses it repeatedly: the agent's stance flips every round, a `belief_changed`
event fires every round, and the UI timeline — whose whole purpose is to show a
human *when* an agent changed its mind — becomes a strip of noise. Worse, the
agent's behaviour oscillates for reasons no observer can attribute to anything.

**How it is done without another column.** Textbook hysteresis needs the previous
*stance* stored, and the schema stores only a confidence. So the band is made
unreachable instead: a belief may not come to rest inside it. Evidence that would
leave confidence in the undecided zone leaves it at the near edge of the side it
is already on, and only evidence strong enough to carry it clear across the band
flips the stance. The stored confidence is then always a faithful stance, and the
transition threshold differs by direction of travel — which is what hysteresis
means.

**Trust here is the opposite judgement from trust in retrieval.** 6.3 measured
that weighting retrieval by "first-hand over reported" made ranking *worse*,
because most of what matters to an agent was said by someone else. For belief
revision the same signal is right: how much a claim should move my conviction
genuinely does depend on who told me. Same table, different question — and the
reason the two can disagree is that relevance and credibility are not the same
property.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal
from uuid import UUID

from app.domain.events import Event
from app.domain.memory import MAX_IMPORTANCE, Belief, Memory

#: The midpoint. Above it a belief is held, below it is disbelieved.
NEUTRAL = 0.5
#: Half-width of the undecided band around `NEUTRAL`. A belief cannot rest here,
#: so flipping stance costs at least this much movement in one step. 0.08 is
#: narrow enough that two pieces of ordinary evidence can still flip a belief and
#: wide enough that one cannot do it twice in two rounds.
HYSTERESIS_BAND = 0.08
#: Below this, a revision is not recorded at all. Evidence that moves a
#: conviction by less than two points is not worth a row's worth of churn or a
#: timeline marker.
MIN_STEP = 0.02
#: Confidence is clamped to this range rather than to [0, 1]: absolute certainty
#: is not something evidence can produce, and an agent at 1.0 can never be moved
#: by anything, which is indistinguishable from a bug.
MIN_CONFIDENCE = 0.05
MAX_CONFIDENCE = 0.95

#: How much one piece of evidence moves a credulous agent, and a skeptical one.
#: Skepticism is a trait in [0, 1]; alpha falls as it rises, so a skeptical agent
#: needs more evidence for the same movement. Phase 9 supplies the trait.
ALPHA_CREDULOUS = 0.30
ALPHA_SKEPTICAL = 0.08

#: What new evidence does to a belief. Mirrors 7.3's classification, because the
#: same classifier answers both questions — whether a memory contradicts a held
#: claim is exactly whether it should lower confidence in it.
Direction = Literal["supports", "contradicts"]


@dataclass(frozen=True)
class BeliefChange:
    """A revision, as the timeline and the report read it.

    Emitted rather than only logged: PRD §7.4 wants `belief_changed` on the
    timeline, and "this agent stopped believing Beta would hold the line at round
    8" is one of the few claims about a run a human can check at a glance.
    """

    agent_id: str
    round: int
    subject: str
    predicate: str
    object: str
    before: float
    after: float
    direction: Direction
    evidence_id: UUID
    reason: str
    #: Whether the agent's *stance* flipped, not merely its confidence. The
    #: timeline marks these differently: a conviction strengthening is a
    #: footnote, changing its mind is the story.
    stance_flipped: bool

    @property
    def event_type(self) -> str:
        return "belief_changed"

    @property
    def delta(self) -> float:
        return self.after - self.before

    def as_event(self, *, run_id: UUID, belief_id: UUID) -> Event:
        identity = f"{run_id}:{self.agent_id}:{belief_id}:{self.evidence_id}"
        return Event(
            id=sha256(identity.encode()).hexdigest(),
            round=self.round,
            actor_id=self.agent_id,
            type="system",
            visibility="private",
            summary=(
                f"Belief about {self.subject} {self.predicate} changed "
                f"from {self.before:.2f} to {self.after:.2f}."
            )[:400],
            payload={
                "event_type": self.event_type,
                "belief_id": str(belief_id),
                "subject": self.subject,
                "predicate": self.predicate,
                "object": self.object,
                "before": self.before,
                "after": self.after,
                "direction": self.direction,
                "evidence_memory_id": str(self.evidence_id),
                "reason": self.reason,
                "stance_flipped": self.stance_flipped,
            },
        )


def alpha_for(skepticism: float) -> float:
    """The learning rate for an agent with this much skepticism.

    Linear between the credulous and skeptical ends. Linear rather than
    something cleverer because there is nothing to calibrate it against yet —
    7.4's calibration check measures whether confidence tracks evidence, not
    whether the curve is the right shape, and a curve chosen for elegance would
    be a parameter nobody could defend.
    """
    bounded = max(0.0, min(1.0, skepticism))
    return ALPHA_CREDULOUS + bounded * (ALPHA_SKEPTICAL - ALPHA_CREDULOUS)


def evidence_strength(memory: Memory) -> float:
    """How much weight one memory carries as evidence.

    Importance, which the write path already scored per archetype (5.4). Reusing
    it rather than scoring evidence separately: "how much does this matter to
    this actor" and "how much should this move its convictions" are close enough
    that a second model call would be spending tokens to disagree with itself.
    """
    return memory.importance / MAX_IMPORTANCE


def held(confidence: float) -> bool:
    """Whether a belief at this confidence is held."""
    return confidence >= NEUTRAL


def step_for(trust: float, strength: float, skepticism: float = 0.5) -> float:
    """How far one piece of evidence would move a conviction, before clamping.

    Separated from `revise` because two different questions turn on it. *Could
    confidence move* depends on the clamps and the hysteresis band; *did this
    evidence carry any weight at all* depends only on this. A belief at the
    ceiling still accumulates evidence that counted; a claim from a source with
    no credibility is not evidence and must not inflate the count the
    calibration check reads.
    """
    return alpha_for(skepticism) * max(0.0, min(1.0, trust)) * max(0.0, min(1.0, strength))


def revise(
    confidence: float,
    *,
    direction: Direction,
    trust: float,
    strength: float,
    skepticism: float = 0.5,
    band: float = HYSTERESIS_BAND,
) -> float:
    """The new confidence after one piece of evidence.

    Movement *within* a side is always allowed; only **crossing** has to clear
    the band. Evidence that would cross without clearing it leaves the belief at
    a resting point just on its current side, from which the next comparable
    piece of evidence does clear it — so a flip costs two pieces of evidence
    rather than one, and flipping back costs two more.

    The first version applied the band to every result, not just to crossings,
    and froze beliefs solid: one at 0.55 met with contradicting evidence was
    pushed back to 0.55 every time, so no amount of evidence could ever move it.
    Hysteresis must slow a reversal down, not make it impossible, and that
    distinction is only visible by watching a sequence rather than a single step.
    """
    step = step_for(trust, strength, skepticism)
    if step < MIN_STEP:
        return confidence
    proposed = confidence + (step if direction == "supports" else -step)
    proposed = max(MIN_CONFIDENCE, min(MAX_CONFIDENCE, proposed))

    was_held = held(confidence)
    if held(proposed) == was_held:
        return proposed
    if abs(proposed - NEUTRAL) >= band:
        # Strong enough to carry the belief clear across the undecided zone.
        return proposed
    # Would cross without clearing: rest just on the current side. These two
    # points are the only places a belief sits while under pressure, and from
    # either of them one more comparable piece of evidence completes the flip.
    return NEUTRAL if was_held else NEUTRAL - MIN_STEP


def apply_evidence(
    belief: Belief,
    evidence: Memory,
    *,
    direction: Direction,
    trust: float,
    skepticism: float = 0.5,
    reason: str = "",
) -> tuple[Belief, BeliefChange | None]:
    """Revise a belief, returning it and the change — or `None` if nothing moved.

    **Evidence that carried weight is recorded even when confidence cannot
    move**, and the two halves of that sentence are different conditions. A
    belief at the 0.95 ceiling meeting more supporting evidence has nothing left
    to move, and the first version discarded the evidence entirely — so a belief
    with four supporting memories looked identical to one with two, and 7.4's
    calibration check, whose whole question is whether confidence is justified by
    evidence, could not see the difference. But a claim from a source with no
    credibility is not evidence at all, and recording it would inflate the same
    count in the other direction. So the test is whether the *step* had weight,
    not whether the confidence moved.

    A `BeliefChange` is still returned only on material movement: the timeline
    marks changes of mind, and a conviction that was already at the ceiling
    becoming no more certain is not one.
    """
    if evidence.id in belief.evidence_memory_ids:
        return belief, None
    before = belief.confidence
    strength = evidence_strength(evidence)
    carried_weight = step_for(trust, strength, skepticism) >= MIN_STEP
    after = revise(
        before,
        direction=direction,
        trust=trust,
        strength=strength,
        skepticism=skepticism,
    )
    moved = abs(after - before) >= MIN_STEP
    # Recorded when the evidence had weight, whether or not the confidence had
    # room to move. A claim from a source with no credibility is not evidence and
    # would inflate the count the calibration check reads.
    recorded = (
        _with_evidence(belief.evidence_memory_ids, evidence.id)
        if carried_weight
        else tuple(belief.evidence_memory_ids)
    )
    if not moved and recorded == tuple(belief.evidence_memory_ids):
        return belief, None

    updated = belief.model_copy(
        update={
            "confidence": after if moved else before,
            "evidence_memory_ids": recorded,
            "updated_round": evidence.round,
        }
    )
    if not moved:
        return updated, None
    change = BeliefChange(
        agent_id=belief.agent_id,
        round=evidence.round,
        subject=belief.subject,
        predicate=belief.predicate,
        object=belief.object,
        before=before,
        after=after,
        direction=direction,
        evidence_id=evidence.id,
        reason=reason or f"{direction} by a memory of importance {evidence.importance}",
        stance_flipped=held(before) != held(after),
    )
    return updated, change


def _with_evidence(existing: Sequence[UUID], new: UUID) -> tuple[UUID, ...]:
    """Append without duplicating: a replayed round offers the same evidence
    again, and counting it twice would make the belief look better supported than
    it is — which is exactly what the calibration check would then fail to spot.
    """
    if new in existing:
        return tuple(existing)
    return (*existing, new)


def calibration(beliefs: Sequence[Belief]) -> tuple[float, int]:
    """Spearman-style rank correlation between confidence and evidence count.

    7.4 asks whether high-confidence beliefs are the well-evidenced ones. A rank
    correlation rather than Pearson because neither quantity is linear in the
    other and the question is only about ordering: do the beliefs an agent is
    most sure of have the most behind them?

    Returns the coefficient and the number of beliefs it was computed over,
    because a correlation over three beliefs is not evidence of anything and the
    caller should be able to say so.
    """
    usable = list(beliefs)
    count = len(usable)
    if count < 2:
        return 0.0, count

    def ranks(values: Sequence[float]) -> list[float]:
        order = sorted(range(len(values)), key=lambda index: values[index])
        result = [0.0] * len(values)
        position = 0
        while position < len(order):
            stop = position
            while stop + 1 < len(order) and values[order[stop + 1]] == values[order[position]]:
                stop += 1
            # Tied values share the average of their ranks, or a corpus with many
            # identical confidences would produce a spurious correlation.
            average = (position + stop) / 2 + 1
            for index in range(position, stop + 1):
                result[order[index]] = average
            position = stop + 1
        return result

    confidences = ranks([belief.confidence for belief in usable])
    evidence = ranks([float(len(belief.evidence_memory_ids)) for belief in usable])
    mean_confidence = sum(confidences) / count
    mean_evidence = sum(evidence) / count
    covariance = sum(
        (first - mean_confidence) * (second - mean_evidence)
        for first, second in zip(confidences, evidence, strict=True)
    )
    spread = (
        sum((value - mean_confidence) ** 2 for value in confidences)
        * sum((value - mean_evidence) ** 2 for value in evidence)
    ) ** 0.5
    return (covariance / spread if spread else 0.0), count
