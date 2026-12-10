Records
=======

Records is a small self-hosted cataloging app for personal collections. Use it to track things you own, want, made, found, or need to remember: vinyl records, books, recipes, knitting patterns, tools, parts, plants, games, supplies, and other collections.

The goal is a fast personal database that works like a searchable secondary memory. If you forget whether you own a book, pattern, record, tool, or recipe, search Records and find it quickly.

Records is designed to run locally on a normal computer or Raspberry Pi and be accessed from a phone, tablet, or laptop over your LAN or over Tailscale.

## Stack

- Python
- FastAPI
- SQLModel / SQLAlchemy
- SQLite
- Jinja2 templates
- HTMX for small interactive updates
- Hand-written CSS
- uv for dependency and project management
- systemd for Raspberry Pi startup

There is no React, Vue, Svelte, Node build step, Tailwind, Bootstrap, or NiceGUI interface.

## Features

- Create, edit, delete, and view categories.
- New databases start with removable `Vinyls` and `Books` categories.
- Create, edit, delete, and view entries.
- Store title, creator, notes, tags, source URL, and optional image URL/path.
- Look up source and image links from supported collection providers while creating or editing entries.
- Attach one image or PDF document to an entry.
- Search entries by title, creator, notes, tags, and category.
- Filter entries by category, creator, and tag.
- View dense database-style entry detail pages.
- Optional single-password login and logout.
- Use from a desktop browser or phone browser.
- Add to iPhone home screen with the included app icon.
- Store data in a local SQLite database.

## Project layout

```text
src/records/
  __main__.py              # `python -m records` entrypoint
  main.py                  # FastAPI app, routes, template setup
  db.py                    # SQLite path, engine, startup migrations
  models.py                # SQLModel models
  repo.py                  # CRUD/search helper functions
  templates/               # Jinja2 pages and HTMX partials
  static/css/records.css   # hand-written dark UI CSS
  static/favicon.svg       # browser favicon
  static/apple-touch-icon.png
  static/site.webmanifest
deploy/
  records.service          # hardened systemd unit for rpiserver
  deploy_pi.sh             # rsync + uv sync + restart + health check
  backup.sh                # ad-hoc online SQLite + uploads snapshot
```

## Data model

Records currently has two main tables.

### Category

- `id`
- `name`
- `description`
- `created_at`
- `updated_at`

Categories are broad buckets such as `Books`, `Records`, `Recipes`, `Knitting Patterns`, or `Tools`.
New databases are seeded with `Vinyls` and `Books`. Those categories are ordinary categories: you can rename or delete them, and Records will not recreate them after the initial database setup.

### Entry

- `id`
- `category_id`
- `title`
- `creator`
- `notes`
- `tags`
- `source_url`
- `image_url`
- `document_filename`
- `document_original_name`
- `document_content_type`
- `created_at`
- `updated_at`

Tags are stored as a comma-separated string for now. This keeps the app simple and fast for the rough local version.

## Link and image lookup

The entry form includes a `Look up links` button for supported default categories. Lookup fills the existing editable `Source URL` and `Image URL or path` fields only after you choose a result.

### Vinyls

For `Vinyls`, Records searches Apple's public iTunes Search API for album matches.

- Source URL uses the Apple Music/iTunes album URL when Apple returns a match.
- Image URL uses Apple album artwork when available.
- If Apple does not return a usable album, Records offers a Spotify search URL as the source fallback.
- Spotify is not called through the Spotify API; no Spotify credentials are required.

### Books

For `Books`, Records searches Google Books and Open Library for metadata and cover images.

- Goodreads and Fable choices use matched book metadata to fill source URL and image URL together.
- Google Books and Open Library choices are also available when you prefer those source URLs.
- Goodreads and Fable are not scraped and are not treated as structured metadata providers.
- If no provider result is useful, enter the source and image links manually.

## Requirements

- Python 3.13 or newer, as configured in `pyproject.toml`
- uv
- SQLite, included with Python on normal installs

