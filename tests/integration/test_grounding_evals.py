"""Phase 12.5 gate: real graph and PostgreSQL retrieval, replayed provider answers."""

import asyncio
import json
import os
from pathlib import Path

from tests.evals.grounding import REVIEWS, evaluate, evaluation_pipeline, score
from tests.integration import test_run_controls
from tests.integration.test_analyst import completed

env = test_run_controls.env


async def test_grounding_and_interrogation_gate(env):
    mode = os.environ.get("SIMUFISH_GROUNDING_MODE", "replay_only")
    if mode not in {"replay_only", "cache_first"}:
        raise ValueError("use replay_only or explicit cache_first to resume recording")
    runs, source = await completed(env)
    try:
        result = await evaluate(
            runs,
            source.run.run_id,
            evaluation_pipeline("cache_first" if mode == "cache_first" else "replay_only"),
        )
        output = os.environ.get("SIMUFISH_GROUNDING_OUTPUT")
        if output:
            await asyncio.to_thread(Path(output).write_text, json.dumps(result, indent=2) + "\n")
        metrics = score(result, json.loads(REVIEWS.read_text()))
        print(json.dumps(metrics, sort_keys=True))
        assert metrics["passed"], metrics
    finally:
        await runs.close()
