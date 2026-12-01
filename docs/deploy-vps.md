# The web edition on one server

webstacks.app runs on a single Ubuntu VPS (Hostinger KVM 1: 1 vCPU, 4 GB of
memory, 50 GB disk). Everything for the web edition is on that machine; the
desktop app is unaffected and still ships through GitHub Releases.

| Piece | How it runs |
|---|---|
| API + site | `stacks-web.service`: uvicorn on `127.0.0.1:8000`, serving the built `apps/web` at `/` and the API at `/api` |
| Ingestion worker | `stacks-worker.service` |
| Migrations | `stacks-migrate.service`, a one-shot both of the above wait for |
| Database | Postgres from Ubuntu, reached over the local socket |
| HTTPS | Caddy, which gets and renews the Let's Encrypt certificate itself |
| Deploys | `stacks-deploy.timer`, every two minutes: deploys `main` if it changed |
| Backups | `stacks-backup.timer`, nightly `pg_dump` to `/var/backups/stacks`, 7 kept |
| Mail | Postfix, send-only on `127.0.0.1`, with OpenDKIM signing for the domain |

The files are in `deploy/vps/`; `setup.sh` builds a server from scratch and
is safe to run again.

## Why it's shaped this way

- **One server, not a platform.** The search models need about 0.7 GB of
  memory and uploads are stored on disk (DE-06). Small platform plans
  (Heroku's 512 MB dynos with a disk wiped on restart) can't hold either.
- **The database login can't see other accounts.** The app connects as the
  `stacks` role through the local socket with peer authentication: no
  password, and Postgres isn't reachable from the network. The role isn't a
  superuser and can't bypass row-level security, and the tables it owns use
  `FORCE ROW LEVEL SECURITY`, so RLS applies to it as well.
- **The server pulls; GitHub holds no key to it.** A deploy is
  `deploy/vps/deploy.sh`: fetch `main`, install Python packages (pinned by
  `constraints.txt`), build the site, install the service files from the
  same commit, migrate, restart, and check the front page answers. A commit
  that fails is skipped until a newer one arrives; the last good version
  keeps serving. No GitHub Actions minutes are used.
- **Visitors' addresses are real.** Caddy replaces any `X-Forwarded-For` a
  visitor sends with their actual address, and uvicorn trusts it only from
  `127.0.0.1`, so sign-in throttling counts each visitor separately.
- **Locked down by default.** The firewall allows SSH, 80 and 443 only; SSH
  takes keys only; security updates install themselves; fail2ban bans
  repeated SSH failures. The services run as the `stacks` user with a
  read-only system and write access only to `/var/lib/stacks`.

## Where things are

| Path | What |
|---|---|
| `/opt/stacks` | the checkout of `main` (owned by `stacks`) |
| `/opt/stacks-venv` | Python 3.12 (installed with `uv`; Ubuntu's own is newer than the app is tested on) |
| `/var/lib/stacks` | uploads, downloaded search models, deploy state (`deployed`, `failed`) |
| `/etc/stacks/stacks.env` | the app settings, including the key that encrypts saved provider keys |
| `/var/backups/stacks` | nightly database dumps |

**`STACKS_KEY_ENCRYPTION_KEY` in `/etc/stacks/stacks.env` is the one secret
to keep.** It was generated on the server and never left it. If the server
is rebuilt without it, accounts' saved provider keys can't be read back.

## Everyday commands (as root on the server)

```bash
systemctl status stacks-web stacks-worker   # running?
journalctl -u stacks-web -f                 # the API's log, live
journalctl -u stacks-deploy -n 50           # what the last deploys did
FORCE=1 bash /opt/stacks/deploy/vps/deploy.sh   # redeploy now
cat /var/lib/stacks/failed                  # a commit that failed to deploy, if any
```

## Rebuilding from scratch

On a fresh Ubuntu 24.04 or newer, as root, with your SSH key added:

```bash
git clone https://github.com/RileyK05/Stacks /root/stacks-setup
DOMAIN=webstacks.app bash /root/stacks-setup/deploy/vps/setup.sh
```

Then point DNS at it: an `A` record for the bare domain to the server's IP,
and `www` as a `CNAME` to the bare domain. Restore the database with
`pg_restore -d stacks` from a dump, and put the old encryption key back in
`/etc/stacks/stacks.env` before the first start.

## Mail

The app sends confirmation, password-reset and "someone used your email"
messages through `editions/web/mail.py`: SMTP to `STACKS_SMTP_HOST`
(`127.0.0.1` here), or printed to the log when that isn't set. Postfix
accepts mail only from this machine, sends over IPv4, and hands every
message to OpenDKIM, which signs it as the domain (selector `stacks`, key in
`/etc/opendkim/keys/`). Port 25 is closed to the outside, so nothing can
relay through the server. Bounces and replies to `no-reply@` go to root's
mailbox (`/var/mail/root`).

Receivers trust the mail because of four DNS facts, all set once:

| Record | Name | Value |
|---|---|---|
| TXT (SPF) | `@` | `v=spf1 ip4:<server IP> -all`: only this server sends for the domain |
| TXT (DKIM) | `stacks._domainkey` | the public key `setup.sh` prints |
| TXT (DMARC) | `_dmarc` | `v=DMARC1; p=quarantine; adkim=s; aspf=s` |
| PTR (reverse DNS) | the server's IP | the domain, set at the VPS provider |

To use a provider instead, set `STACKS_SMTP_HOST`, `STACKS_SMTP_PORT`,
`STACKS_SMTP_USERNAME`, `STACKS_SMTP_PASSWORD`, `STACKS_SMTP_STARTTLS=1`
and `STACKS_MAIL_FROM` in `/etc/stacks/stacks.env`, then restart
`stacks-web`. Check what was sent with `journalctl -u postfix -n 50`
(`status=sent` means the receiver accepted it).

## Known gaps

- **New-sender reputation.** The server's IP has never sent mail before, so
  Gmail and Outlook may put early messages in spam until it builds a record.
  Switching to a mail provider is configuration only (below).
- **Uploads aren't backed up off the machine.** The nightly dump covers the
  database only; uploaded files sit on the same disk. Hostinger's VPS
  backups cover the whole disk.
- **One machine.** A deploy restarts the API, a few seconds of downtime, and
  the site can be briefly unavailable while the build replaces
  `apps/web/build`.