Install uv using the official instructions:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Then restart your shell or make sure uv is on your `PATH`.

## Run locally

Clone the repo and install dependencies:

```bash
uv sync
```

Start Records:

```bash
uv run python -m records
```

Open:

```text
http://127.0.0.1:8000
```

The startup output also prints a `Phone/LAN URL` such as `http://192.168.68.60:8000` when a LAN address can be detected.

You can also run the FastAPI app directly with uvicorn:

```bash
uv run uvicorn records.main:app --host 0.0.0.0 --port 8000
```

The app initializes the SQLite database automatically at startup.

## Database location

By default, Records stores data in `records.db` in the directory where you start the app.
Uploaded documents/images are stored in an `uploads/` directory next to the database.

To store the database somewhere else, set `RECORDS_DB_PATH`:

```bash
RECORDS_DB_PATH=/home/pi/.local/share/records/records.db uv run python -m records
```

To store uploads somewhere else, set `RECORDS_UPLOAD_DIR`:

```bash
RECORDS_UPLOAD_DIR=/home/pi/.local/share/records/uploads uv run python -m records
```

For a Raspberry Pi or other always-on server, storing the database under `~/.local/share/records/` is cleaner than keeping it in the Git checkout.

Create that directory if needed:

```bash
mkdir -p /home/pi/.local/share/records
```

## Password login

Records can protect the app with a single shared password. Authentication is enabled when `RECORDS_PASSWORD_HASH` is set.

Generate a password hash:

```bash
uv run python -m records.auth 'choose-a-long-password'
```

The command prints a value that starts with `pbkdf2_sha256$...`. Store that hash, not the raw password, in your service configuration.
The text inside the quotes is the password you will type into the login form.

Generate a session secret:

```bash
uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
```

The session secret signs the browser cookie that keeps you logged in. Use a different value from your password hash and keep it private.

Run locally with auth enabled:

```bash
RECORDS_PASSWORD_HASH='pbkdf2_sha256$...' RECORDS_SESSION_SECRET='long-random-secret' uv run python -m records
```

If you serve Records over HTTPS with Tailscale Serve, also set:

```bash
RECORDS_COOKIE_SECURE=1
```

That marks the login cookie as HTTPS-only. Leave it unset for plain local HTTP testing.

### Password reset email

Records cannot email your current password back to you because only a password hash is stored. Instead, it can email a reset link that lets you choose a new password.

The reset form asks for an email address. A reset email is sent only when that address matches `RECORDS_RECOVERY_EMAIL`; the page always uses a generic response so someone else cannot use it to discover your recovery address.

Configure SMTP in the service environment. Gmail with an app password is the simplest common option:

```ini
Environment=RECORDS_RECOVERY_EMAIL=you@gmail.com
Environment=RECORDS_PUBLIC_URL=https://raspberrypi.<tailnet-name>.ts.net
Environment=RECORDS_SMTP_HOST=smtp.gmail.com
Environment=RECORDS_SMTP_PORT=587
Environment=RECORDS_SMTP_USERNAME=you@gmail.com
Environment=RECORDS_SMTP_PASSWORD=gmail-app-password
Environment=RECORDS_SMTP_FROM_EMAIL=you@gmail.com
```

For Gmail, enable 2-Step Verification on the Google account and create an app password. Use that app password here, not your normal Google account password. See [docs/gmail-smtp.md](docs/gmail-smtp.md) for detailed Gmail setup.

For providers that require implicit SSL on port 465, use:

```ini
Environment=RECORDS_SMTP_PORT=465
Environment=RECORDS_SMTP_SSL=1
```

For Proton Mail, use Proton Mail Bridge and see [docs/proton-mail-smtp.md](docs/proton-mail-smtp.md).

After a successful reset, the new password hash is stored in the SQLite database. `RECORDS_PASSWORD_HASH` remains the initial fallback password hash.

## Access from another device on your LAN

Start the app bound to all network interfaces:

```bash
uv run python -m records
```

Use the printed `Phone/LAN URL`. It should look like `192.168.x.x`, `10.x.x.x`, or `172.16.x.x` through `172.31.x.x`.

