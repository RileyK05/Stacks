#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu server (24.04 or newer) for the web
# edition: the API, its ingestion worker and Postgres on one machine, with
# Caddy in front for HTTPS. Run as root on the server:
#
#     DOMAIN=webstacks.app bash setup.sh
#
# Safe to run again: every step checks what's already there, and the
# encryption key is never replaced (replacing it would make saved provider
# keys unreadable). See docs/deploy-vps.md.
set -euo pipefail

DOMAIN="${DOMAIN:?set DOMAIN, e.g. DOMAIN=webstacks.app}"
REPO="${REPO:-https://github.com/RileyK05/Stacks.git}"
APP=/opt/stacks            # the checkout, owned by the stacks user
VENV=/opt/stacks-venv      # Python 3.12 for the app
DATA=/var/lib/stacks       # uploads and the downloaded search models
ENV_FILE=/etc/stacks/stacks.env
HERE="$(cd "$(dirname "$0")" && pwd)"

say() { printf '\n== %s\n' "$*"; }
[[ $EUID -eq 0 ]] || { echo "run as root"; exit 1; }

say "Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq postgresql nodejs npm caddy git ufw fail2ban \
  unattended-upgrades curl ca-certificates >/dev/null

say "Swap (2 GB): headroom for builds and the search models"
if ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap -q /swapfile
  swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

say "The stacks user and folders"
id stacks >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/stacks \
  --shell /usr/sbin/nologin stacks
install -d -o stacks -g stacks -m 750 "$DATA"
install -d -o root -g stacks -m 750 /etc/stacks
install -d -o postgres -g postgres -m 750 /var/backups/stacks
if [[ ! -d $APP/.git ]]; then
  install -d -o stacks -g stacks "$APP"
  runuser -u stacks -- git clone -q "$REPO" "$APP"
fi

say "Python 3.12 (uv)"
# Ubuntu 26.04 ships Python 3.14; the app is built and tested on 3.12.
if ! command -v uv >/dev/null; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin UV_NO_MODIFY_PATH=1 sh
fi
export UV_PYTHON_INSTALL_DIR=/opt/uv-python
[[ -x $VENV/bin/python ]] || uv venv -q --python 3.12 "$VENV"
chown -R stacks:stacks "$VENV"

say "Postgres: the app's own role and database"
# Over the local socket with peer auth: the stacks OS user is the stacks
# role, so there is no password and Postgres stays off the network. The role
# isn't a superuser and can't bypass row-level security; the tables it owns
# use FORCE ROW LEVEL SECURITY, so RLS applies to it too.
runuser -u postgres -- psql -qtAc "SELECT 1 FROM pg_roles WHERE rolname='stacks'" | grep -q 1 \
  || runuser -u postgres -- createuser --no-superuser --no-createdb --no-createrole stacks
runuser -u postgres -- psql -qtAc "SELECT 1 FROM pg_database WHERE datname='stacks'" | grep -q 1 \
  || runuser -u postgres -- createdb -O stacks stacks

say "App settings ($ENV_FILE)"
if [[ ! -f $ENV_FILE ]]; then
  # In a subshell so the tight umask doesn't leak into later steps.
  (
    umask 027
    # A Fernet key: 32 random bytes, URL-safe base64. Created once, never shown.
    KEY=$(openssl rand -base64 32 | tr '+/' '-_')
    cat > "$ENV_FILE" <<EOF
APP_ENV=production
STACKS_PG_DSN=postgresql:///stacks?host=/var/run/postgresql
STACKS_KEY_ENCRYPTION_KEY=$KEY
STACKS_PUBLIC_URL=https://$DOMAIN
APP_DATA_DIR=$DATA
EOF
  )
  chown root:stacks "$ENV_FILE" && chmod 640 "$ENV_FILE"
fi

