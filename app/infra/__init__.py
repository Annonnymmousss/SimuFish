"""Infrastructure: database engine, ORM models, repositories.

RULE: may import `app.core` and `app.domain`. Must never import services or api.
Repositories are the ONLY place that touches SQLAlchemy sessions; they accept and
return domain objects so the layers above never see ORM rows.
"""
