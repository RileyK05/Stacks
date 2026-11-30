# Deploying the web edition to Azure

What goes to Azure is the **web edition** only: the Python API, its
ingestion worker, and the built `apps/web` site, all in one App Service.
The desktop app (`apps/desktop`, Tauri) is never deployed; its installers go
to GitHub Releases through the existing release workflows.

## The shape, and why

| Piece | Azure service | Why |
|---|---|---|
| API + worker + site | App Service, Linux, Python 3.12, **Basic B1** | The site isn't static: it needs the FastAPI server and a worker process. B1 is the cheapest tier that allows a custom domain with HTTPS. |
| Database | Azure Database for PostgreSQL, Flexible Server, **Burstable B1ms**, 32 GB | The web edition requires Postgres (row-level security keeps accounts apart). This size is in the 12-month free allowance of Azure free and Azure for Students accounts. |
| Uploads, encoder models | App Service's persistent `/home` disk (`APP_DATA_DIR=/home/stacks-data`) | V1 stores files on disk (DE-06); `/home` survives restarts and deploys. |

Rough cost: about $13 a month for B1. The database is free for 12 months on
an account whose **Free services** page lists "Azure Database for
PostgreSQL: 750 hours of Flexible Server, Burstable B1MS, 32 GB storage"; at
list price it's about $16 a month. Set a budget alert (step 6) so nothing
surprises you.

`scripts/azure_start.sh` is the startup command. It migrates the database
once, starts the worker (restarting it if it exits), then runs the API.
`.github/workflows/deploy-web-azure.yml` builds the site and deploys on every
push to `main` that touches the web edition; desktop-only changes don't
trigger it.

## Quick setup: one script in Cloud Shell

`scripts/azure_setup.sh` does steps 1 to 4 and prints the DNS records for
step 5. In the Azure portal, open Cloud Shell (the `>_` icon, Bash), then:

```bash
git clone https://github.com/RileyK05/Stacks && cd Stacks
DOMAIN=stacks.example.com bash scripts/azure_setup.sh
```

Use your own domain. It creates the database, the web app and their
settings, and sets the GitHub secret and variable if you sign in to `gh`
when it asks. Add the DNS records it prints, then finish with
`DOMAIN=stacks.example.com bash scripts/azure_setup.sh domain`. The sections
below are the same steps by hand.

## 1. Create the database

Portal: **Create a resource → Azure Database for PostgreSQL → Flexible server**.

1. Workload type **Development**. Then, to stay inside the free allowance:
   - Compute: **Burstable, B1ms**.
   - Storage: **32 GB**, with **storage auto-grow off**.
   - High availability: **off**.
   - Backups: the default retention, **geo-redundant backup off**.
2. Pick the newest PostgreSQL version offered, and one region you'll use for
   everything (the web app goes in the same one).
3. Authentication: PostgreSQL authentication. Choose an admin user name and a
   strong password.
4. Networking: **Public access**, and tick **Allow public access from any
   Azure service within Azure to this server**. Add no other rules.
5. After it's created, open **Connect** (or Cloud Shell with `psql`), sign in
   as the admin, and give the app its own role and database:

   ```sql
   CREATE ROLE stacks_app LOGIN PASSWORD 'choose-a-strong-password';
   GRANT stacks_app TO CURRENT_USER;
   CREATE DATABASE stacks OWNER stacks_app;
   ```

   Why a separate role: accounts are kept apart by row-level security, and a
   role that can bypass it (a superuser, or one with `BYPASSRLS`) would see
   every account's rows. A role you create like this has neither. The app
   connects as `stacks_app` and owns the tables it creates.

Your connection string (for step 3), with your values in place of the
capitals:

`postgresql://stacks_app:PASSWORD@SERVER_NAME.postgres.database.azure.com:5432/stacks?sslmode=require` <!-- scan-secrets: allow (a template, not a credential) -->

If the password has characters like `@`, `:`, `/` or `#`, URL-encode them
(`@` becomes `%40`), or pick a password without them.

## 2. Create the web app

