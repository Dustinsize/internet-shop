#!/bin/bash
# Объекты, которым нужны креды из .env: пользователь только для чтения и словарь товаров.
# Запускается entrypoint-ом образа ClickHouse при первом старте (после 01_schema.sql).
# Тело в подоболочке: если entrypoint не запустит файл, а подключит через `source`,
# настройки shell не протекут в entrypoint, а ошибка всё равно остановит инициализацию.
(
set -euo pipefail

: "${CLICKHOUSE_USER:?}" "${CLICKHOUSE_PASSWORD:?}" "${CLICKHOUSE_RO_USER:?}" "${CLICKHOUSE_RO_PASSWORD:?}"

# CREATE USER и CREATE DICTIONARY — DDL, параметры запроса ({name:Type}) он не принимает, поэтому значения
# из .env подставляются в текст SQL. Чтобы они не могли его сломать, сначала проверяем их формат.
[[ "$CLICKHOUSE_RO_USER" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] \
    || { echo "CLICKHOUSE_RO_USER: допустимы латинские буквы, цифры и _" >&2; exit 1; }
[[ "$CLICKHOUSE_RO_PASSWORD" =~ ^[^\'\\]+$ ]] \
    || { echo "CLICKHOUSE_RO_PASSWORD не должен содержать ' и \\" >&2; exit 1; }

clickhouse client --host 127.0.0.1 --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" --multiquery <<SQL
-- Пользователь для Superset, Jupyter и словаря: только чтение базы shop.
-- Создаётся первым, потому что словарь ниже читает источник от его имени.
CREATE USER IF NOT EXISTS ${CLICKHOUSE_RO_USER} IDENTIFIED WITH sha256_password BY '${CLICKHOUSE_RO_PASSWORD}';
GRANT SELECT ON shop.* TO ${CLICKHOUSE_RO_USER};
GRANT dictGet ON shop.* TO ${CLICKHOUSE_RO_USER};

-- Словарь товаров: держит актуальную версию каталога в памяти.
-- Нужен материализованному представлению: категории нет в таблице фактов,
-- а MV видит только вставляемый блок fact_order_items. dictGet достаёт категорию по product_id.
-- Источник читается от пользователя только для чтения: словарю нужен лишь SELECT из dim_products,
-- права администратора ему ни к чему (принцип наименьших привилегий).
CREATE DICTIONARY IF NOT EXISTS shop.dict_products
(
    product_id  UInt32,
    name        String,
    category    String,
    brand       String,
    base_price  Decimal(12, 2)
)
PRIMARY KEY product_id
SOURCE(CLICKHOUSE(
    QUERY 'SELECT product_id, name, category, brand, base_price FROM shop.dim_products FINAL'
    USER '${CLICKHOUSE_RO_USER}' PASSWORD '${CLICKHOUSE_RO_PASSWORD}'
))
LIFETIME(MIN 30 MAX 60)
LAYOUT(HASHED());
SQL

echo "02_access_and_dictionaries: созданы пользователь ${CLICKHOUSE_RO_USER} и dict_products"
)
