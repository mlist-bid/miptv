#!/usr/bin/env bash
set -euo pipefail
umask 077

base=/opt/miptv
if [[ "$(realpath -- "$(dirname -- "$0")/..")" != "$base" ]]; then
  printf '%s\n' 'Сначала поместите пакет в /opt/miptv и запустите скрипт от его владельца.' >&2
  exit 1
fi
if [[ "$(id -u)" == 0 ]]; then
  printf '%s\n' 'Запустите от существующего непривилегированного владельца /opt/miptv.' >&2
  exit 1
fi
cd "$base"
for dir in venv data logs work work/empty-gconv hls bin; do
  if [[ -L "$dir" ]]; then
    printf 'Символическая ссылка не допускается: %s\n' "$dir" >&2
    exit 1
  fi
  mkdir -p -- "$dir"
done
if [[ -L .env ]]; then
  printf '%s\n' '.env должен быть обычным файлом внутри /opt/miptv.' >&2
  exit 1
fi
if [[ ! -e .env ]]; then
  install -m 600 .env.example .env
fi
chmod 600 .env

export TMPDIR="$base/work"
export PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_CONFIG_FILE=/dev/null
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1
if [[ ! -x venv/bin/python ]]; then
  python3.12 -m venv "$base/venv"
fi
venv/bin/python -c 'import sys; assert sys.version_info[:2] == (3, 12)'
venv/bin/python -m pip install -r requirements.txt
venv/bin/python -m miptv migrate
venv/bin/python -m miptv create-admin --login "${1:-admin}"
printf '%s\n' 'Установка завершена. Проверка запуска и команды systemd описаны в docs/DEPLOY.md.'
