# Aemeath Daily Bot

Scheduled fan-art publisher for Debian 12+ LXC. Python, PostgreSQL, Pillow, systemd; no GPU or AI.

## Install

As root inside the container:

```sh
apt-get update
apt-get install -y git
git clone https://github.com/kotaru34/aemeath-daily-bot.git
cd aemeath-daily-bot
bash deploy/install.sh
nano /etc/aemeath/config.toml
nano /etc/aemeath/secrets.env
systemctl enable --now aemeath.timer
```

Create a dedicated database and login on Tethys-Vault (PostgreSQL 18), owned by that login. Set DATABASE_URL in secrets.env to a libpq connection string with sslmode=verify-full and sslrootcert pointing to the trusted CA. Use the certificate-matching hostname or IP. The service initializes its own schema. Set BOT_TOKEN in secrets.env and chat_id in config.toml. Add the bot as a channel administrator with permission to post. Do not commit credentials. Default posting hours are 09, 14, 20 Europe/Berlin; the timer checks every 15 minutes. Missed hours are skipped. The service publishes at most one image per slot.

Danbooru is enabled by default; optional DANBOORU_LOGIN and DANBOORU_API_KEY. Gelbooru requires enabling its config and may require GELBOORU_API_KEY and GELBOORU_USER_ID. Pixiv requires enabling its config and a PIXIV_REFRESH_TOKEN obtained separately. Tags are configurable; verify actual source tags. Only general-rated booru posts and restricted Pixiv safety levels are accepted; metadata is not a guarantee of content safety. Respect artist repost permissions and source terms; attribution alone is not permission.

Caption placeholders: {artist}, {source}, {url}, {key}, {date}. Plain text, max 1024 UTF-16 units. Original images are archived; Telegram receives a resized JPEG. Archive retention defaults to 90 days; fingerprints remain indefinitely.

For a custom archive location, create the directory writable by aemeath and add it to ReadWritePaths via systemctl edit aemeath.service.

## Operations

```sh
systemctl list-timers aemeath.timer
journalctl -u aemeath.service -n 100
sudo systemd-run --wait --pipe --uid=aemeath -p EnvironmentFile=/etc/aemeath/secrets.env /opt/aemeath/.venv/bin/python /opt/aemeath/bot.py stats
systemctl disable --now aemeath.timer
```

Ambiguous Telegram outcomes remain pending permanently to avoid duplicate sends. Inspect pending records before manually changing state. No image is guaranteed in every slot. Source failures are isolated; candidates are persisted in PostgreSQL before publication. Existing SQLite deployments require an explicit history migration before enabling the timer; do not start against an empty database if posts already exist. dHash is heuristic, not robust against arbitrary cropping or edits. The implementation has not yet been validated against live APIs or a real Telegram channel.

## Private Telegram administration

Add ADMIN_IDS=123456789 to /etc/aemeath/secrets.env (your numeric Telegram user ID, not channel ID). Multiple IDs may be comma-separated. Enable with systemctl enable --now aemeath-admin.service. Open the bot privately and send /start. Settings overrides are persisted in PostgreSQL; /reset hours (or caption, paused, source name) restores file defaults. Pause affects automatic posting only. Publish now requires confirmation and uses a separate slot. Archive path and credentials remain host-managed. Stop the admin service before downgrading schema version 2. Never run another getUpdates consumer with the same token.

## Source diagnostics and alerts

Configure GELBOORU_API_KEY and GELBOORU_USER_ID, or PIXIV_REFRESH_TOKEN, in /etc/aemeath/secrets.env. Keep sources disabled until a probe succeeds. Use the actual configured character tag for each provider.

    sudo systemd-run --wait --pipe --uid=aemeath -p EnvironmentFile=/etc/aemeath/secrets.env /opt/aemeath/.venv/bin/python /opt/aemeath/bot.py --source gelbooru check-source

Repeat with pixiv. Probes fetch metadata and up to five sample images, never publish. A busy publisher may prevent the probe. Enable via /source gelbooru on or /source pixiv on after success. Three consecutive source failures trigger a private admin alert, repeated at most daily after successful delivery, with recovery notification. Crop hashes are heuristic, not guaranteed recognition. Existing hashes remain compatible.

Integration tests require a disposable PostgreSQL database via TEST_DATABASE_URL. CI uses PostgreSQL 18.
