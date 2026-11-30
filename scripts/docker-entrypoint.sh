#!/bin/sh
set -eu

# Compose waits for Postgres; schema/checkpoint setup must finish before serving.
alembic upgrade head
python -m scripts.checkpointer_setup
exec uvicorn app.main:app --host 0.0.0.0 --port 8000