Portal: **Create a resource → Web App**.

1. Publish **Code**, runtime stack **Python 3.12**, operating system **Linux**,
   the same region as the database.
2. Pricing plan: **Basic B1**.
3. The name becomes `NAME.azurewebsites.net`; you'll need it in step 4.

## 3. Configure the web app

**Settings → Configuration → General settings**

- Startup command: `bash scripts/azure_start.sh`
- **SCM Basic Auth Publishing Credentials: On** (needed for the publish
  profile in step 4).

**Settings → Environment variables → App settings** (add each, then Apply):

| Name | Value |
|---|---|
| `APP_ENV` | `production` |
| `STACKS_PG_DSN` | the connection string from step 1 |
| `STACKS_KEY_ENCRYPTION_KEY` | a new key: run the command below once and paste its output |
| `STACKS_PUBLIC_URL` | `https://` and your domain, for example `https://stacks.example.com` |
| `APP_DATA_DIR` | `/home/stacks-data` |
| `SCM_DO_BUILD_DURING_DEPLOYMENT` | `true` |
| `WEBSITES_CONTAINER_START_TIME_LIMIT` | `600` |
| `STACKS_PLATFORM_ANTHROPIC_KEY` | optional: a key for answers on Stacks credits. Without it, accounts can still use their own key. |

Generate the encryption key in the portal's Cloud Shell (the `>_` icon), or
any machine with Python and `cryptography`:

```bash
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Keep that key safe: it encrypts accounts' saved provider keys, and losing it
means those keys can't be read back.

The app refuses to start in production if any of the first four is missing
or unsafe. That's deliberate.

## 4. Connect GitHub

1. Web app **Overview → Download publish profile**. It's a file with a
   password in it: don't commit or share it.
2. GitHub repo **Settings → Secrets and variables → Actions**:
   - **Secrets** tab: new secret `AZURE_WEBAPP_PUBLISH_PROFILE`, paste the
     whole file.
   - **Variables** tab: new variable `AZURE_WEBAPP_NAME`, the web app's name.
3. **Actions → Deploy web (Azure) → Run workflow**. The first deploy takes a
   while: App Service installs the Python packages, and the first start
   creates the database tables.
4. Open `https://NAME.azurewebsites.net`. The sign-in page should load.

Until the variable exists, the workflow skips itself instead of failing.

## 5. Point your domain at it

Web app **Settings → Custom domains → Add custom domain**:

1. Domain provider: **All other domain services**. TLS/SSL: **App Service
   Managed Certificate** (free).
2. Enter the domain. Azure then shows the DNS records to add.
3. At your registrar, add what it shows. For a subdomain like `www` or
   `stacks`, that's a **CNAME** to `NAME.azurewebsites.net` plus a **TXT**
   record `asuid.<subdomain>` with the verification ID. For the bare domain
   it's an **A** record to the IP shown plus a **TXT** record `asuid`.
4. Back in Azure, **Validate**, then **Add**. The certificate is issued and
   bound for you; DNS can take minutes to hours to spread.
5. Make sure `STACKS_PUBLIC_URL` matches the address people will use.

## 6. Set a budget alert

**Cost Management → Budgets → Add**: a monthly budget of about $30 with an
email alert at 80%. Credits run out quietly otherwise.

## Known gaps before inviting other people

- **Email isn't sent yet.** V1 has no email provider: confirmation and reset
  links are printed to the server log. You can read your own in the web app's
  **Log stream**, which is fine for a private preview but not for strangers
  signing up.
- **Everyone shares one IP for throttling.** Behind App Service's front end,
  the app sees the front end's address, not the visitor's
  (`trust_forwarded_for = false` in `configs/auth.toml`). Sign-in lockouts
  and rate limits therefore count all visitors together. This needs a code
  change that reads App Service's client-IP header safely.
- **B1 has 1.75 GB of memory.** The API and the worker can each load the
  embedding model. If the app restarts under load, move the plan up to B2.
- **Uploads live on the app's disk.** Fine for one instance; object storage
  (DE-06) comes before scaling out.
