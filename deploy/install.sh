#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
apt-get update
apt-get install -y python3 python3-venv ca-certificates
id aemeath >/dev/null 2>&1 || useradd --system --home /var/lib/aemeath --shell /usr/sbin/nologin aemeath
install -d /opt/aemeath /etc/aemeath
install -d -o aemeath -g aemeath -m 750 /var/lib/aemeath
install -m 644 bot.py db.py admin.py quality.py requirements.txt /opt/aemeath/
python3 -m venv /opt/aemeath/.venv
/opt/aemeath/.venv/bin/pip install -r /opt/aemeath/requirements.txt
test -e /etc/aemeath/config.toml || install -m 644 config.example.toml /etc/aemeath/config.toml
if ! test -e /etc/aemeath/secrets.env; then
  install -m 600 /dev/null /etc/aemeath/secrets.env
  printf 'BOT_TOKEN=\nDATABASE_URL=\n' > /etc/aemeath/secrets.env
fi
install -m 644 deploy/aemeath.{service,timer} deploy/aemeath-admin.service /etc/systemd/system/
systemctl daemon-reload
echo 'Edit /etc/aemeath/config.toml and /etc/aemeath/secrets.env, then systemctl enable --now aemeath.timer'
