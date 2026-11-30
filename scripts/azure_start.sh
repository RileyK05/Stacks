#!/usr/bin/env bash
# Startup command for the web edition on Azure App Service (Linux, Python):
#
#     bash scripts/azure_start.sh
#
# One App Service runs both processes the web edition needs: the API (which
# also serves the built web app at `/`) and the ingestion worker. See
# docs/deploy-azure.md for the app settings this expects.
set -euo pipefail
cd "$(dirname "$0")/.."

# /home is App Service's persistent disk; everything else is reset on restart.
# Uploads and the downloaded encoder models live here.
export APP_DATA_DIR="${APP_DATA_DIR:-/home/stacks-data}"
mkdir -p "$APP_DATA_DIR"

# Migrate once, before either process starts: both migrate on start, and two
# first boots racing on an empty database would collide.
python - <<'PY'
from src.backend.editions.web.config import database_dsn, require_production_config
from src.backend.editions.web.postgres import migrate_postgres

require_production_config()
dsn = database_dsn()
if dsn is None:
    raise SystemExit("set STACKS_PG_DSN in the App Service settings")
applied = migrate_postgres(dsn)
print(f"migrations applied: {applied or 'none'}", flush=True)
PY

# The worker restarts itself if it ever exits, so a crash in one ingestion
# job doesn't stop indexing until the next deploy.
(
  while true; do
    python -m src.backend.editions.web.worker || true
    echo "web worker exited; restarting in 5 seconds" >&2
    sleep 5
  done
) &

# App Service sends traffic to $PORT (8000 by default).
exec python -m uvicorn src.backend.editions.web.app:create_web_app \
  --factory --host 0.0.0.0 --port "${PORT:-8000}"
