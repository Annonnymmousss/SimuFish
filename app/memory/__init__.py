"""Memory layer (Phases 5-7): storage, retrieval, reflection, beliefs, decay.

RULE: framework-agnostic and portable — no FastAPI, no LangChain/LangGraph. It may
use `app.llm` (importance scoring, reflection) and `app.infra` (persistence) only.
Keeping this package free of framework imports is what makes it testable in
isolation and liftable into another project.
"""
