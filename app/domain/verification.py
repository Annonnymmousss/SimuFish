"""Cheap citation checks against authoritative receipts, before semantic judgment."""

import re
from collections.abc import Collection

from app.domain.reports import CitationEvidence, ReportClaim


def citation_errors(
    claim: ReportClaim,
    evidence: tuple[CitationEvidence, ...],
    *,
    as_of_round: int,
    roster: Collection[str],
    counterfactual: bool = False,
) -> tuple[str, ...]:
    errors = []
    if claim.round > as_of_round:
        errors.append("claim_after_observed_horizon")
    for citation in claim.citations:
        matches = [item for item in evidence if item.event_id == citation]
        if len(matches) != 1:
            errors.append(f"unresolved_or_ambiguous:{citation}")
            continue
        item = matches[0]
        if item.event.id != citation:
            errors.append(f"event_id_mismatch:{citation}")
        if item.event.round > claim.round or item.event.round > as_of_round:
            errors.append(f"future_event:{citation}")
    subjects = {item.event.actor_id for item in evidence}
    subjects.update(actor for item in evidence for actor in item.event.recipients)
    for item in evidence:
        for key in ("target", "buyer", "seller", "agent_id"):
            value = item.event.payload.get(key)
            if isinstance(value, dict):
                value = value.get("id")
            if isinstance(value, str) and value in roster:
                subjects.add(value)
    required = {
        actor
        for actor in roster
        if re.search(rf"(?<![\w]){re.escape(actor)}(?![\w])", claim.text, re.IGNORECASE)
    }
    if claim.actor_id is not None:
        if claim.actor_id not in roster:
            errors.append("unknown_claim_actor")
        required.add(claim.actor_id)
    if required - subjects:
        errors.append("actor_subject_mismatch")
    if counterfactual and not {"control", "treatment"} <= {item.condition for item in evidence}:
        # A None condition is not a control or treatment witness.
        errors.append("counterfactual_requires_both_conditions")
    return tuple(errors)
