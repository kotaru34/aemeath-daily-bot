# Aemeath Daily Bot

Scheduled fan-art publisher for Debian 12+ LXC. Python, SQLite, Pillow, systemd; no GPU or AI.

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

Set BOT_TOKEN in secrets.env and chat_id in config.toml. Add the bot as a channel administrator with permission to post. Do not commit credentials. Default posting hours are 09, 14, 20 Europe/Berlin; the timer checks every 15 minutes. Missed hours are skipped. The service publishes at most one image per slot.

Danbooru is enabled by default; optional DANBOORU_LOGIN and DANBOORU_API_KEY. Gelbooru requires enabling its config and may require GELBOORU_API_KEY and GELBOORU_USER_ID. Pixiv requires enabling its config and a PIXIV_REFRESH_TOKEN obtained separately. Tags are configurable; verify actual source tags. Only general-rated booru posts and restricted Pixiv safety levels are accepted; metadata is not a guarantee of content safety. Respect artist repost permissions and source terms; attribution alone is not permission.

Caption placeholders: {artist}, {source}, {url}, {key}, {date}. Plain text, max 1024 UTF-16 units. Original images are archived; Telegram receives a resized JPEG. Archive retention defaults to 90 days; fingerprints remain indefinitely.

For a custom archive/database location, create the directory writable by aemeath and add it to ReadWritePaths via systemctl edit aemeath.service. Keep database and lock on a local filesystem.

## Operations

```sh
systemctl list-timers aemeath.timer
journalctl -u aemeath.service -n 100
sudo -u aemeath /opt/aemeath/.venv/bin/python /opt/aemeath/bot.py stats
systemctl disable --now aemeath.timer
```

Ambiguous Telegram outcomes remain pending permanently to avoid duplicate sends. Inspect pending records before manually changing state. No image is guaranteed in every slot. Source failures are isolated. dHash is heuristic, not robust against arbitrary cropping or edits. The implementation has not yet been validated against live APIs or a real Telegram channel.