Example:

```text
http://192.168.68.60:8000
```

Open that URL from your phone or another computer on the same Wi-Fi/LAN.

If the page does not load:

- Make sure the app is running with `--host 0.0.0.0`, not only `127.0.0.1`.
- Make sure the phone is on the same Wi-Fi network, not cellular.
- Avoid guest Wi-Fi networks; they often block device-to-device LAN access.
- Make sure the browser is using `http://`, not `https://`.
- Allow port `8000` through the firewall.

On systems using UFW:

```bash
sudo ufw allow 8000/tcp
sudo ufw status
```

## Add to iPhone home screen

Records includes a favicon, Apple touch icon, and web manifest.

On iPhone:

1. Open Records in Safari, for example `http://192.168.68.60:8000` or your Tailscale URL.
2. Tap the Share button.
3. Tap `Add to Home Screen`.
4. Confirm the name `Records`.

The home-screen shortcut should use the included Records icon.

## rpiserver deployment

Production runs on `rpiserver` (Raspberry Pi 5) using the files in `deploy/`:

- `deploy/records.service` — hardened systemd unit running `/home/andrew/records/.venv/bin/uvicorn` directly on `127.0.0.1:8000` with `--workers 1` (SQLite single-writer safety), `--proxy-headers --forwarded-allow-ips=127.0.0.1` (so `url_for('static', ...)` emits `https://` URLs behind Tailscale Serve), memory guardrails (`MemoryHigh=384M`, `MemoryMax=512M`), `ProtectHome=read-only`, and `ReadWritePaths=/var/lib/records`.
- `deploy/deploy_pi.sh` — one-command deploy script from a dev machine (or from the dev checkout on rpiserver itself, see below). Resolves `rpiserver` (Tailscale MagicDNS) or `rpiserver.local` (mDNS) unless `PI_HOST` is set, rsyncs app and deploy files (excluding `.venv/`, local `.env*`, databases, and `uploads/`), runs `uv sync --frozen --no-dev`, restarts `records.service`, and verifies `http://127.0.0.1:8000/login` responds before printing RSS memory.
- `deploy/backup.sh` — ad-hoc online SQLite (`sqlite3 .backup` or Python `sqlite3.Connection.backup`) + `uploads/` snapshot script with `PRAGMA integrity_check`, owner-only `0600` `.tar.gz` + `.sha256` output, and retention pruning (`KEEP_DAYS=14`).

### Where development happens

There are two kinds of copies of this code. Only one of them is a Git repo.

| Path | What it is | Git repo? | Edit it? |
| --- | --- | --- | --- |
| `~/projects/Records` on the Mac | Dev checkout | Yes | Yes |
| `~/projects/Records` on rpiserver | Dev checkout (used by t3code / remote agents) | Yes | Yes |
| `~/records` on rpiserver | Deploy target that `records.service` runs from | **No** | **Never** |

GitHub (`origin`, `main`) is the source of truth. Both dev checkouts are ordinary clones: branch, commit, push, and open a PR as usual, and `git pull` on `main` before starting work on either machine so they stay in sync.

`~/records` is not a clone on purpose. `deploy/deploy_pi.sh` overwrites it with rsync (`--delete`) on every deploy, so anything edited there is lost, and edits there change the live app immediately. It holds the synced `src/`, `deploy/`, `pyproject.toml`, `uv.lock`, `.python-version`, `README.md`, and `LICENSE`, plus the production `.venv`.

To run a dev server on rpiserver without touching production (which owns port 8000 and `/var/lib/records`), use another port. Start it from the checkout root with no `RECORDS_*` variables set (check `env | grep RECORDS_`), so it uses the gitignored `records.db` and `uploads/` in the checkout:

```bash
cd ~/projects/Records
uv sync
uv run uvicorn records.main:app --host 127.0.0.1 --port 8001 --reload
```

Keep the dev server's data out of `/var/lib/records`. To open it from another machine, tunnel the port over SSH and browse to `http://127.0.0.1:8001`:

