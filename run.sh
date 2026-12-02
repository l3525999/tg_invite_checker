#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if [ ! -f .env ]; then cp .env.example .env; fi
echo "Теперь заполните TELEGRAM_API_ID и TELEGRAM_API_HASH в .env и запустите ./start.sh"
