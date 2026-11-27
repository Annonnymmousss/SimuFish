"""One real persona proposal, recorded through LLMPipeline and replayed without keys."""

from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, RouterPolicy

from tests.unit.test_personas import MemoryHandle, context, profile


async def test_persona_proposal_contract(pipeline: LLMPipeline) -> None:
    agent = AgentFactory(pipeline).create(
        profile(skepticism=0.2, risk_tolerance=0.8, verbosity=0.3),
        MemoryHandle(),
        policy=RouterPolicy(seed=91),
    )
    result = await agent.turn(context(risk=0.4))
    assert result.source in {"model", "repair"}, result.violations
    assert result.proposal.action in {"wait", "invest"}
    assert len(result.proposal.content) <= agent.mechanisms.content_chars
    if result.proposal.action == "invest":
        assert result.evidence_ids