say "Services, timers and Caddy"
install -m 644 "$HERE"/systemd/*.service "$HERE"/systemd/*.timer /etc/systemd/system/
sed "s/{DOMAIN}/$DOMAIN/g" "$HERE/Caddyfile" > /etc/caddy/Caddyfile
chmod 644 /etc/caddy/Caddyfile
systemctl daemon-reload
systemctl enable -q stacks-migrate stacks-web stacks-worker
systemctl reload-or-restart caddy

say "Firewall: SSH, HTTP and HTTPS only"
ufw allow OpenSSH >/dev/null && ufw allow 80/tcp >/dev/null && ufw allow 443 >/dev/null
ufw --force enable >/dev/null

say "SSH: keys only"
cat > /etc/ssh/sshd_config.d/10-stacks.conf <<'EOF'
# Sign in with an SSH key only. The provider's web console still works.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
sshd -t && systemctl try-reload-or-restart ssh

say "Automatic security updates and fail2ban"
systemctl enable -q --now unattended-upgrades fail2ban

say "Outgoing mail: send-only Postfix, signed with DKIM"
# Postfix takes mail only from this machine (the app) and sends over IPv4,
# the address SPF and reverse DNS name. OpenDKIM signs every message for
# $DOMAIN, so receivers can tell it really came from here. Port 25 stays
# closed to the outside: nothing can relay through this server.
echo "postfix postfix/main_mailer_type select Internet Site" | debconf-set-selections
echo "postfix postfix/mailname string $DOMAIN" | debconf-set-selections
apt-get install -y -qq postfix opendkim opendkim-tools >/dev/null
postconf -e \
  "myhostname = $DOMAIN" "myorigin = $DOMAIN" \
  "mydestination = \$myhostname, localhost" \
  "inet_interfaces = loopback-only" "inet_protocols = ipv4" \
  "smtp_tls_security_level = may" \
  "milter_default_action = accept" "milter_protocol = 6" \
  "smtpd_milters = inet:127.0.0.1:8891" "non_smtpd_milters = inet:127.0.0.1:8891"
# Bounces and replies to no-reply land in root's local mailbox (/var/mail/root).
grep -q '^no-reply:' /etc/aliases || echo 'no-reply: root' >> /etc/aliases
newaliases
install -d -o opendkim -g opendkim -m 750 /etc/opendkim /etc/opendkim/keys
if [[ ! -f /etc/opendkim/keys/stacks.private ]]; then
  opendkim-genkey -b 2048 -d "$DOMAIN" -s stacks -D /etc/opendkim/keys
  chown opendkim:opendkim /etc/opendkim/keys/stacks.*
  chmod 600 /etc/opendkim/keys/stacks.private
fi
cat > /etc/opendkim.conf <<EOF
# Sign outgoing mail for $DOMAIN (setup.sh writes this file).
Syslog yes
UMask 007
Mode s
Domain $DOMAIN
Selector stacks
KeyFile /etc/opendkim/keys/stacks.private
Canonicalization relaxed/simple
OversignHeaders From
Socket inet:8891@127.0.0.1
PidFile /run/opendkim/opendkim.pid
UserID opendkim
EOF
systemctl enable -q opendkim && systemctl restart opendkim postfix
grep -q '^STACKS_SMTP_HOST=' "$ENV_FILE" || echo 'STACKS_SMTP_HOST=127.0.0.1' >> "$ENV_FILE"

say "First deploy (installs packages and builds the site; several minutes)"
FORCE=1 bash "$APP/deploy/vps/deploy.sh"
systemctl enable -q --now stacks-deploy.timer stacks-backup.timer

IP=$(curl -fsS4 https://api.ipify.org || hostname -I | awk '{print $1}')
say "Done"
echo "Add at your DNS provider for $DOMAIN:"
echo "  A      @     $IP"
echo "  CNAME  www   $DOMAIN"
echo "Caddy gets the HTTPS certificate on its own once those resolve."
echo
echo "For mail (each a TXT record):"
echo "  TXT    @                  v=spf1 ip4:$IP -all"
DKIM_KEY=$(openssl rsa -in /etc/opendkim/keys/stacks.private -pubout -outform DER 2>/dev/null | base64 -w0)
echo "  TXT    stacks._domainkey  v=DKIM1; h=sha256; k=rsa; p=$DKIM_KEY"
echo "  TXT    _dmarc             v=DMARC1; p=quarantine; adkim=s; aspf=s"
echo "And set the server's reverse DNS (PTR) to $DOMAIN at the VPS provider."
