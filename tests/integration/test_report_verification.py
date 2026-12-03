"""Persist real receipt audits, apply Critic dispositions and publish stable results."""

import json
from uuid import uuid4

import httpx
import pytest
from app.agents.reporting import render_report
from app.core.errors import ConflictError
from app.domain.reports import SECTIONS, AnalystReport, EventReference, ReportClaim, ReportSection
from app.infra.models import AnalysisReportRow
from app.infra.repositories.reports import ReportRepository
from app.llm.errors import CacheMissError
from app.llm.registry import TASK_MODELS
from app.services.repeats import RepeatService
from app.services.report_verification import ReportVerificationService

from tests.integration import test_run_controls
from tests.integration.test_analyst import completed
from tests.integration.test_divergence import PriceTurns, condition, run_all
from tests.integration.test_reports import app_for
from tests.unit.test_report_verification import CriticCaller

env = test_run_controls.env


def draft_for(source, *, changes=None, kinds=("fact",), section_name="summary", models=None):
    event = source.trace[0].snapshot.result.events[0]
    claims = tuple(
        ReportClaim.model_validate(
            {
                "text": event.summary,
                "citations": [event.id],
                "round": event.round,
                "actor_id": event.actor_id,
                "confidence": 0.9,
                "kind": kind,
                **(changes or {}),
            }
        )
        for kind in kinds
    )
    return AnalystReport(
        run_ids=(source.run.run_id,),
        as_of_round=source.final_state.round_number,
        sections=tuple(
            ReportSection(
                name=name,
                claims=claims if name == section_name else (),
                abstention="" if name == section_name else "No evidence for this section.",
                status="draft",
                tool_calls=1,
                generator_models=models if models is not None else (TASK_MODELS["report"],),
            )
            for name in SECTIONS
        ),
        citation_sources=(EventReference(run_id=source.run.run_id, event_id=event.id),),
    )


async def test_policy_score_includes_dropped_claims_and_survives_reload(env):
    runs, source = await completed(env)
    draft = draft_for(source, kinds=("fact", "inference", "speculation"))

    class PolicyCaller(CriticCaller):
        async def complete(self, task, request, **kwargs):
            verdict = ("supported", "partially", "unsupported")[len(self.requests)]
            self.text = json.dumps(
                {
                    "verdict": verdict,
                    "reason": (
                        "The receipt supports an observation but does not establish a consequence."
                    ),
                }
            )
            return await super().complete(task, request, **kwargs)

    caller = PolicyCaller()
    result = await ReportVerificationService(runs, caller).verify(draft)
    assert result.verified and result.groundedness_score == pytest.approx(1 / 3)
    assert [r.disposition for r in result.reviews] == ["kept", "demoted", "dropped"]
    assert [c.kind for c in result.sections[0].claims] == ["fact", "speculation"]
    assert "1 claim(s) omitted" in result.sections[0].abstention
    assert all(r.critic_family != "gemini" for r in result.reviews)
    assert "Groundedness: 0.333" in render_report(result)
    assert result.id and result.created_at
    reloaded = await ReportVerificationService(runs, CriticCaller()).get(
        source.run.run_id, result.id
    )
    assert reloaded == result
    async with runs.db.session() as session:
        row = await session.get(AnalysisReportRow, result.id)
        assert row is not None
        assert row.groundedness_score == pytest.approx(1 / 3)
        assert row.draft["sections"][0]["claims"][2]["kind"] == "speculation"
    with pytest.raises(ConflictError, match="original draft"):
        await ReportVerificationService(runs, caller).verify(result)
    washed = result.model_dump()
    washed.update(id=uuid4(), reviews=result.reviews[:1], groundedness_score=1)
    washed["sections"][0]["claims"] = result.sections[0].claims[:1]
    washed_report = AnalystReport.model_validate(washed)
    async with runs.db.session() as session:
        with pytest.raises(ValueError, match="every original submitted claim"):
            await ReportRepository(session, source.run.run_id).add(draft, washed_report)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(runs)), base_url="http://test"
    ) as client:
        url = f"/api/v1/runs/{source.run.run_id}/reports/{result.id}"
        response = await client.get(url)
        assert response.status_code == 200
        assert response.json()["report"] == result.model_dump(mode="json")
        assert (await client.get(f"/api/v1/runs/{uuid4()}/reports/{result.id}")).status_code == 404
    assert len(caller.requests) == 3
    await runs.close()


