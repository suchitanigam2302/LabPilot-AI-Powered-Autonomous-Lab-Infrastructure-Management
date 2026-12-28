# Running LabPilot in Production

For the person who installs and looks after the server. It covers a small, monitoring-only pilot on one Linux server.

**What was tried, and what was not.** `scripts/check_production.py` starts this whole setup on a developer's computer, checks it, makes a backup and restores it. The recovery and rollback steps below were each practised once in the same way. **Not tried yet:** a real server, a public domain and certificate, a real email provider, and a real managed database.

## What runs

| Service | Purpose | Reachable from the internet |
|---|---|---|
| `proxy` | HTTPS, security headers, the web app's files | Yes, ports 80 and 443 |
| `api` (two) | Web app and agents | Only `/api`, `/agent` and `/readyz`, through the proxy |
| `worker` | Alerts, summaries, email | No |
| `watch` | Emails you when LabPilot itself has a problem | No |
| `postgres`, `backup` | Database and its daily backup, unless you use a managed database | No |
| `api-internal`, `mcp` | Only with `--profile ai` | No |

The dispatcher is missing on purpose. It refuses to run in production until its key is in a key service ([decision S4](IMPLEMENTATION_PLAN.md#62-open-security-decisions)), so **maintenance actions are not available**. Monitoring does not need it.

## Before you start

You need:

- A Linux server with Docker, Compose, Git and Python 3. Its firewall lets in ports 80 and 443, and SSH only from your own addresses.
- A host name, such as `lab.example.com`, whose DNS entry points to the server.
- An account with an email provider that offers SMTP with TLS. Set up SPF and DKIM as the provider describes, or the emails end up in spam.
- A password manager or safe place **outside the server** for two keys.
- A decision about the database:

| | Managed PostgreSQL 18 (recommended) | Database on the same server |
|---|---|---|
| Data lost with the disk | Seconds to minutes, with point-in-time recovery | Up to 24 hours |
| Backups | Made by the provider | Made by the `backup` service; you copy them elsewhere |
| Use | Real colleges | Trials, staging and a first pilot that accepts the loss |

## Install

### 1. Create the backup key

Skip this with a managed database. On **your own computer**, not the server, install [age](https://github.com/FiloSottile/age) and run:

```sh
age-keygen -o labpilot-backup.key
```

It prints the public key, which begins with `age1`. Put the file `labpilot-backup.key` in your safe place. **Without it, no backup can ever be read.** The server gets only the public key, so someone who breaks in cannot read old backups.

### 2. Prepare the settings

On the server:

```sh
git clone <repository> labpilot && cd labpilot
python3 scripts/setup_env.py --production
nano .env.production
```

| Setting | Value |
|---|---|
| `SITE_ADDRESS`, `WEB_URL` | Your host name, and the same with `https://` |
| `VERSION` | A name for this release, such as the date `2027-01-15` |
| `BACKUP_RECIPIENT` | The public key from step 1. With a managed database it stays empty |
| `ALERT_EMAILS` | Who is told when LabPilot itself has a problem, separated by commas. Use a mailbox that does not depend on this server |
| `HEARTBEAT_URL` | See [An outside alarm](#an-outside-alarm). Optional, but without it a lost server goes unnoticed |
| `MAIL_FROM`, `SMTP_*` | From your email provider. `SMTP_SECURITY` is `starttls` (usually port 587) or `tls` (usually 465) |

The passwords in the file are random already. Copy `APP_SECRET_KEY` to your safe place: **after a restore without it, nobody with two-step verification can sign in.** The file can be read only by its owner. Never commit it or send it by email.

### 3. Prepare the database

**On the same server.** The backup service runs as user 999 and needs its own folder:

```sh
sudo install -d -o 999 -m 700 backups
alias labpilot="docker compose --env-file .env.production \
  -f compose.production.yaml -f compose.production-db.yaml"
```

**Managed.** Allow connections only from your server. Then:

1. Create the logins and the database, once, as the provider's administrator. Take the four `APP_…_PASSWORD` values from `.env.production`:

   ```sh
   docker run --rm -it -v "$PWD/infra/postgres/init/01-roles.sh:/roles.sh:ro" \
     --env-file .env.production -e PGHOST=<host> -e PGSSLMODE=require \
     -e POSTGRES_USER=<administrator> -e PGPASSWORD=<administrator password> \
     postgres:18 bash /roles.sh
   ```

2. In the three `…_DATABASE_URL` settings, change `postgres:5432` to your host and port, and add `?ssl=verify-full` at the end.
3. Download the provider's certificate authority file, and enter its path as `DATABASE_CA_FILE`, for example `./database-ca.crt`. Enter the size you rented, in GB, as `DATABASE_SIZE_LIMIT_GB`.
4. Turn on point-in-time recovery, and practise one restore with the provider's own tools.

```sh
alias labpilot="docker compose --env-file .env.production \
  -f compose.production.yaml -f compose.production-managed.yaml"
```

Put the `alias` line in your shell's profile. All later commands use it from the project's folder.

### 4. Start

```sh
labpilot build
labpilot up --detach --wait
labpilot run --rm admin create-organization --name "North College" --admin-email a@example.com
```

The last command prints an invitation link. Send it to the college's administrator in a way that only they can read. Nobody can register without an invitation.

Then check:

- `https://<your host>` opens without a certificate warning.
- "Forgot your password?" sends an email that arrives, and not as spam.
- `labpilot ps` shows every service as healthy. With your own database, that includes the first backup.
- `labpilot stop api` for three minutes, then `labpilot start api`: an alert arrives, and about five minutes after the restart a second one says that it is over.

## Every day

- **Copy the backup folder to another place**, such as object storage with another provider, by a scheduled job. Until you do, a lost server loses the backups too. They are encrypted already.
- `labpilot logs --since 1h worker` shows the log. Failed emails appear there as failed jobs of kind `mail.…`.

## When you get an alert

The `watch` service checks the platform every minute. It sends an email when a problem was there twice in a row, again every 24 hours while it lasts, and once when it was gone for five minutes. It sends emails itself, so it also works when the worker or the database is down. Its emails contain only totals, never names of colleges, computers or people.

It remembers open problems only while it runs. After it restarts, for example with a new version, it reports a lasting problem again, but does not say that an earlier one is over. `admin status` shows the present state.

First look at the overview, which also lists recent unexpected errors:

```sh
labpilot ps
labpilot run --rm admin status
```

| Alert | When | What to do |
|---|---|---|
| The API does not answer | No good answer from `/readyz` | `labpilot logs --since 15m api`, then `labpilot restart api` |
| The database does not answer | No connection within 10 seconds | `labpilot logs --since 15m postgres`, or the provider's status page |
| The worker has stopped | No sign of life for 5 minutes | `labpilot logs --since 15m worker`, then `labpilot restart worker` |
| Work is waiting too long | A job is more than 10 minutes late | The same. If only emails wait, check the email provider |
| Background jobs fail | 3 or more given up within an hour | Look for `"job_failed"` and `"mail_failed"` in the worker's log |
| Computers are not being checked | A college was last checked more than 5 minutes ago | The same. Meanwhile, its staff see "Checks delayed" |
| Many computers went silent together | At least 10, and half of those seen within the last hour | One college only: ask whether its power or network is down. Several: check the domain, the certificate and the server's network |
| Unexpected errors | 5 or more within 15 minutes | Find the reference from `admin status` in the log, and report it to the developers |
| There is no recent backup | More than 26 hours | `labpilot logs backup`. Often the disk is full or the folder has the wrong owner |
| The server's disk is almost full | Less than 10% is free | Remove old images with `docker image prune`, then look for large files |
| The database is almost full | 80% of `DATABASE_SIZE_LIMIT_GB` | Enlarge it at the provider |

An error report contains only the type of the error, its place in our code, a count and the reference. The log on the server has the full message, **which can contain personal data**. Remove such data before you pass a log on.

### An outside alarm

If the whole server is lost, `watch` is lost too. An outside service must notice that:

1. Create a check at a service that expects regular calls ("heartbeat" or "cron monitoring") and raises the alarm when they stop. Set it to one call a minute, with five minutes of patience.
2. Enter its address as `HEARTBEAT_URL` and run `labpilot up --detach --wait`.

The call contains nothing about your platform. It is also left out while a problem exists that could not be emailed, so a broken email account is noticed too. In addition, let an outside service open `https://<your host>/readyz` every minute. Only that notices a wrong DNS entry, an expired certificate or a stopped proxy.

## Install a new version

Try it on [staging](#staging) first.

```sh
labpilot exec backup backup once        # own database only
git pull
nano .env.production                    # change VERSION; keep a note of the old one
python3 scripts/setup_env.py --production   # adds new settings, changes none
labpilot build
labpilot up --detach --wait
```

The database is changed first, then the containers are replaced. Expect a short interruption. Agents keep their readings and send them afterwards.

**To go back**, set `VERSION` to the old name again, and run:

```sh
labpilot up --detach --wait --no-deps api worker proxy
```

`--no-deps` matters: the old version does not know the newest database change and would refuse to start. This works while the old version can use the new database, which our [migration rules](DATABASE_SCHEMA.md#14-migration-rules) ask for. Release notes must say when it cannot.

Remove images of old versions from time to time with `docker image rm`, but keep the previous one. Rebuild at least monthly with `labpilot build --pull --no-cache`, because that brings security updates of the base images. Update the server's own system too.

## Backups

These sections are for the database on the same server.

The `backup` service writes one encrypted file a day to `BACKUP_DIR`, and one at each start. It keeps them for 30 days (`BACKUP_KEEP_DAYS`). It becomes unhealthy when the newest is older than 26 hours.

### Practise a restore

Do this once before the first college, and then every three months. It uses a second, empty database in memory and never touches the real one. Bring the private key on a USB stick or type it in, and do not leave it on the server:

```sh
ls backups
labpilot run --rm -T drill restore autopilot-<time>.dump.age < /media/usb/labpilot-backup.key
labpilot run --rm -T drill verify
labpilot --profile drill rm --stop --force drill-db
```

`verify` prints how much the copy holds, and checks the audit log and the separation of colleges. Compare it with `labpilot exec backup backup verify`. Write down the date and how long it took.

### Recover a lost server

1. Prepare a new server as above, with your saved copy of `.env.production`. If you have only `APP_SECRET_KEY`, create a new file and put that value in.
2. Copy the newest backup into the backup folder.
3. Start only the database, restore, then start the rest:

   ```sh
   labpilot build
   labpilot up --detach --wait postgres
   labpilot run --rm -T --no-deps backup restore autopilot-<time>.dump.age < labpilot-backup.key
   labpilot up --detach --wait
   labpilot exec backup backup verify
   ```

4. Delete the private key from the server, and point the DNS entry to the new address.

A restore refuses a database that already has tables, so it cannot overwrite anything by mistake.

Computers that joined, and passwords that changed, after the backup was made are back in their old state. Such computers must be enrolled again. If a break-in caused the loss, also replace every secret.

## Accounts

| Problem | Command |
|---|---|
| Forgotten password | The person uses "Forgot your password?" |
| The same, but email does not work | `labpilot run --rm admin reset-password person@example.com` prints a link |
| Lost phone and recovery codes | `labpilot run --rm admin reset-mfa person@example.com` |
| New member of our support team | `labpilot run --rm admin add-support person@example.com` |

**First verify who is asking**, by calling a number you already know. These commands give access to an account.

## Staging

Use a second, smaller server with its own host name, its own `.env.production` with `APP_ENV=staging`, and its own database. Share no passwords or keys with production. Use invented data only; the [simulator](../README.md#monitor-computers) provides it. Never restore a production backup there.

## Change a secret

Change the value, then run `labpilot up --detach --wait`.

| Secret | What happens |
|---|---|
| `TOKEN_SIGNING_SECRET`, `MCP_SERVICE_SECRET`, `WORKER_SERVICE_SECRET` | Only running AI requests fail |
| `SMTP_PASSWORD` | Nothing else |
| `APP_API_PASSWORD` and other database passwords | First change the password in the database (`ALTER ROLE … PASSWORD …`), then here |
| `APP_SECRET_KEY` | **Everyone loses two-step verification** and needs `reset-mfa`. Change it only after a break-in |

## Known limits

- **One server.** If it fails, monitoring stops until you recover it. The two API containers protect against a crashed container, not a lost server.
- **Secrets are in one file**, `.env.production`. Containers get them as files, not as visible settings. Anyone with root or Docker rights on the server can read them, so keep that group small. A secret manager is the next step.
- **Request limits** for agents and AI clients count per container, so two containers allow twice as much ([SEC3](PRODUCTION_REVIEW.md)). Limits for signing in are shared.
- **Outgoing connections** of the containers are not restricted.
- **Email** that fails is tried again for about 40 minutes, then given up. A person can ask again for a link. A lost alert email is not repeated, but an alert that lasts appears in the next morning summary.
- **AI** needs `--profile ai`, a provider and [decision S3](IMPLEMENTATION_PLAN.md#62-open-security-decisions). It has not been tried in this setup.
