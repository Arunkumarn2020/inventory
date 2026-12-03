#!/usr/bin/env bash
set -euo pipefail

python manage.py migrate --noinput
if [[ -n "${INVENTORY_IMPORT_PATH:-}" ]]; then
  python manage.py setup_inventory --from-backup "$INVENTORY_IMPORT_PATH" --keep-existing --require-owner
else
  python manage.py setup_inventory --require-owner
fi
exec python -m gunicorn kitchenstock.wsgi:application --bind "0.0.0.0:${PORT:-8000}"
