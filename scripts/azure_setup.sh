#!/usr/bin/env bash
# One-time Azure setup for the web edition. Run it in Azure Cloud Shell
# (Bash), where you're already signed in to Azure:
#
#     DOMAIN=stacks.example.com bash scripts/azure_setup.sh
#
# It creates, in one resource group:
#   - Azure Database for PostgreSQL, Flexible Server, Burstable B1ms, 32 GB,
#     auto-grow, high availability and geo-redundant backup off (the sizes in
#     the 12-month free allowance), plus an app role that can't bypass
#     row-level security and the `stacks` database it owns;
#   - an App Service plan (Linux, Basic B1, about $13 a month) and the web app,
#     with the startup command and every app setting the app needs;
#   - the GitHub secret and variable the deploy workflow reads, if `gh` is
#     signed in (otherwise it prints the two values to add by hand).
#
# Then, once DNS records for your domain exist (it prints them):
#
#     DOMAIN=stacks.example.com bash scripts/azure_setup.sh domain
#
# adds the domain to the web app with a free managed certificate.
#
# Settings it reads from the environment (all optional except DOMAIN):
#   LOCATION  Azure region (default eastus). Student subscriptions allow
#             only some regions: if creation is refused for the region,
#             delete the resource group and run again with another.
#   RG        resource group (default stacks-rg)
#   NAME      web app name, also the *.azurewebsites.net address
#             (default stacks-<random>); the database is NAME-db.
#   REPO      GitHub repository for the deploy secret (default RileyK05/Stacks)
set -euo pipefail

DOMAIN="${DOMAIN:?set DOMAIN to the address people will use, e.g. DOMAIN=stacks.example.com}"
LOCATION="${LOCATION:-eastus}"
RG="${RG:-stacks-rg}"
REPO="${REPO:-RileyK05/Stacks}"
STATE="$HOME/.stacks-azure"   # remembers NAME between the two runs

if [[ -f "$STATE" ]]; then
  # shellcheck disable=SC1090
  source "$STATE"
fi
NAME="${NAME:-stacks-$(openssl rand -hex 3)}"
DB="$NAME-db"
printf 'NAME=%q\n' "$NAME" > "$STATE"

say() { printf '\n== %s\n' "$*"; }

if [[ "${1:-}" == "domain" ]]; then
  say "Adding $DOMAIN to $NAME"
  az webapp config hostname add -g "$RG" --webapp-name "$NAME" --hostname "$DOMAIN"
  say "Creating the free managed certificate (this can take a few minutes)"
  THUMB=$(az webapp config ssl create -g "$RG" -n "$NAME" --hostname "$DOMAIN" \
    --query thumbprint -o tsv)
  az webapp config ssl bind -g "$RG" -n "$NAME" --certificate-thumbprint "$THUMB" \
    --ssl-type SNI >/dev/null
  az webapp update -g "$RG" -n "$NAME" --https-only true >/dev/null
  say "Done: https://$DOMAIN"
  exit 0
fi

for tool in az psql openssl curl; do
  command -v "$tool" >/dev/null || { echo "needs $tool: run this in Azure Cloud Shell (Bash)"; exit 1; }
done

say "Resource group $RG in $LOCATION"
az group create -n "$RG" -l "$LOCATION" -o none

# Hex passwords and keys: nothing that needs URL-encoding in the DSN.
ADMIN_USER=stacksadmin
ADMIN_PW=$(openssl rand -hex 24)
APP_PW=$(openssl rand -hex 24)
# A Fernet key is 32 random bytes in URL-safe base64.
FERNET_KEY=$(openssl rand -base64 32 | tr '+/' '-_')

say "Postgres $DB (Burstable B1ms, 32 GB; a few minutes)"
az postgres flexible-server create -g "$RG" -n "$DB" -l "$LOCATION" \
  --tier Burstable --sku-name Standard_B1ms \
  --storage-size 32 --storage-auto-grow Disabled \
  --zonal-resiliency Disabled --geo-redundant-backup Disabled \
  --version 18 \
  --admin-user "$ADMIN_USER" --admin-password "$ADMIN_PW" \
  --public-access 0.0.0.0 --yes -o none
# --public-access 0.0.0.0 is "allow Azure services", which lets the web app in.