```bash
ssh -N -L 8001:127.0.0.1:8001 andrew@rpiserver
```

### Host layout

- `/home/andrew/records` — synced application code and `.venv` (read-only to the running service). Not a Git repo; see above.
- `/home/andrew/projects/Records` — Git dev checkout on the Pi. Not used by the service.
- `/etc/records/records.env` — `root:root` `0600` environment file loaded via `EnvironmentFile=`. Must set `RECORDS_DB_PATH=/var/lib/records/records.db` and `RECORDS_COOKIE_SECURE=1` (plus `RECORDS_PASSWORD_HASH`, `RECORDS_SESSION_SECRET`, and optional SMTP/recovery variables; `uploads/` defaults to `/var/lib/records/uploads` next to `RECORDS_DB_PATH`).
- `/var/lib/records/` — writable runtime data directory (`records.db` and `uploads/`), owned by `andrew` (`0700`).
- `/var/backups/records/` — local directory for ad-hoc `deploy/backup.sh` snapshots, owned by `andrew` (`0700`).
- `/etc/sudoers.d/records-deploy` — narrow `NOPASSWD` rule allowing `andrew` to run `systemctl restart records.service` for non-interactive deploys.

### Ingress (Tailscale Service)

Records binds only to `127.0.0.1:8000` and is exposed solely through Tailscale Service `svc:records`, which terminates HTTPS on `:443` and proxies to loopback:

```text
https://records.<tailnet>.ts.net  ->  http://127.0.0.1:8000
```

Set `RECORDS_PUBLIC_URL=https://records.<tailnet>.ts.net` in `/etc/records/records.env` if password reset emails are enabled.

### Deploying updates

Deploy from an up-to-date `main` in either dev checkout, after the PR is merged:

```bash
git switch main && git pull
./deploy/deploy_pi.sh
```

On the Mac this deploys over SSH. On rpiserver (detected by hostname), it rsyncs from the checkout it is run in into `~/records` and restarts the service without SSH. It refuses to run unless the checkout is a clean `main`; set `DEPLOY_ALLOW_UNMERGED=1` to override.

Override the target host explicitly if needed:

```bash
PI_HOST=andrew@rpiserver ./deploy/deploy_pi.sh
```

### Backups on rpiserver

Nightly off-host backups of `/var/lib/records` are handled by the host-owned `homelab-backup` restic job, so no per-app systemd backup timer is installed. To take an ad-hoc manual snapshot (for example, before a migration or maintenance):

```bash
/home/andrew/records/deploy/backup.sh
```

Override `RECORDS_DATA_DIR`, `BACKUP_DIR`, or `KEEP_DAYS` via environment variables if needed.

## Raspberry Pi deployment

> This section is a generic guide for setting up a fresh Pi from scratch with a Git clone as the app directory. `rpiserver` doesn't use this layout: see [rpiserver deployment](#rpiserver-deployment) for how it is actually deployed and developed on.

These instructions assume:

- Raspberry Pi username: `pi`
- Repo path: `/home/pi/records`
- Database path: `/home/pi/.local/share/records/records.db`
- App port: `8000`

Adjust paths and username for your Pi.

### 1. Prepare the Pi

Update packages:

```bash
sudo apt update
sudo apt upgrade
```

Install Git and curl if needed:

```bash
sudo apt install git curl
```

Install uv:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Restart your shell or source your profile so `/home/pi/.local/bin/uv` is available.

### 2. Clone Records

```bash
cd /home/pi
git clone <your-repo-url> records
cd /home/pi/records
```

If the repo already exists, update it instead:

```bash
cd /home/pi/records
git pull
```

### 3. Install dependencies

```bash
uv sync
```

### 4. Create the database directory

```bash
mkdir -p /home/pi/.local/share/records
```

### 5. Test manual startup

```bash
RECORDS_DB_PATH=/home/pi/.local/share/records/records.db RECORDS_UPLOAD_DIR=/home/pi/.local/share/records/uploads uv run python -m records
```

