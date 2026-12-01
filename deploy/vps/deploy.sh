#!/usr/bin/env bash
# Deploy the latest main, if it changed. stacks-deploy.timer runs this every
# two minutes, so a push to main is live a few minutes later; nothing in
# GitHub holds a key to this server. Run by hand with FORCE=1 to redeploy.
#
# A commit that fails to build is remembered and skipped until a newer one
# arrives, so a broken push doesn't rebuild forever; the running version
# keeps serving.
set -euo pipefail

APP=/opt/stacks
VENV=/opt/stacks-venv
STATE=/var/lib/stacks
ENV_FILE=/etc/stacks/stacks.env
cd "$APP"

as_stacks() { runuser -u stacks -- env HOME=/home/stacks "$@"; }

as_stacks git fetch -q origin main
NEW=$(as_stacks git rev-parse origin/main)
if [[ "${FORCE:-}" != 1 ]]; then
  [[ "$NEW" == "$(cat "$STATE/deployed" 2>/dev/null || true)" ]] && exit 0
  [[ "$NEW" == "$(cat "$STATE/failed" 2>/dev/null || true)" ]] && exit 0
fi

echo "deploying ${NEW:0:7}"
trap 'echo "$NEW" > "$STATE/failed"; echo "deploy of ${NEW:0:7} failed" >&2' ERR
as_stacks git reset -q --hard "$NEW"
# This script may have just changed: bash keeps running the old copy it
# opened, so start over once on the version this commit carries.
if [[ -z "${STACKS_DEPLOY_REEXEC:-}" ]]; then
  trap - ERR
  STACKS_DEPLOY_REEXEC=1 FORCE=1 exec bash "$APP/deploy/vps/deploy.sh"
fi

# Python packages: the core and web dependencies, pinned by constraints.txt.
# The stacks user writes the list itself, so it can always read it back.
REQS=/home/stacks/requirements.txt
as_stacks "$VENV/bin/python" - "$REQS" <<'PY'
import pathlib, sys, tomllib
project = tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]
deps = project["dependencies"] + project["optional-dependencies"]["web"]
pathlib.Path(sys.argv[1]).write_text("\n".join(deps) + "\n")
PY
as_stacks uv pip install -q --python "$VENV/bin/python" -r "$REQS" -c constraints.txt

# The web app: its API types are generated from the backend, then built.
as_stacks "$VENV/bin/python" -m scripts.dump_openapi --edition web
as_stacks npm ci --no-audit --no-fund --loglevel=error
as_stacks npm run -s gen:api --workspace stacks-web
as_stacks npm run -s build --workspace stacks-web

# Service files ship with the code, so a fix to them deploys like any other.
install -m 644 deploy/vps/systemd/*.service deploy/vps/systemd/*.timer /etc/systemd/system/
systemctl daemon-reload

# Migrations run once, then both processes restart on the new code.
systemctl restart stacks-migrate
systemctl restart stacks-web stacks-worker

for _ in $(seq 1 30); do
  # The site's front page: public, and served by the API process itself.
  if curl -fsS http://127.0.0.1:8000/ >/dev/null; then
    echo "$NEW" > "$STATE/deployed"
    rm -f "$STATE/failed"
    echo "deployed ${NEW:0:7}"
    exit 0
  fi
  sleep 2
done
echo "the API didn't answer after the deploy" >&2
false
