"""Create LangGraph's checkpoint tables.

Run by `make migrate` alongside Alembic. Deliberately separate: Alembic owns our
schema, LangGraph owns its own, and a framework upgrade should not have to be
expressed as one of our migrations.
"""

from __future__ import annotations

import asyncio

from app.agents.graph.checkpointer import setup_checkpointer
from app.core.config import get_settings
from app.core.logging import configure_logging

if __name__ == "__main__":
    settings = get_settings()
    configure_logging(settings)
    asyncio.run(setup_checkpointer(settings))