From another device on the same LAN, open:

```text
http://<pi-lan-ip>:8000
```

Find the Pi LAN IP with:

```bash
hostname -I
```

Stop the manual server with `Ctrl+C` after confirming it works.

### 6. Create a systemd service

Create `/etc/systemd/system/records.service`:

```bash
sudo nano /etc/systemd/system/records.service
```

Example service:

```ini
[Unit]
Description=Records web app
After=network.target

[Service]
WorkingDirectory=/home/pi/records
ExecStart=/home/pi/.local/bin/uv run uvicorn records.main:app --host 0.0.0.0 --port 8000
Restart=always
User=pi
Environment=RECORDS_DB_PATH=/home/pi/.local/share/records/records.db
Environment=RECORDS_UPLOAD_DIR=/home/pi/.local/share/records/uploads
Environment=RECORDS_PASSWORD_HASH=pbkdf2_sha256$...
Environment=RECORDS_SESSION_SECRET=long-random-secret
Environment=RECORDS_COOKIE_SECURE=1
Environment=RECORDS_RECOVERY_EMAIL=you@gmail.com
Environment=RECORDS_PUBLIC_URL=https://raspberrypi.<tailnet-name>.ts.net
Environment=RECORDS_SMTP_HOST=smtp.gmail.com
Environment=RECORDS_SMTP_PORT=587
Environment=RECORDS_SMTP_USERNAME=you@gmail.com
Environment=RECORDS_SMTP_PASSWORD=gmail-app-password
Environment=RECORDS_SMTP_FROM_EMAIL=you@gmail.com

[Install]
WantedBy=multi-user.target
```

If uv is installed somewhere else, find it with:

```bash
which uv
```

Then adjust `ExecStart`.

### 7. Enable and start the service

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now records.service
sudo systemctl status records.service
```

View logs:

```bash
journalctl -u records.service -f
```

Restart after pulling updates:

```bash
sudo systemctl restart records.service
```

### 8. Open the firewall if needed

If UFW is enabled:

```bash
sudo ufw allow 8000/tcp
sudo ufw status
```

## Remote access with Tailscale

Tailscale lets you access Records remotely without exposing it to the public internet. This is the recommended remote-access option for a personal app without built-in authentication.

Recommended setup:

- Keep Records itself running as local HTTP on the Pi, usually `http://127.0.0.1:8000` or `http://0.0.0.0:8000`.
- Let Tailscale provide the remote HTTPS URL for your phone.
- Do not port-forward Records from your home router to the public internet.

With Tailscale Serve, your phone can use a URL like:

```text
https://raspberrypi.<tailnet-name>.ts.net
```

The FastAPI app does not need to manage certificates directly.

### 1. Install Tailscale on the Pi

