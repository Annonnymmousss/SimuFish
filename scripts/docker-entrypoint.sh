#!/bin/sh
set -eu

# Compose waits for Postgres. Migrations run under an advisory lock and refuse a
# database newer than this build (scripts/migrate.py). Set
# SIMUFISH_MIGRATE_ON_BOOT=false where migrations are a separate release step.
if [ "${SIMUFISH_MIGRATE_ON_BOOT:-true}" = "true" ]; then
  python -m scripts.migrate
fi
# exec: uvicorn becomes PID 1 and receives SIGTERM, so in-flight runs can pause
# at a checkpoint before the container stops (see RunService.close).
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 25
