"""Insert the demo scenarios used by `make demo` and the frontend's first screen.

Idempotent: re-running does not duplicate rows.
"""

from __future__ import annotations

import asyncio

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.domain.scenario import ScenarioDraft
from app.infra.db import Database
from app.infra.repositories.scenarios import ScenarioRepository

_log = get_logger("scripts.seed")

DEMO_SCENARIOS: tuple[ScenarioDraft, ...] = (
    ScenarioDraft(
        title="AI HR-tech entrant, India",
        prompt=(
            "A new AI HR-tech startup enters the Indian SMB market at 999 INR per seat, "
            "undercutting two incumbents. It has 18 months of runway, one marquee design "
            "partner, and no compliance certifications yet."
        ),
        seed_docs=(
            "Incumbent A pricing page: 1,799 INR/seat, annual contracts, 24h support SLA.",
            "Regulator circular: payroll data must remain resident in India from next quarter.",
        ),
    ),
    ScenarioDraft(
        title="Open-source model vendor launches a paid cloud",
        prompt=(
            "An open-source LLM vendor launches a paid hosted tier while keeping weights free. "
            "Community maintainers, enterprise buyers and two cloud resellers react over "
            "the following quarter."
        ),
        seed_docs=("Launch blog post: free weights stay Apache-2.0; hosted tier adds SLAs.",),
    ),
)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings)
    db = Database(settings.database_url, pool_size=2, max_overflow=0)
    try:
        async with db.session() as session:
            repo = ScenarioRepository(session)
            existing = {s.title for s in await repo.list_page(limit=100, offset=0)}
            created = 0
            for draft in DEMO_SCENARIOS:
                if draft.title in existing:
                    continue
                await repo.add(draft)
                created += 1
            await session.commit()
        _log.info("seed.done", created=created, skipped=len(DEMO_SCENARIOS) - created)
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
