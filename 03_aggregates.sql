-- =====================================================================================
-- Агрегаты в реальном времени: Materialized View → AggregatingMergeTree.
--
-- MV срабатывает на КАЖДУЮ вставку в fact_order_items и агрегирует только вставленный блок.
-- Поэтому в целевых таблицах хранятся только величины, которые корректно сливаются между
-- блоками и частями таблицы:
--   * суммы и счётчики позиций  → SimpleAggregateFunction(sum, …)
--   * число заказов             → AggregateFunction(uniqExact, UInt64) — МНОЖЕСТВО order_id.
--     Обычное число здесь хранить нельзя: заказ, чьи позиции попали в разные вставки или
--     в разные категории, посчитался бы несколько раз (а count() считает позиции, не заказы).
--     uniqExactMerge() объединяет множества, и каждый заказ учитывается ровно один раз
--     при любой группировке (по дню, часу, категории или вообще без неё).
--   * средние (средний чек, средняя скидка) НЕ храним — это неаддитивные производные.
--     Их считаем при чтении: sum(revenue) / uniqExactMerge(orders_state) и т. п.
-- Гранулярность — минута: хватает и для «живого» графика, и для суточных/недельных отчётов.
--
-- Ключ сортировки: (ts_minute, <разрез>, order_status) — ровно столбцы GROUP BY в MV (query-mv-incremental).
--   * Дашборд и ноутбук фильтруют по ts_minute, поэтому время стоит первым: условие по нему попадает
--     в первичный индекс, и ClickHouse находит нужный интервал бинарным поиском
--     (schema-pk-prioritize-filters, schema-pk-filter-on-orderby).
--   * Почему не (toDate(ts_minute), <разрез>, order_status, ts_minute), как у факта: проверено через
--     EXPLAIN indexes = 1 на копиях таблицы. Если ts_minute сам входит в ключ, ClickHouse сопоставляет
--     условие с ним (4-я колонка), а не с toDate(ts_minute), и «generic exclusion search» почти ничего
--     не отсекает: за 24 часа читались 16 гранул из 16, за день в середине месяца — 87 из 87.
--     С ts_minute первым — 4 из 16 и 4 из 87, за последние 3 часа — 1 из 16.
--     Правило schema-pk-cardinality-order (малая кардинальность впереди) здесь уступает
--     schema-pk-filter-on-orderby: фильтр по времени есть в каждом запросе, а по категории — не всегда.
--   * date_id остаётся столбцом (подпись «Дата (ключ)» в Superset), но в ключ не входит: его значение
--     однозначно задаётся ts_minute, поэтому строки с одинаковым ключом всегда имеют одинаковый date_id.
--     ClickHouse 26.x по умолчанию запрещает обычные столбцы вне ключа в AggregatingMergeTree: при слиянии
--     такой столбец сохраняет произвольное значение из сливаемых строк. Здесь все эти значения равны,
--     поэтому запрет снят явно настройкой allow_dimensions_outside_sorting_key = 1 — ровно для этого
--     случая («столбец функционально зависит от ключа») она и предназначена.
-- =====================================================================================

-- -------------------------------------------------------------------------------------
-- Продажи по категориям: (минута, категория, статус)
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shop.agg_sales_by_category
(
    date_id          UInt32,
    ts_minute        DateTime,
    category         LowCardinality(String),
    order_status     LowCardinality(String),
    items            SimpleAggregateFunction(sum, UInt64)         COMMENT 'Число позиций',
    quantity         SimpleAggregateFunction(sum, Int64)          COMMENT 'Число единиц товара',
    gross_amount     SimpleAggregateFunction(sum, Decimal(38, 2)) COMMENT 'Сумма до скидки',
    discount_amount  SimpleAggregateFunction(sum, Decimal(38, 2)) COMMENT 'Сумма скидок',
    revenue          SimpleAggregateFunction(sum, Decimal(38, 2)) COMMENT 'Сумма позиций (после скидки)',
    orders_state     AggregateFunction(uniqExact, UInt64)         COMMENT 'Множество order_id'
)
ENGINE = AggregatingMergeTree
PARTITION BY toYYYYMM(ts_minute)
ORDER BY (ts_minute, category, order_status)
SETTINGS non_replicated_deduplication_window = 1000,
         allow_dimensions_outside_sorting_key = 1  -- date_id = toYYYYMMDD(ts_minute), см. шапку файла
COMMENT 'Агрегат MV: продажи по категориям и минутам';

CREATE MATERIALIZED VIEW IF NOT EXISTS shop.mv_sales_by_category
TO shop.agg_sales_by_category
AS
-- Столбцы источника пишем через алиас f: иначе псевдоним «quantity» (уже агрегат)
-- подменил бы одноимённый столбец внутри соседнего sum().
SELECT
    toStartOfMinute(f.order_datetime)                        AS ts_minute,
    toYYYYMMDD(ts_minute)                                    AS date_id,
    dictGet('shop.dict_products', 'category', f.product_id)  AS category,
    f.order_status                                           AS order_status,
    count()                                                  AS items,
    sum(toInt64(f.quantity))                                 AS quantity,
    sum(f.quantity * f.unit_price)                           AS gross_amount,
    sum(f.discount_amount)                                   AS discount_amount,
    sum(f.line_amount)                                       AS revenue,
    uniqExactState(f.order_id)                               AS orders_state
FROM shop.fact_order_items AS f
GROUP BY ts_minute, category, order_status;

-- -------------------------------------------------------------------------------------
-- Продажи по способам оплаты: (минута, способ оплаты, статус)
-- Способ оплаты — атрибут заказа, поэтому заказ попадает ровно в один способ оплаты,
-- но и здесь его позиции могут прийти разными вставками — снова нужен uniqExactState.
-- -------------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shop.agg_sales_by_payment
(
    date_id          UInt32,
    ts_minute        DateTime,
    payment_method   LowCardinality(String),
    order_status     LowCardinality(String),
    items            SimpleAggregateFunction(sum, UInt64),
    revenue          SimpleAggregateFunction(sum, Decimal(38, 2)),
    orders_state     AggregateFunction(uniqExact, UInt64)
)
ENGINE = AggregatingMergeTree
PARTITION BY toYYYYMM(ts_minute)
ORDER BY (ts_minute, payment_method, order_status)
SETTINGS non_replicated_deduplication_window = 1000,
         allow_dimensions_outside_sorting_key = 1  -- date_id = toYYYYMMDD(ts_minute), см. шапку файла
COMMENT 'Агрегат MV: продажи по способам оплаты и минутам';

CREATE MATERIALIZED VIEW IF NOT EXISTS shop.mv_sales_by_payment
TO shop.agg_sales_by_payment
AS
SELECT
    toStartOfMinute(f.order_datetime)  AS ts_minute,
    toYYYYMMDD(ts_minute)              AS date_id,
    f.payment_method                   AS payment_method,
    f.order_status                     AS order_status,
    count()                            AS items,
    sum(f.line_amount)                 AS revenue,
    uniqExactState(f.order_id)         AS orders_state
FROM shop.fact_order_items AS f
GROUP BY ts_minute, payment_method, order_status;
