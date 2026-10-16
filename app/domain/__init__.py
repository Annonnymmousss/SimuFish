"""Domain layer: pure business objects and invariants.

RULE: this package imports **nothing** from the rest of the app and no framework
(no FastAPI, no SQLAlchemy, no LangChain). Pydantic is permitted because it is a
validation library with no I/O. If you need a database or an HTTP client here,
the design is wrong — put it in a service.
"""
