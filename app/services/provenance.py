"""Capture runtime policy without ever serializing Settings or credentials."""

import hashlib
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from pydantic import JsonValue, TypeAdapter

from app.agents.middleware import LLMPipeline
from app.agents.personas import Mechanisms, RouterPolicy
from app.agents.prompts import PromptRegistry
from app.domain.halting import ExecutionRecord
from app.domain.provenance import RunConfig
from app.domain.referee import RefereeConfig
from app.domain.run_control import RunOptions
from app.llm.registry import TASK_MODELS
from app.memory.scoring import RECENCY_LAMBDA
from app.services.deliberation import DeliberationService


def capture_config(
    run: RefereeConfig,
    record: ExecutionRecord,
    options: RunOptions,
    pipeline: LLMPipeline,
    deliberation: DeliberationService,
    memory_runtime: dict[str, JsonValue],
) -> RunConfig:
    policy = (
        deliberation.policy if isinstance(deliberation, DeliberationService) else RouterPolicy()
    )
    policy = policy.model_copy(
        update={
            "paired_randomness": options.paired_randomness,
            "controls": options.persona_controls,
        }
    )
    prompts = PromptRegistry()
    # Conservative code identity covers defaults and mechanisms without maintaining
    # a second, drifting list of every internal tuning constant. No Git required.
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return RunConfig(
        world=run.world.model_dump(mode="json"),
        setup=run.model_dump(mode="json", exclude={"run_id", "world", "seed"}),
        seed=run.seed,
        scheduler=record.scheduler.model_dump(mode="json"),
        halting=record.halting.model_dump(mode="json"),
        memory={
            **memory_runtime,
            "carry_memory": options.carry_memory,
            "recency_lambda": RECENCY_LAMBDA,
        },
        options=options.model_dump(mode="json", exclude={"carry_memory"}),
        model_routes={
            task: [asdict(spec) for spec in pipeline.router.candidates(task)]
            for task in TASK_MODELS
        },
        prompt_versions={name: prompts.version(name) for name in prompts.names()},
        personas={
            profile.agent_id: TypeAdapter(Mechanisms).dump_python(
                Mechanisms.from_profile(profile, policy), mode="json"
            )
            for profile in run.world.agent_profiles
        },
        runtime={
            "source_digest": digest.hexdigest(),
            "router": pipeline.router.provenance_settings,
            "middleware": list(pipeline.middleware_names),
            "packages": {
                name: version(name) for name in ("langgraph", "pydantic", "langchain-core")
            },
            "persona_policy": policy.model_dump(mode="json", exclude={"seed"}),
            "perception": deliberation.perception_config.model_dump(mode="json")
            if isinstance(deliberation, DeliberationService)
            else None,
            "deliberation": f"{type(deliberation).__module__}.{type(deliberation).__qualname__}",
            "token_ceiling": pipeline.router.budget.ceiling,
            "persona_seed_scheme": (
                "persona-v2: sha256(seed:length-framed-agent:round)[:4] mod 2**31"
                if options.paired_randomness
                else "scoped-v1: sha256(seed:MemoryScope(run_id,agent_id):round)[:4] mod 2**31"
            ),
        },
    )
