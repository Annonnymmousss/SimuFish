"""Audit coverage must be complete; a measured counterexample differs from a failed run."""

from uuid import uuid4

import pytest
from app.agents.middleware import LLMPipeline
from app.agents.personas import AgentFactory, Mechanisms, RouterPolicy
from app.agents.prompts import PromptRegistry
from app.domain.audit import AuditClaim, PersonaControls, audit_matrix
from app.domain.experiments import repeat_seeds
from app.domain.robustness import (
    AuditCase,
    AuditObservation,
    AuditPlan,
    AuditRefs,
    classify,
    render_markdown,
)
from app.llm.registry import TASK_MODELS
from langchain_core.messages import AIMessage
from pydantic import ValidationError
from scripts.audit import scripted_plan

from tests.unit.test_llm_router import build_router
from tests.unit.test_personas import WAIT, MemoryHandle, context, profile


def cases(plan):
    return tuple(
        AuditCase(
            refs=AuditRefs(
                variant=v, control=uuid4(), calibration=uuid4(), holdout=uuid4(), treatment=uuid4()
            ),
            qualified=True,
            observations=tuple(
                AuditObservation(
                    claim=c.name, seed=seed, run_id=uuid4(), observed="10", supports=True
                )
                for c in plan.claims
                for seed in repeat_seeds(plan.run.seed, plan.repeats)
            ),
        )
        for v in audit_matrix()
    )


def test_matrix_has_all_one_factor_settings():
    matrix = audit_matrix()
    assert len(matrix) == len({v.name for v in matrix}) == 18
    assert {v.scheduler for v in matrix} == {"round_robin", "salience", "random"}
    assert {v.controls.prompt_variant for v in matrix} == {"original", "p1", "p2", "p3"}
    assert sum(v.axis == "retrieval" for v in matrix) == 10
    for v in matrix[1:]:
        changes = int(v.scheduler != "round_robin") + sum(
            value != PersonaControls().model_dump()[key]
            for key, value in v.controls.model_dump().items()
        )
        assert changes == 1


def test_every_seed_and_setting_required_for_robust_label():
    plan = scripted_plan()
    full = cases(plan)
    report = classify(plan, full, scope="scripted_controls")
    assert report.complete and all(f.label == "robust" for f in report.findings)
    partial = classify(plan, full[:-1], scope="scripted_controls")
    assert not partial.complete and all(f.label == "inconclusive" for f in partial.findings)
    bad = full[-1].model_copy(update={"qualified": False, "issues": ("incomplete run",)})
    assert all(
        f.label == "inconclusive" for f in classify(plan, (*full[:-1], bad), scope="live").findings
    )


def test_measured_counterexample_artifact_and_failed_calibration_not_artifact():
    plan = scripted_plan()
    baseline, changed, *_ = cases(plan)
    observation = changed.observations[0].model_copy(update={"supports": False, "observed": "-5"})
    changed = changed.model_copy(update={"observations": (observation, *changed.observations[1:])})
    report = classify(plan, (baseline, changed), scope="scripted_controls")
    assert [f.label for f in report.findings] == ["artifact", "inconclusive"]
    assert report.findings[0].counterexamples == (observation,)
    failed = changed.model_copy(update={"qualified": False})
    assert classify(plan, (baseline, failed), scope="live").findings[0].label == "inconclusive"
    text = render_markdown(report)
    assert "not evidence of real-model robustness" in text
    assert "Counterexample:" in text and "scripted_controls" in text


def test_invalid_audit_inputs_and_duplicate_cases_are_rejected():
    plan = scripted_plan()
    with pytest.raises(ValidationError):
        PersonaControls(retrieval_factors={"relevance": 1.21})
    with pytest.raises(ValidationError):
        AuditClaim(name="empty metric", kind="terminal_delta_positive")
    with pytest.raises(ValidationError):
        AuditPlan.model_validate({**plan.model_dump(), "claims": (plan.claims[0], plan.claims[0])})
    baseline = cases(plan)[0]
    with pytest.raises(ValueError, match="unique"):
        classify(plan, (baseline, baseline), scope="live")