Use Tailscale's official install command:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
```

Start and authenticate:

```bash
sudo tailscale up
```

Follow the login URL shown in the terminal.

### 2. Install Tailscale on your phone/laptop

Install Tailscale on the devices you want to use remotely and sign into the same Tailnet account.

### 3. Enable MagicDNS and HTTPS

In the Tailscale admin console:

- Enable MagicDNS.
- Enable HTTPS certificates for your Tailnet.

This lets Tailscale issue a trusted HTTPS certificate for names ending in `.ts.net`.

### 4. Serve Records over Tailscale HTTPS

Make sure Records is already running on the Pi, then run:

```bash
sudo tailscale serve --bg --https=443 http://127.0.0.1:8000
```

Open the HTTPS URL from your phone while connected to Tailscale:

```text
https://raspberrypi.<tailnet-name>.ts.net
```

Use your Pi's actual Tailscale machine name and Tailnet name. You can find the full name in the Tailscale admin console or with:

```bash
tailscale status
```

To check the serve configuration on the Pi:

```bash
tailscale serve status
```

To stop serving Records over Tailscale HTTPS:

```bash
sudo tailscale serve reset
```

### 5. Plain HTTP fallback

If you do not want to use Tailscale Serve yet, you can still access Records over plain HTTP through Tailscale.

Find the Pi's Tailscale address:

On the Pi:

```bash
tailscale ip -4
```

You will get an address similar to:

```text
100.x.y.z
```

Access Records from any device on your Tailnet:

```text
http://100.x.y.z:8000
```

You can also use MagicDNS without HTTPS:

If MagicDNS is enabled in the Tailscale admin console, you can use the Pi hostname instead of the numeric Tailscale IP.

Example:

```text
http://raspberrypi:8000
```

Depending on your Tailnet DNS settings, the full name may look like:

```text
http://raspberrypi.<tailnet-name>.ts.net:8000
```

### 6. Security notes for Tailscale

- Records currently has no login screen.
- Anyone with network access to the app URL can use it.
- Tailscale access is usually appropriate for personal use because only devices in your Tailnet can reach the Pi.
- Tailscale HTTPS protects the browser connection to the Pi, but it does not add app-level login.
- Do not port-forward Records directly from your router to the public internet unless you add authentication or place it behind a trusted auth proxy.

## Updating the app on the Pi

This applies to the generic setup above. On `rpiserver`, `~/records` isn't a repo, so use `./deploy/deploy_pi.sh` instead (see [Deploying updates](#deploying-updates)).

```bash
cd /home/pi/records
git pull
uv sync
sudo systemctl restart records.service
```

Check logs if it does not start:

```bash
journalctl -u records.service -n 100 --no-pager
```

## Backups

Records stores data in a SQLite database file. Back up that file regularly.
If you use document/image uploads, back up the uploads directory too.

If using the example Pi path:

```bash
cp /home/pi/.local/share/records/records.db /home/pi/records-backup-$(date +%F).db
tar -czf /home/pi/records-uploads-backup-$(date +%F).tar.gz -C /home/pi/.local/share/records uploads
```

For safer backups while the app may be running, use SQLite's backup command:

```bash
sqlite3 /home/pi/.local/share/records/records.db ".backup '/home/pi/records-backup.db'"
```

Copy backups to another machine periodically.

## Troubleshooting

### The app works on the Pi but not from my phone

- On the local LAN without Tailscale Serve, use `http://<pi-lan-ip>:8000`, not `https://`.
- For remote access with Tailscale Serve, use the Tailscale HTTPS URL, for example `https://raspberrypi.<tailnet-name>.ts.net`.
- Make sure the app is running with `--host 0.0.0.0`.
- Make sure the phone is on the same Wi-Fi network.
- Disable guest Wi-Fi or client isolation.
- Allow port `8000/tcp` through the firewall.
- If using Tailscale, make sure the phone is connected to Tailscale and signed into the same Tailnet.

### `uv run uvicorn` does not start

Try the module form:

```bash
uv run python -m uvicorn records.main:app --host 0.0.0.0 --port 8000
```

If your shell has an old virtualenv active, deactivate it or run:

```bash
deactivate
uv sync --reinstall
```

### The service fails under systemd

Check logs:

```bash
journalctl -u records.service -n 100 --no-pager
```

Common causes:

- `WorkingDirectory` path is wrong.
- `ExecStart` uv path is wrong.
- `User` does not match the repo/database owner.
- `RECORDS_DB_PATH` parent directory does not exist.
- Port `8000` is already in use.

### Find what is listening on port 8000

```bash
ss -ltnp '( sport = :8000 )'
```

## Current limitations

- Authentication is currently a single shared password, not per-user accounts.
- Attachments are limited to one JPG, PNG, WebP, GIF, or PDF per entry.
- Tags are comma-separated text, not a normalized many-to-many tag table.
- Search uses simple SQL matching rather than full-text search.
- Startup migrations are intentionally small and local-first, not Alembic migrations.

## Suggested future improvements

- Add passkey/WebAuthn login for Face ID or Touch ID.
- Add image upload and thumbnail handling.
- Add export/import tools.
- Add SQLite full-text search.
- Add tag management and tag rename tools.
- Add per-category custom fields.
- Add backup/restore commands.
