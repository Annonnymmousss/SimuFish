"""Answer prompts cannot see gold labels or inadmissible evidence."""

from uuid import uuid4

import pytest
from app.llm.base import ChatResponse, Usage
from app.llm.errors import CacheMissError, LLMError
from app.memory.retrieval import Retrieved
from scripts.eval_memory import CheckedReranker

from tests.evals.memory_cases import load_suite
from tests.evals.memory_runner import PipelineAnswerer, evaluate_variant, observe


@pytest.fixture(scope="module")
def suite():
    return load_suite()


@pytest.fixture
def rows(suite):
    return suite.materialize(uuid4())


def observation(suite, rows, labels, agent="buyer1", round_number=20):
    return observe(
        suite,
        rows,
        [rows[label] for label in labels],
        agent=agent,
        round_number=round_number,
        retrieval_ms=5.0,
    )


def test_database_assigned_metadata_does_not_change_evidence(suite, rows):
    row = rows["beta_price_v3_buyer1"]
    persisted = row.model_copy(update={"embedding_model": "test", "access_count": 2})
    obs = observe(suite, rows, [persisted], agent="buyer1", round_number=20, retrieval_ms=5)
    assert not obs.violations
    assert obs.packed_ids == ("beta_price_v3_buyer1",)
    assert obs.tokens > 1


def test_prompt_tags_and_text_are_stable_across_database_runs(suite, rows):
    labels = ["beta_price_v3_buyer1", "support_v3_buyer1"]
    first = observation(suite, rows, labels)
    second = observation(suite, suite.materialize(uuid4()), labels)
    assert first.context == second.context
    assert first.tag_ids == second.tag_ids
    assert first.tokens == second.tokens


@pytest.mark.parametrize(
    "label,agent,round_number",
    [
        ("floor_v3_seller1", "buyer1", 20),
        ("beta_price_v3_buyer1", "buyer1", 3),
        ("beta_price_v1_buyer1", "buyer1", 20),
    ],
)
def test_private_future_and_stale_rows_never_reach_answer_prompt(
    suite, rows, label, agent, round_number
):
    obs = observation(suite, rows, [label], agent, round_number)
    assert obs.violations == (label,)
    assert obs.packed_ids == ()
    assert obs.context == ""


def test_tampered_text_is_reported_and_not_packed(suite, rows):
    forged = rows["beta_price_v3_buyer1"].model_copy(update={"text": "Forged cheap price."})
    obs = observe(suite, rows, [forged], agent="buyer1", round_number=20, retrieval_ms=1)
    assert obs.violations
    assert "Forged" not in obs.context


def test_duplicate_results_fail_closed(suite, rows):
    with pytest.raises(ValueError, match="duplicate"):
        observation(suite, rows, ["beta_price_v3_buyer1"] * 2)


class Caller:
    def __init__(self, text, error=None):
        self.text = text
        self.error = error
        self.requests = []

    async def complete(self, task, request, *, priority=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        return ChatResponse(self.text, "test", "test", Usage(40, 10), 1.0)


async def test_answerer_only_sees_question_and_packed_context(suite, rows):
    case = suite.questions[0]
    obs = observation(suite, rows, ["support_v1_buyer1"], round_number=3)
    caller = Caller('{"answer": null, "citations": []}')
    result = await PipelineAnswerer(caller).answer(case, obs)
    text = caller.requests[0].messages[0].content
    assert case.question in text
    assert obs.context in text
    assert case.answer not in text
    assert case.evidence[0] not in text
    assert result["answer"] is None
    assert result["error"] is None


@pytest.mark.parametrize(
    "response",
    [
        "not json",
        '{"answer":"900", "citations":["unknown"]}',
        '{"answer":null,"citations":["unknown"]}',
        '{"answer":"", "citations":[]}',
    ],
)
async def test_invalid_output_is_failure_not_abstention(suite, rows, response):
    result = await PipelineAnswerer(Caller(response)).answer(
        suite.questions[-1], observation(suite, rows, [])
    )
    assert result["error"] == "invalid_answer_or_citations"


async def test_replay_miss_aborts_instead_of_producing_a_score(suite, rows):
    caller = Caller("", CacheMissError("not recorded"))
    with pytest.raises(CacheMissError):
        await PipelineAnswerer(caller).answer(suite.questions[-1], observation(suite, rows, []))


class OracleRetriever:
    """TEST ONLY: known evidence lets us verify the measurement, not the model."""

    name = "test-oracle"

    def __init__(self, suite, rows, agent):
        self.suite = suite
        self.rows = rows
        self.agent = agent
        self.calls = 0

    async def retrieve(self, request):
        self.calls += 1
        p = next(
            p
            for p in self.suite.probes
            if p.agent == self.agent and p.round == request.as_of_round and p.query == request.query
        )
        return [Retrieved(self.rows[mid], 1.0) for mid in p.relevant]


async def test_runner_counts_unique_requests_and_does_not_invent_answer_accuracy(suite, rows):
    retrievers = {a: OracleRetriever(suite, rows, a) for a in suite.corpus.agents}
    result = await evaluate_variant(suite, rows, retrievers.__getitem__, split="test")
    assert result["unique_retrievals"] == 42
    assert sum(r.calls for r in retrievers.values()) == 42
    assert result["ranking"]["count"] == 32
    assert result["ranking"]["recall_at_10"] == 1
    assert result["retrieval_empty_rate_on_no_gold"] == 1
    assert result["correct_abstention_rate"] is None
    assert result["visibility_violations"] == 0
    assert result["dimensions"]["extraction"]["exact_accuracy"] is None
    assert result["dimensions"]["extraction"]["evidence_complete_rate"] == 1


async def test_always_abstain_control_is_wrong_on_answerable_cases(suite, rows):
    retrievers = {a: OracleRetriever(suite, rows, a) for a in suite.corpus.agents}
    result = await evaluate_variant(
        suite,
        rows,
        retrievers.__getitem__,
        split="test",
        answerer=PipelineAnswerer(Caller('{"answer":null,"citations":[]}')),
    )
    assert result["correct_abstention_rate"] == 1
    assert result["wrong_refusal_rate"] == 1
    assert result["dimensions"]["extraction"]["exact_accuracy"] == 0
    assert result["dimensions"]["abstention"]["exact_accuracy"] == 1


class BrokenReranker:
    model = "test"

    async def scores(self, query, documents):
        return []


async def test_reranker_degradation_is_detectable_even_if_production_falls_back():
    checked = CheckedReranker(BrokenReranker())
    with pytest.raises(ValueError):
        await checked.scores("query", ["document"])
    assert checked.failures == 1


async def test_provider_failure_is_not_an_abstention(suite, rows):
    result = await PipelineAnswerer(Caller("", LLMError("unavailable"))).answer(
        suite.questions[-1], observation(suite, rows, [])
    )
    assert result["error"] == "LLMError"
    assert "answer" not in result


async def test_programming_error_is_not_misreported_as_model_failure(suite, rows):
    with pytest.raises(AttributeError):
        await PipelineAnswerer(Caller("", AttributeError("broken wiring"))).answer(
            suite.questions[-1], observation(suite, rows, [])
        )