@pytest.mark.parametrize("variant", ("p1", "p2", "p3"))
@pytest.mark.parametrize("framing", (False, True))
async def test_real_persona_uses_paraphrases_weights_caps_and_repair(variant, framing):
    requests = []

    async def capture(request, ctx, next_):
        requests.append(request)
        return await next_(request)

    router, _ = build_router(
        {TASK_MODELS["persona_turn"]: [AIMessage(content="invalid"), WAIT]},
        llm_mode="live",
        llm_failover=False,
    )
    factory = AgentFactory(LLMPipeline(router, [capture]))
    controls = PersonaControls(
        prompt_variant=variant,
        retrieval_factors={"relevance": 0.8},
        output_tokens_cap=1024,
        content_chars_cap=160,
    )
    policy = RouterPolicy(controls=controls, decision_framing=framing)
    memory = MemoryHandle()
    agent = factory.create(profile(verbosity=1, patience=0), memory, policy=policy)
    result = await agent.turn(context())
    assert result.proposal.action == "wait"
    assert len(requests) == 2
    assert memory.weights[0].relevance == pytest.approx(0.65 * 0.8)
    assert all(r.max_output_tokens == 1024 for r in requests)
    prompts = PromptRegistry()
    assert (
        requests[0]
        .messages[0]
        .content.startswith(
            prompts.get(f"system.json_only.{variant}").source.split("{contract}")[0]
        )
    )
    assert (
        requests[1]
        .messages[-1]
        .content.startswith(
            prompts.get(f"system.repair.{variant}")
            .source.split("{errors}")[0]
            .split("{contract}")[0]
        )
    )
    base = "persona.decide" if framing else "persona.turn"
    assert f"{base}.{variant}@" in requests[0].prompt_version
    assert Mechanisms.from_profile(profile(verbosity=1), policy).content_chars == 160
    assert Mechanisms.from_profile(profile(verbosity=1), RouterPolicy()).content_chars == 480


def test_paraphrases_preserve_contract_and_variables():
    prompts = PromptRegistry()
    prompts.validate_all()
    for base in ("persona.turn", "persona.decide", "system.json_only", "system.repair"):
        versions = {prompts.get(base).version}
        for variant in ("p1", "p2", "p3"):
            prompt = prompts.get(f"{base}.{variant}")
            assert prompt.variables == prompts.get(base).variables
            versions.add(prompt.version)
        assert len(versions) == 4


@pytest.mark.parametrize("weight", ("relevance", "recency", "importance", "social", "redundancy"))
@pytest.mark.parametrize("factor", (0.8, 1.2))
def test_each_retrieval_factor_changes_only_the_declared_coefficient(weight, factor):
    person = profile(herd_bias=0.7)
    original = Mechanisms.from_profile(person, RouterPolicy()).weights.model_dump()
    changed = Mechanisms.from_profile(
        person, RouterPolicy(controls=PersonaControls(retrieval_factors={weight: factor}))
    ).weights.model_dump()
    assert changed[weight] == pytest.approx(original[weight] * factor)
    assert {k: v for k, v in changed.items() if k != weight} == {
        k: v for k, v in original.items() if k != weight
    }


async def test_lower_content_cap_rejects_otherwise_valid_action():
    import json

    from tests.unit.test_personas import INVEST

    assert isinstance(INVEST.content, str)
    payload = json.loads(INVEST.content)
    payload["content"] = "x" * 161
    router, _ = build_router(
        {TASK_MODELS["persona_turn"]: [AIMessage(content=json.dumps(payload))]},
        llm_mode="live",
        llm_failover=False,
    )
    policy = RouterPolicy(max_repairs=0, controls=PersonaControls(content_chars_cap=160))
    agent = AgentFactory(LLMPipeline(router)).create(
        profile(verbosity=1, risk_tolerance=1), MemoryHandle(), policy=policy
    )
    result = await agent.turn(context())
    assert result.source == "fallback" and result.proposal.action == "wait"
    assert any("160 characters" in message for message in result.violations)


def test_duplicate_or_foreign_seeds_cannot_manufacture_robustness():
    plan = scripted_plan()
    full = cases(plan)
    damaged = full[-1].model_copy(
        update={
            "observations": tuple(o.model_copy(update={"seed": -1}) for o in full[-1].observations)
        }
    )
    assert all(
        f.label == "inconclusive"
        for f in classify(plan, (*full[:-1], damaged), scope="scripted_controls").findings
    )
