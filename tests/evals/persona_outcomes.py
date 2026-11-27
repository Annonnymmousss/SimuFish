"""Outcome-only records for calls with no cacheable provider response.

A missing response must not be fabricated as an LLM completion or silently retried
until it passes. These first-attempt failures have their own explicit artifact.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.agents.middleware import LLMPipeline
from app.domain.world import AgentProfile

from tests.evals.persona_benchmark import BASE_CORE, Case, sample

TRANSIENT = {
    "rate_limited",
    "circuit_open",
    "provider_timeout",
    "provider_unavailable",
    "provider_not_configured",
    "provider_auth_error",
    "model_not_available",
    "daily_quota_exhausted",
    "budget_exhausted",
    "request_too_large",
}


class ProviderUnavailable(RuntimeError):
    """No behavioral observation exists; stop rather than fill a cohort with waits."""


class AvailabilityOutcomes:
    def __init__(self, path: Path, manifest_hash: str) -> None:
        self.path = path
        self.manifest_hash = manifest_hash
        self.data: dict[str, Any] = (
            json.loads(path.read_text())
            if path.exists()
            else {"manifest_sha256": manifest_hash, "outcomes": {}}
        )
        if self.data["manifest_sha256"] != manifest_hash:
            raise ValueError("availability outcomes belong to a different experiment")
        self.replayed = 0

    @staticmethod
    def key(
        profile: AgentProfile,
        case: Case,
        framed: bool,
        core: str = BASE_CORE,
        seed: int = 91,
        source_aware: bool = True,
    ) -> str:
        value = {
            "profile": profile.model_dump(mode="json"),
            "case": asdict(case),
            "framed": framed,
            "core": core,
            "seed": seed,
            "source_aware": source_aware,
        }
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def record(self, key: str, item: dict[str, Any]) -> None:
        if item["source"] != "provider_error":
            raise ValueError("only unavailable provider outcomes belong here")
        if item.get("provider_failure") in TRANSIENT:
            self.data.setdefault("outage_history", []).append(
                {"request_key": key, "outcome": deepcopy(item)}
            )
            self._save()
            raise ProviderUnavailable(
                f"Provider unavailable ({item['provider_failure']}); cohort is incomplete."
            )
        old = self.data["outcomes"].get(key)
        if old is not None and old != item:
            raise ValueError("first-attempt failure outcome is immutable")
        self.data["outcomes"][key] = deepcopy(item)
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, indent=2, sort_keys=True) + "\n")
        temporary.replace(self.path)

    async def one(
        self,
        pipeline: LLMPipeline,
        profile: AgentProfile,
        case: Case,
        roster: tuple[AgentProfile, ...],
        *,
        framed: bool,
        core: str = BASE_CORE,
        seed: int = 91,
        source_aware: bool = True,
    ) -> dict[str, Any]:
        key = self.key(profile, case, framed, core, seed, source_aware)
        if key in self.data["outcomes"]:
            item = self.data["outcomes"][key]
            if item["source"] != "provider_error":
                raise ValueError("invalid availability outcome")
            self.replayed += 1
            if (
                item["agent_id"] != profile.agent_id
                or item["facts"] != case.facts
                or item["profile"] != profile.model_dump(mode="json")
                or item["arm"]
                != ("framed" if framed else "source_aware" if source_aware else "baseline")
                or item["core"] != core
            ):
                raise ValueError("availability outcome does not match its request")
            return deepcopy(item)
        item = await sample(
            pipeline,
            profile,
            case,
            roster,
            framed=framed,
            core=core,
            seed=seed,
            source_aware=source_aware,
        )
        if item["source"] == "provider_error":
            await asyncio.to_thread(self.record, key, item)
        return item
