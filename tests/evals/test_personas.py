"""One real persona proposal, recorded through LLMPipeline and replayed without keys."""

from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, RouterPolicy
from app.domain.actions import Invest, validate_action

from tests.unit.test_personas import MemoryHandle, context, profile


async def test_persona_proposal_contract(pipeline: LLMPipeline) -> None:
    persona = profile(skepticism=0.2, risk_tolerance=0.8, verbosity=0.3)
    agent = AgentFactory(pipeline).create(
        persona,
        MemoryHandle(),
        policy=RouterPolicy(seed=91),
    )
    state = context(risk=0.4)
    result = await agent.turn(state)
    assert validate_action(result.proposal, persona, state.validation).accepted
    assert result.source in {"model", "repair"}, result.violations
    assert result.proposal.action in {"wait", "invest"}
    assert len(result.proposal.content) <= agent.mechanisms.content_chars
    if result.proposal.action == "invest":
        assert isinstance(result.proposal, Invest)
        assert result.evidence_ids
        assert result.proposal.target.id == "Beta Payroll"