say "App role and database (row-level security can't be bypassed by this role)"
MY_IP=$(curl -fsS https://api.ipify.org)
az postgres flexible-server firewall-rule create -g "$RG" -s "$DB" \
  -n setup-shell --start-ip-address "$MY_IP" --end-ip-address "$MY_IP" -o none
HOST="$DB.postgres.database.azure.com"
PGPASSWORD="$ADMIN_PW" psql "host=$HOST port=5432 dbname=postgres user=$ADMIN_USER sslmode=require" \
  -v ON_ERROR_STOP=1 -q <<SQL
CREATE ROLE stacks_app LOGIN PASSWORD '$APP_PW';
GRANT stacks_app TO CURRENT_USER;
CREATE DATABASE stacks OWNER stacks_app;
SQL
az postgres flexible-server firewall-rule delete -g "$RG" -s "$DB" \
  -n setup-shell --yes -o none
DSN="postgresql://stacks_app:$APP_PW@$HOST:5432/stacks?sslmode=require"  # scan-secrets: allow (built from variables)

say "App Service plan (Linux, B1) and web app $NAME"
az appservice plan create -g "$RG" -n "$NAME-plan" -l "$LOCATION" --is-linux --sku B1 -o none
az webapp create -g "$RG" -p "$NAME-plan" -n "$NAME" --runtime "PYTHON:3.12" -o none
az webapp config set -g "$RG" -n "$NAME" --startup-file "bash scripts/azure_start.sh" -o none
az webapp config appsettings set -g "$RG" -n "$NAME" -o none --settings \
  APP_ENV=production \
  "STACKS_PG_DSN=$DSN" \
  "STACKS_KEY_ENCRYPTION_KEY=$FERNET_KEY" \
  "STACKS_PUBLIC_URL=https://$DOMAIN" \
  APP_DATA_DIR=/home/stacks-data \
  SCM_DO_BUILD_DURING_DEPLOYMENT=true \
  WEBSITES_CONTAINER_START_TIME_LIMIT=600
# The deploy workflow signs in with a publish profile, which needs basic
# publishing credentials on for this app.
az resource update -g "$RG" --namespace Microsoft.Web --resource-type basicPublishingCredentialsPolicies \
  --parent "sites/$NAME" --name scm --set properties.allow=true -o none

PROFILE="$HOME/$NAME.publish-profile.xml"
az webapp deployment list-publishing-profiles -g "$RG" -n "$NAME" --xml > "$PROFILE"
chmod 600 "$PROFILE"

say "GitHub deploy secret and variable for $REPO"
if command -v gh >/dev/null && { gh auth status >/dev/null 2>&1 || gh auth login --hostname github.com --git-protocol https --web; }; then
  gh secret set AZURE_WEBAPP_PUBLISH_PROFILE -R "$REPO" < "$PROFILE"
  gh variable set AZURE_WEBAPP_NAME -R "$REPO" --body "$NAME"
  gh workflow run deploy-web-azure.yml -R "$REPO" --ref main \
    && echo "Deploy started: see the Actions tab. Later pushes to main deploy by themselves." \
    || echo "Start the first deploy from Actions > Deploy web (Azure) > Run workflow."
else
  echo "gh isn't available here. In GitHub: Settings > Secrets and variables > Actions:"
  echo "  secret   AZURE_WEBAPP_PUBLISH_PROFILE = the contents of $PROFILE"
  echo "  variable AZURE_WEBAPP_NAME            = $NAME"
fi

VERIFY_ID=$(az webapp show -g "$RG" -n "$NAME" --query customDomainVerificationId -o tsv)
IP=$(az webapp show -g "$RG" -n "$NAME" --query inboundIpAddress -o tsv 2>/dev/null || true)
SUB="${DOMAIN%%.*}"

say "Done. Add these DNS records at your registrar for $DOMAIN"
echo "If $DOMAIN is a subdomain (like www or app):"
echo "  CNAME  $SUB            -> $NAME.azurewebsites.net"
echo "  TXT    asuid.$SUB      -> $VERIFY_ID"
echo "If $DOMAIN is the bare domain:"
echo "  A      @               -> ${IP:-the IP shown under Custom domains in the portal}"
echo "  TXT    asuid           -> $VERIFY_ID"
echo
echo "Then run:  DOMAIN=$DOMAIN bash scripts/azure_setup.sh domain"
echo "Web app until then: https://$NAME.azurewebsites.net"
echo "Secrets live in the web app's settings and in $PROFILE; nothing else keeps them."
