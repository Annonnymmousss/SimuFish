"""LLM access: provider adapters, model registry, router, cache (Phase 1).

RULE: may import `app.infra`, `app.core`, `app.domain`. Nothing above may be
imported here. Phase 0 ships only the declarative model registry so that the
application lifespan has something real to warm up and validate.
"""
