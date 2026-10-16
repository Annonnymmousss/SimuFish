"""Services: use-cases that orchestrate repositories, agents and memory.

RULE: owns the transaction boundary, translates domain errors into app errors, and
returns domain objects. Must not import `app.api` (no HTTP types in here).
"""
