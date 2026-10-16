"""API layer: HTTP transport only.

RULE: routers map request DTOs -> service calls -> response DTOs. No SQL, no
business rules, no LLM calls here. This is the outermost layer; nothing imports it.
"""
