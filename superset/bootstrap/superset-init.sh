#!/bin/bash
# Первичная инициализация Superset: миграции метабазы, администратор, роли и права.
# Запускается одноразовым контейнером superset-init при каждом `docker compose up`; повторный запуск безопасен.
set -euo pipefail

echo "[superset-init] миграции метабазы"
superset db upgrade

echo "[superset-init] администратор ${SUPERSET_ADMIN_USER}"
if ! superset fab list-users 2>/dev/null | grep -q "username:${SUPERSET_ADMIN_USER} "; then
    superset fab create-admin \
        --username "${SUPERSET_ADMIN_USER}" \
        --firstname Admin \
        --lastname Superset \
        --email "${SUPERSET_ADMIN_EMAIL}" \
        --password "${SUPERSET_ADMIN_PASSWORD}"
else
    # пароль всегда совпадает с .env
    superset fab reset-password --username "${SUPERSET_ADMIN_USER}" --password "${SUPERSET_ADMIN_PASSWORD}"
fi

echo "[superset-init] роли и права"
superset init

echo "[superset-init] готово"
