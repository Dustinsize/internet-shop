-- =====================================================================================
-- Представления для BI и аналитики.
-- =====================================================================================

-- -------------------------------------------------------------------------------------
-- v_order_items — «звезда» в развёрнутом виде: факт + все три измерения.
-- Справочники читаются через FINAL, чтобы брать последнюю версию строки. Из них берём только
-- нужные столбцы, а не SELECT *: ClickHouse — колоночная база и читает с диска лишь перечисленные
-- столбцы, а новое поле в справочнике не изменит молча состав представления.
-- Фильтр по order_datetime в запросе к представлению опускается в fact_order_items
-- (левая сторона LEFT JOIN) и использует первичный ключ факта.
-- -------------------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS shop.v_order_items
AS
SELECT
    f.order_item_id                  AS order_item_id,
    f.order_id                       AS order_id,
    f.order_datetime                 AS order_datetime,
    f.date_id                        AS date_id,
    f.product_id                     AS product_id,
    p.name                           AS product_name,
    p.category                       AS category,
    p.brand                          AS brand,
    p.color                          AS color,
    p.size                           AS size,
    p.base_price                     AS base_price,
    f.client_id                      AS client_id,
    c.gender                         AS gender,
    c.age_group                      AS age_group,
    c.reg_city                       AS city,
    d.day_of_week                    AS day_of_week,
    d.day_name                       AS day_name,
    d.is_weekend                     AS is_weekend,
    d.month_name                     AS month_name,
    f.payment_method                 AS payment_method,
    f.order_status                   AS order_status,
    f.quantity                       AS quantity,
    f.unit_price                     AS unit_price,
    f.discount_amount                AS discount_amount,
    f.quantity * f.unit_price        AS gross_amount,
    f.line_amount                    AS line_amount
FROM shop.fact_order_items AS f
LEFT JOIN
(
    SELECT product_id, name, category, brand, color, size, base_price
    FROM shop.dim_products FINAL
) AS p ON p.product_id = f.product_id
LEFT JOIN
(
    SELECT client_id, gender, age_group, reg_city
    FROM shop.dim_clients FINAL
) AS c ON c.client_id = f.client_id
LEFT JOIN shop.dim_date                           AS d ON d.date_id = f.date_id;

-- -------------------------------------------------------------------------------------
-- v_orders — одна строка на заказ. Сумма заказа считается как SUM(line_amount)
-- по его позициям (в факте хранится только аддитивная сумма позиции).
-- -------------------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS shop.v_orders
AS
SELECT
    f.order_id               AS order_id,
    min(f.order_datetime)    AS order_datetime,
    any(f.client_id)         AS client_id,
    any(f.payment_method)    AS payment_method,
    any(f.order_status)      AS order_status,
    count()                  AS items,
    sum(f.quantity)          AS quantity,
    sum(f.discount_amount)   AS discount_amount,
    sum(f.line_amount)       AS order_amount
FROM shop.fact_order_items AS f
GROUP BY f.order_id;

-- -------------------------------------------------------------------------------------
-- v_anomalies — правила обнаружения аномалий из описания предметной области.
--   1. Количество ≤ 0 или аномально большое (> 50).
--   2. Цена за единицу отличается от базовой цены товара больше чем в 2 раза.
--   3. Сумма позиции ≠ количество × цена − скидка.
--   4. Всплеск: 5 и более разных заказов одного клиента за одну минуту.
-- -------------------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS shop.v_anomalies
AS
SELECT
    order_datetime                                   AS event_time,
    'Количество вне нормы'                           AS anomaly_type,
    order_id,
    client_id,
    product_id,
    concat('количество = ', toString(quantity))      AS details
FROM shop.fact_order_items
WHERE quantity <= 0 OR quantity > 50

UNION ALL

SELECT
    f.order_datetime,
    'Цена далека от базовой',
    f.order_id,
    f.client_id,
    f.product_id,
    concat('цена ', toString(f.unit_price), ' при базовой ', toString(p.base_price))
FROM shop.fact_order_items AS f
INNER JOIN (SELECT product_id, base_price FROM shop.dim_products FINAL) AS p ON p.product_id = f.product_id
WHERE p.base_price > 0
  AND (f.unit_price / p.base_price < 0.5 OR f.unit_price / p.base_price > 2)

UNION ALL

SELECT
    order_datetime,
    'Сумма позиции не сходится',
    order_id,
    client_id,
    product_id,
    concat('в строке ', toString(line_amount), ', должно быть ',
           toString(quantity * unit_price - discount_amount))
FROM shop.fact_order_items
WHERE abs(line_amount - (quantity * unit_price - discount_amount)) > 0.01

UNION ALL

SELECT
    toStartOfMinute(order_datetime)                  AS minute,
    'Всплеск заказов клиента',
    min(order_id),
    client_id,
    toUInt32(0),
    concat(toString(uniqExact(order_id)), ' заказов за минуту')
FROM shop.fact_order_items
GROUP BY client_id, minute
HAVING uniqExact(order_id) >= 5;