@pytest.mark.parametrize(
    "changes",
    [
        {"citations": ["invented"]},
        {"round": 0},
        {"round": 4},
        {"actor_id": "unrelated"},
        {"text": "regulator did this"},
    ],
)
async def test_invalid_claims_are_dropped_before_critic(env, changes):
    runs, source = await completed(env)
    caller = CriticCaller()
    result = await ReportVerificationService(runs, caller).verify(
        draft_for(source, changes=changes)
    )
    assert not caller.requests and not result.sections[0].claims
    assert result.reviews[0].errors and result.reviews[0].disposition == "dropped"
    assert result.groundedness_score == 0 and result.verified
    await runs.close()


async def test_one_sided_counterfactual_is_not_reviewed_as_a_comparison(env):
    runs, source = await completed(env)
    caller = CriticCaller()
    result = await ReportVerificationService(runs, caller).verify(
        draft_for(source, section_name="counterfactual")
    )
    assert "counterfactual_requires_both_conditions" in result.reviews[0].errors
    assert not caller.requests
    await runs.close()


@pytest.mark.parametrize(
    "options",
    [
        {"model": TASK_MODELS["report"]},
        {"text": "malformed"},
        {"truncated": True},
    ],
)
async def test_failed_or_same_family_critic_cannot_publish_supported_claims(env, options):
    runs, source = await completed(env)
    result = await ReportVerificationService(runs, CriticCaller(**options)).verify(
        draft_for(source)
    )
    assert not result.verified and result.verification_status == "incomplete"
    assert result.groundedness_score is None and not result.sections[0].claims
    assert result.reviews[0].verdict == "unreviewed"
    await runs.close()


async def test_missing_model_provenance_and_cache_miss_are_not_success(env):
    runs, source = await completed(env)
    result = await ReportVerificationService(runs, CriticCaller()).verify(
        draft_for(source, models=())
    )
    assert result.verification_status == "incomplete" and result.groundedness_score is None

    class MissingCaller(CriticCaller):
        async def complete(self, task, request, **kwargs):
            raise CacheMissError("no recorded verdict", model=TASK_MODELS["critic"])

    with pytest.raises(CacheMissError):
        await ReportVerificationService(runs, MissingCaller()).verify(draft_for(source))
    await runs.close()


async def test_counterfactual_checks_use_qualified_control_and_treatment_membership(env):
    runs = test_run_controls.manager(env, PriceTurns())
    repeats = RepeatService(runs)
    control = await condition(repeats)
    calibration = await condition(repeats, parent=control.id)
    treatment = await condition(repeats, parent=control.id, treatment=True)
    await run_all(runs, control, calibration, treatment)
    source = await runs.report(treatment.members[0].run_id)
    other = await runs.report(control.members[0].run_id)
    a = other.trace[1].snapshot.result.events[0]
    b = source.trace[1].snapshot.result.events[0]
    draft = draft_for(
        source,
        section_name="counterfactual",
        changes={
            "text": "Both conditions contain committed observations.",
            "actor_id": None,
            "citations": (a.id, b.id),
            "round": 2,
        },
    )
    data = draft.model_dump()
    data.update(
        run_ids=(source.run.run_id, other.run.run_id),
        citation_sources=(
            EventReference(run_id=source.run.run_id, event_id=b.id),
            EventReference(run_id=other.run.run_id, event_id=a.id),
        ),
    )
    draft = AnalystReport.model_validate(data)
    caller = CriticCaller(
        text=json.dumps(
            {
                "verdict": "supported",
                "reason": (
                    "Both supplied receipts are committed observations "
                    "of their respective conditions."
                ),
            }
        )
    )
    invalid = await ReportVerificationService(runs, caller).verify(draft)
    assert not caller.requests and invalid.groundedness_score == 0
    valid = await ReportVerificationService(runs, caller).verify(
        draft, comparison=(treatment.id, calibration.id)
    )
    assert valid.verified and valid.groundedness_score == 1
    assert {e.condition for e in valid.reviews[0].evidence} == {"control", "treatment"}
    assert {e.run_id for e in valid.reviews[0].evidence} == {source.run.run_id, other.run.run_id}
    await runs.close()
