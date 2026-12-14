-- =====================================================================================
-- Схема «звезда» интернет-магазина.
--   Факт:       fact_order_items  (зерно: одна строка = одна позиция заказа, товар × заказ)
--   Измерения:  dim_products, dim_clients, dim_date
-- Скрипт выполняется автоматически при первом старте контейнера ClickHouse
-- (каталог /docker-entrypoint-initdb.d). Все DDL идемпотентны (IF NOT EXISTS).
-- =====================================================================================

CREATE DATABASE IF NOT EXISTS shop;

-- -------------------------------------------------------------------------------------
-- DIM_DATE — календарь. Заполняется один раз на 2024–2030 годы.
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shop.dim_date
(
    date_id      UInt32 COMMENT 'Ключ даты в формате YYYYMMDD',
    date         Date,
    day_of_week  UInt8  COMMENT '1 = понедельник … 7 = воскресенье',
    day_name     LowCardinality(String),
    is_weekend   UInt8,
    month        UInt8,
    month_name   LowCardinality(String),
    quarter      UInt8,
    year         UInt16
)
ENGINE = MergeTree
ORDER BY date_id
COMMENT 'Измерение «Дата»';

INSERT INTO shop.dim_date
SELECT
    toYYYYMMDD(d)                                                                       AS date_id,
    d                                                                                   AS date,
    toDayOfWeek(d)                                                                      AS day_of_week,
    ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'][toDayOfWeek(d)]                           AS day_name,
    toDayOfWeek(d) >= 6                                                                 AS is_weekend,
    toMonth(d)                                                                          AS month,
    ['Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь', 'Июль', 'Август', 'Сентябрь',
     'Октябрь', 'Ноябрь', 'Декабрь'][toMonth(d)]                                         AS month_name,
    toQuarter(d)                                                                        AS quarter,
    toYear(d)                                                                           AS year
FROM
(
    SELECT toDate('2024-01-01') + number AS d
    FROM numbers(dateDiff('day', toDate('2024-01-01'), toDate('2031-01-01')))
)
WHERE (SELECT count() FROM shop.dim_date) = 0;

-- -------------------------------------------------------------------------------------
-- DIM_PRODUCTS — каталог товаров (SKU).
-- Скидка у товара меняется со временем, а UPDATE в ClickHouse нет, поэтому каждое изменение —
-- новая версия строки. ReplacingMergeTree(updated_at) оставляет последнюю версию,
-- читать актуальный справочник нужно через FINAL (или через словарь dict_products).
-- non_replicated_deduplication_window — как у остальных таблиц: без него ClickHouse игнорирует
-- insert_deduplication_token, и повтор пачки после сбоя записал бы её второй раз.
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shop.dim_products
(
    product_id      UInt32,
    name            String,
    category        LowCardinality(String),
    brand           LowCardinality(String),
    base_price      Decimal(12, 2) COMMENT 'Базовая (каталожная) цена',
    color           LowCardinality(String),
    size            LowCardinality(String),
    discount_pct    UInt8 COMMENT 'Размер скидки, % (0 — акции нет)',
    discount_start  Nullable(DateTime) COMMENT 'Начало текущей или ближайшей акции',
    discount_end    Nullable(DateTime) COMMENT 'Окончание текущей или ближайшей акции',
    updated_at      DateTime64(3) COMMENT 'Версия строки'
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY product_id
SETTINGS non_replicated_deduplication_window = 1000
COMMENT 'Измерение «Товар»';

-- -------------------------------------------------------------------------------------
-- DIM_CLIENTS — клиенты. Пополняется потоком регистраций от генератора.
-- ReplacingMergeTree по client_id делает повторную вставку того же клиента безопасной.
-- Справочники маленькие (тысячи строк), поэтому партиционирование им не нужно.
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shop.dim_clients
(
    client_id      UInt32,
    gender         LowCardinality(String) COMMENT 'М / Ж',
    age_group      LowCardinality(String),
    reg_city       LowCardinality(String) COMMENT 'Город регистрации',
    registered_at  DateTime COMMENT 'Момент регистрации (время события в потоке)',
    reg_date       Date DEFAULT toDate(registered_at) COMMENT 'Дата регистрации'
)
ENGINE = ReplacingMergeTree
ORDER BY client_id
SETTINGS non_replicated_deduplication_window = 1000
COMMENT 'Измерение «Клиент»';

-- -------------------------------------------------------------------------------------
-- FACT_ORDER_ITEMS — позиции заказов.
--  * line_amount — сумма ПОЗИЦИИ (quantity × unit_price − discount_amount), полностью аддитивна.
--    Сумму заказа здесь не храним: на зерне «позиция» она повторялась бы в каждой строке
--    заказа и SUM давал бы двойной счёт. Сумма заказа = SUM(line_amount) по order_id (см. v_orders).
--  * Атрибуты заказа (order_datetime, client_id, payment_method, order_status) зависят от order_id,
--    генератор пишет их одинаковыми во все строки заказа.
--  * Статус фиксируется на момент оформления: ClickHouse — append-only, и MV агрегирует строку
--    в момент вставки, поэтому «перевод» статуса задним числом сломал бы агрегаты.
--  * date_id вычисляется самим ClickHouse из order_datetime — ключ на DIM_DATE всегда согласован.
--  * PARTITION BY месяц: старые месяцы легко удалять/переносить (правило schema-partition-lifecycle).
--  * ORDER BY начинается с toDate(order_datetime): фильтр по периоду есть почти в каждом запросе,
--    а Superset и Jupyter фильтруют именно по order_datetime. Условие `order_datetime >= …`
--    ClickHouse переносит на toDate(order_datetime) (функция монотонна), и первичный индекс
--    отсекает лишние дни — это видно в EXPLAIN indexes = 1 (секция PrimaryKey).
--    Раньше ключ начинался с date_id: связь date_id = toYYYYMMDD(order_datetime) задана только
--    через DEFAULT, оптимизатор её не видит, и фильтр по времени отсекал лишь месячные партиции
--    (правила schema-pk-prioritize-filters, schema-pk-filter-on-orderby). Дата (2 байта на значение
--    в индексе, ~30 значений) — грубая колонка с низкой кардинальностью, дальше product_id
--    (разрезы по товарам и категориям), потом уникальные id (schema-pk-cardinality-order).
--  * non_replicated_deduplication_window: генератор при повторе неудачной вставки шлёт тот же
--    insert_deduplication_token, и ClickHouse не записывает пачку дважды.
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shop.fact_order_items
(
    order_item_id    UInt64,
    order_id         UInt64,
    order_datetime   DateTime,
    date_id          UInt32 DEFAULT toYYYYMMDD(order_datetime),
    product_id       UInt32,
    client_id        UInt32,
    payment_method   LowCardinality(String),
    quantity         Int32 COMMENT 'Знаковый: аномалии с количеством ≤ 0 тоже должны записаться',
    unit_price       Decimal(12, 2),
    discount_amount  Decimal(12, 2) COMMENT 'Сумма скидки по позиции',
    line_amount      Decimal(14, 2) COMMENT 'Сумма позиции = quantity × unit_price − discount_amount',
    order_status     LowCardinality(String),
    inserted_at      DateTime DEFAULT now() COMMENT 'Когда строка попала в ClickHouse'
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(order_datetime)
ORDER BY (toDate(order_datetime), product_id, order_id, order_item_id)
SETTINGS non_replicated_deduplication_window = 1000
COMMENT 'Факт: позиции заказов';
