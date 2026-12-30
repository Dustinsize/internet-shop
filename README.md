# Интернет-магазин: сбор и анализ потока заказов на ClickHouse

End-to-end система потоковой аналитики. Генератор непрерывно создаёт заказы интернет-магазина и пачками пишет их
в ClickHouse. Материализованные представления считают агрегаты в реальном времени, а Apache Superset и
Jupyter Notebook их анализируют. Вся система поднимается одной командой `docker compose up`.

**Предметная область:** вариант 2 «Интернет-магазин», поток заказов. Магазин работает на Дальнем Востоке,
поэтому время на дашборде и суточная сезонность считаются по Владивостоку (`TZ` в `.env`).

| Что | Где |
|---|---|
| Генератор (Python) | [`generator/`](generator) |
| Схема ClickHouse, MV, представления | [`clickhouse/initdb/`](clickhouse/initdb) |
| Автонастройка Superset (подключение, датасеты, графики, дашборд) | [`superset/`](superset) |
| Ноутбук с анализом | [`notebooks/analysis.ipynb`](notebooks/analysis.ipynb) |
| Все сервисы | [`docker-compose.yml`](docker-compose.yml), настройки — [`.env.example`](.env.example) |
| Подробный разбор решений, вопросы к защите, проверки | [`docs/guide.md`](docs/guide.md) |

## Архитектура

```mermaid
flowchart LR
    G["Генератор<br/>Python"] -- "INSERT пачками<br/>раз в 2 с" --> CH
    subgraph CH["ClickHouse"]
        direction TB
        F[("fact_order_items<br/>+ dim_products, dim_clients, dim_date")]
        MV{{"Materialized Views"}}
        A[("agg_sales_by_category<br/>agg_sales_by_payment")]
        V["v_order_items, v_orders,<br/>v_anomalies"]
        F -- "каждая вставка" --> MV --> A
        F --> V
    end
    CH -- "clickhouse-connect" --> S["Apache Superset<br/>дашборд"]
    CH -- "clickhouse-connect" --> J["Jupyter<br/>analysis.ipynb"]
    S --- P[("Postgres<br/>метаданные Superset")]
    S --- R[("Redis<br/>кэш")]
```

Если диаграмма не отрисовалась:

```
генератор ──INSERT пачками──▶ ClickHouse: fact_order_items ──MV──▶ agg_sales_by_* ──┬──▶ Superset ── Postgres, Redis
                                         dim_products / dim_clients / dim_date      └──▶ Jupyter
```

| Сервис | Образ | Назначение | Healthcheck |
|---|---|---|---|
| `clickhouse` | `clickhouse/clickhouse-server:26.8` | хранилище, init-скрипты схемы | схема создана до конца (`EXISTS shop.v_anomalies`) |
| `generator` | свой (`python:3.13-slim`) | поток заказов и регистраций клиентов | свежий heartbeat-файл |
| `superset-db` | `postgres:17-alpine` | метаданные Superset | `pg_isready` |
| `superset-redis` | `redis:7-alpine` | кэш Superset | `redis-cli ping` |
| `superset-init` | свой (`apache/superset:6.1.0`) | разово: миграции, админ, роли | — |
| `superset` | свой (`apache/superset:6.1.0`) | веб-интерфейс BI | `/health` |
| `superset-bootstrap` | свой (`apache/superset:6.1.0`) | разово: подключение, датасеты, графики, дашборд | — |
| `jupyter` | свой (`quay.io/jupyter/base-notebook`) | ноутбук с анализом | встроенный |

Порядок старта задан через `depends_on` с условиями. Генератор ждёт `service_healthy` у ClickHouse, то есть
пока init-скрипты не создадут всю схему. Superset стартует после успешного `superset-init`, а
`superset-bootstrap` — после того, как здоровы Superset и ClickHouse. Сам генератор тоже ждёт базу и
повторяет попытки, поэтому не падает, даже если ClickHouse перезапустится позже.

## Запуск

Нужен Docker с Compose v2, около 4 ГБ свободной памяти и 4 ГБ на диске под образы.

```bash
cp .env.example .env          # PowerShell: Copy-Item .env.example .env
docker compose up -d          # или docker compose up — с логами в консоли
docker compose ps             # все сервисы healthy, superset-init и superset-bootstrap — Exited (0)
```

Первый запуск: 5–10 минут уходит на скачивание и сборку образов (около 3 ГБ). Когда образы уже есть, система
поднимается с нуля примерно за минуту. Затем генератор за 1–2 минуты записывает историю за 30 дней
(около 3 млн заказов), переходит в реальное время и пишет пачку раз в 2 секунды. Ход работы видно по логам:
`docker compose logs -f generator`.

**Часовой пояс фиксируется при первом старте.** `TZ` из `.env` становится часовым поясом сервера ClickHouse, и в
нём считаются `toDate(...)`, `date_id`, `ts_minute` и месячные партиции. Если сменить `TZ` на уже работающем стенде,
старые строки останутся разложенными по дням и партициям в старом поясе, а новые лягут в новом: суточные графики и
сверки разойдутся. Чтобы сменить пояс, пересоздайте данные: `docker compose down -v && docker compose up -d`.

### Адреса, логины и пароли (значения по умолчанию из `.env.example`)

| Сервис | Адрес | Логин / пароль |
|---|---|---|
| Superset | http://localhost:8088 → дашборд http://localhost:8088/superset/dashboard/shop-realtime/ | `admin` / `admin` |
| Jupyter | http://localhost:8888 → `analysis.ipynb` | токен `shop-analytics` |
| ClickHouse HTTP (DBeaver, curl, `/play`) | http://localhost:8123, база `shop` | запись: `shop_writer` / `writer_pass`; чтение: `analyst` / `analyst_pass` |
| Postgres (метаданные Superset) | только внутри сети compose | `superset` / `superset_pass` |

Все креды и настройки берутся из `.env`, в коде их нет. Порты на хосте тоже задаются в `.env`
(`SUPERSET_PORT`, `JUPYTER_PORT`, `CLICKHOUSE_HTTP_PORT`, адрес публикации — `BIND_ADDR`).
Superset и Jupyter подключаются к ClickHouse пользователем `analyst`, у которого есть только право на чтение.

## Модель данных

Схема «звезда». **Зерно факта: одна строка = одна позиция заказа (товар × заказ).**

```mermaid
erDiagram
    FACT_ORDER_ITEMS }o--|| DIM_PRODUCTS : product_id
    FACT_ORDER_ITEMS }o--|| DIM_CLIENTS : client_id
    FACT_ORDER_ITEMS }o--|| DIM_DATE : date_id
    FACT_ORDER_ITEMS {
        UInt64 order_item_id
        UInt64 order_id
        DateTime order_datetime
        UInt32 date_id
        UInt32 product_id
        UInt32 client_id
        String payment_method
        Int32 quantity
        Decimal unit_price
        Decimal discount_amount
        Decimal line_amount "сумма позиции"
        String order_status
    }
    DIM_PRODUCTS {
        UInt32 product_id
        String name
        String category
        String brand
        Decimal base_price
        String color
        String size
        UInt8 discount_pct
        DateTime discount_start
        DateTime discount_end
    }
    DIM_CLIENTS {
        UInt32 client_id
        String gender
        String age_group
        String reg_city
        Date reg_date
    }
    DIM_DATE {
        UInt32 date_id
        Date date
        UInt8 day_of_week
        UInt8 month
        UInt8 quarter
        UInt16 year
    }
```

| Объект | Движок | Партиции | ORDER BY | Зачем |
|---|---|---|---|---|
| `fact_order_items` | MergeTree | месяц `order_datetime` | `(toDate(order_datetime), product_id, order_id, order_item_id)` | факт; фильтр по `order_datetime` есть почти в каждом запросе и попадает в первичный индекс, затем разрезы по товарам |
| `dim_products` | ReplacingMergeTree(`updated_at`) | — | `product_id` | скидки меняются → новые версии строк, читаем `FINAL` или через словарь |
| `dim_clients` | ReplacingMergeTree | — | `client_id` | пополняется потоком регистраций |
| `dim_date` | MergeTree | — | `date_id` | календарь 2024–2030 |
| `agg_sales_by_category` ← `mv_sales_by_category` | AggregatingMergeTree | месяц | `(ts_minute, category, order_status)` | продажи по категориям за минуту; ключ = `GROUP BY` в MV, время первым |
| `agg_sales_by_payment` ← `mv_sales_by_payment` | AggregatingMergeTree | месяц | `(ts_minute, payment_method, order_status)` | продажи по способам оплаты за минуту |
| `dict_products` | словарь (HASHED) | — | — | категория товара для MV |
| `v_order_items`, `v_orders`, `v_anomalies` | VIEW | — | — | «звезда» в развёрнутом виде, заказ целиком, правила аномалий |

Справочники маленькие (сотни и тысячи строк), поэтому их не партиционируем. Партиции по месяцу нужны
только фактам и агрегатам. Схема создаётся init-скриптами при первом старте контейнера, данные лежат в
именованном volume `clickhouse_data`.

**Почему ключи сортировки такие.** Superset и ноутбук фильтруют по времени (`order_datetime`, `ts_minute`),
поэтому время стоит первым в ключе, и условие попадает в первичный индекс. У факта это `toDate(order_datetime)`:
ClickHouse переводит условие `order_datetime >= …` в условие на день. У агрегатов первым идёт сам `ts_minute`.
Вариант `(toDate(ts_minute), category, order_status, ts_minute)` проверяли: ClickHouse сопоставляет условие с
`ts_minute` в конце ключа и почти ничего не отсекает. Разбор с цифрами есть в
[`docs/guide.md`](docs/guide.md#orderby).

### Как увидеть работу индекса

```bash
docker compose exec clickhouse clickhouse-client --user shop_writer --password writer_pass -q "EXPLAIN indexes = 1 SELECT count() FROM shop.fact_order_items WHERE order_datetime >= now() - INTERVAL 3 HOUR"
```

В выводе ищите секцию `PrimaryKey`. В ней `Condition` должно содержать время, а в строке `Granules: N/M` число
N должно быть заметно меньше M:

```
PrimaryKey
  Keys:
    toDate(order_datetime)
  Condition: (toDate(order_datetime) in [20792, +Inf))
  Parts: 3/3
  Granules: 21/110
  Search Algorithm: binary search
```

Для агрегатов то же самое: `... FROM shop.agg_sales_by_category WHERE ts_minute >= now() - INTERVAL 24 HOUR`.
В `Keys` будет `ts_minute`.

### Что исправлено относительно исходного описания предметной области

1. **Сумма заказа на зерне «позиция».** В исходном описании у каждой строки было поле «сумма заказа». Оно
   повторялось бы во всех позициях заказа, и `SUM` давал бы двойной счёт: факт полуаддитивный. Теперь в факте
   хранится **сумма позиции** `line_amount = quantity × unit_price − discount_amount`, и она полностью
   аддитивна. Сумма заказа — это `SUM(line_amount)` по `order_id` (представление `v_orders`).
2. **Аномалия «сумма ≠ количество × цена − скидка»** проверяется на уровне позиции. Это и есть формула суммы
   позиции, а не заказа.
3. **В MV не хранятся средние.** Средний чек и средняя скидка неаддитивны: при слиянии частей среднее от
   средних неверно. В агрегатах лежат суммы (`revenue`, `discount_amount`, `gross_amount`), а средние
   считаются при чтении: `sum(revenue) / uniqExactMerge(orders_state)`.
4. **Количество заказов в MV.** MV в ClickHouse агрегирует каждую вставку отдельно, а таблица-приёмник
   потом сливает куски. Заказ из нескольких позиций попадает в несколько категорий, а иногда и в разные
   вставки. Если хранить «число уникальных заказов» обычным числом в SummingMergeTree, такой заказ
   посчитается несколько раз. `count(*)` тоже не подходит: он считает позиции. Поэтому число заказов
   хранится как состояние `AggregateFunction(uniqExact, UInt64)`, и `uniqExactMerge` объединяет множества
   `order_id`. На реальных данных ноутбук показывает: сложение по категориям даёт +64 % к настоящему числу
   заказов, `count(*)` даёт +81 %, а MV совпадает с сырыми данными точно.
5. **Особенности движка ClickHouse:**
   - Автоинкремента нет. Id выдаёт генератор, единственный писатель, и при старте он продолжает с `max(id) + 1`.
   - `UPDATE` нет, а MV видит строку один раз, в момент вставки. Поэтому статус заказа фиксируется при
     оформлении, а изменения скидок пишутся новыми версиями строк в `ReplacingMergeTree`.
   - Категории нет в факте, а MV видит только вставляемый блок. Категорию MV получает через словарь
     `dictGet('shop.dict_products', 'category', product_id)`.
   - Внешних ключей нет. Целостность обеспечивает порядок записи: сначала справочники, потом факты, и заказ
     никогда не ссылается на клиента, зарегистрированного позже самого заказа. После перезапуска генератор
     не создаёт клиентов заново: клиенты, уже записанные «впереди» последнего заказа, ждут в очереди до
     момента своей регистрации.
   - Повтор неудачной вставки не должен дублировать данные. Каждая пачка идёт с `insert_deduplication_token`,
     а у всех таблиц, куда пишет генератор, включено `non_replicated_deduplication_window`. Без этой настройки
     нереплицируемая таблица токен игнорирует. Проверено: повторная вставка той же пачки не меняет ни факт,
     ни MV.

## Генератор

[`generator/app`](generator/app): `main.py` — главный цикл, `world.py` — состояние и генерация заказов,
`demand.py` — модель спроса во времени, `catalog.py` — каталог и профили клиентов, `sink.py` — запись в
ClickHouse.

- **Два связанных потока**: регистрации клиентов (`dim_clients`) и заказы (`fact_order_items`), связанные по
  `client_id`. Часть новых клиентов делает первый заказ вскоре после регистрации. Каталог — около 400 SKU
  в 9 категориях из реальных типов товаров, брендов и моделей.
- **Генерация привязана ко времени.** Курсор хранит момент, до которого данные уже записаны. При первом
  старте генератор пишет историю за `GEN_BACKFILL_DAYS` пачками по 6 часов. Дальше раз в
  `GEN_BATCH_INTERVAL_SEC` (2 с, как требует задание) он генерирует всё, что «произошло» с курсора до текущего момента. После простоя или
  недоступности базы следующая пачка покрывает весь пропущенный интервал: поток идёт без дыр и без дублей.
- **Размер пачки.** Задание требует писать батчами раз в 1–2 секунды. При ~65 заказах в минуту × 1,8 позиции это
  в среднем около 4 позиций на вставку: вечером 7–8, ночью часть пачек пустая (пустую генератор не отправляет).
  Правило ClickHouse `insert-batch-size` советует 10–100 тыс. строк на вставку и около одной вставки в секунду.
  Частоту мы соблюдаем (0,5 вставки в секунду на таблицу), а размер для учебного потока заведомо мал, и это
  осознанный компромисс: слияния справляются, кусков на стенде десятки. Догонка истории идёт пачками по 6 часов,
  от ~13 тыс. (ночь) до ~90 тыс. строк. Подробнее — в [`docs/guide.md`](docs/guide.md#batch).
- **SQL без склейки строк.** Запросы генератора передают значения параметрами ClickHouse
  (`{db:Identifier}`, `{names:Array(String)}`), а не через f-строки.
- **Реалистичная динамика:**
  - суточный профиль: ночью в 15–20 раз меньше заказов, пики в обед и вечером;
  - в выходные заказов примерно на 15 % больше;
  - тренд +3 % в неделю;
  - еженедельные скидочные акции на товары, которые поднимают их продажи;
  - предпочтения категорий зависят от пола и возраста;
  - способ оплаты зависит от суммы: дорогие покупки чаще берут в рассрочку.
- **Аномалии** (частоту задаёт `GEN_ANOMALY_RATE`):
  - количество ≤ 0 или сотни штук;
  - цена в 10–25 раз выше или в 10–100 раз ниже базовой;
  - сумма позиции не сходится с ценой и скидкой;
  - «боты»: десятки заказов одного клиента за минуту;
  - распродажи: поток ×2,5–3,5 на 20–45 минут;
  - сбои: поток почти до нуля на 10–25 минут.
- **Надёжность:**
  - любая ошибка базы повторяется с экспоненциальной паузой 1, 2, 4, 8, 10 с и случайным разбросом
    (потолок задаёт `GEN_MAX_BACKOFF_SEC`), поэтому вернувшуюся базу генератор замечает не позже чем через 10 с;
  - пачки дедуплицируются токеном;
  - по `SIGTERM` (`docker compose stop`) генератор сразу дописывает текущую пачку и выходит, не дожидаясь конца паузы;
  - healthcheck проверяет heartbeat-файл: он обновляется после каждой пачки (раз в 2 с), а порог — 120 с;
  - логи в stdout.
- **Аномалия вручную**, для демонстрации: `docker compose kill -s SIGUSR1 generator`. Сигнал прерывает паузу между
  пачками, и генератор вбрасывает «бота» с 20–35 заказами за минуту. Первые его заказы попадают в ClickHouse
  следующей пачкой, то есть через 2 секунды. После обновления дашборда «бот» появится в таблице
  «Последние аномалии».

| Переменная | По умолчанию | Смысл |
|---|---|---|
| `GEN_SEED` | 42 | сид: каталог, клиентская база, расписание акций и событий |
| `GEN_BATCH_INTERVAL_SEC` | 2 | пауза между пачками в реальном времени |
| `GEN_ORDERS_PER_MINUTE` | 60 | средняя интенсивность (до сезонности и тренда) |
| `GEN_NEW_CLIENTS_PER_MINUTE` | 0.6 | регистрации новых клиентов |
| `GEN_TREND_PCT_PER_WEEK`, `GEN_TREND_EPOCH` | 3, 2026-11-01 | тренд и дата его отсчёта |
| `GEN_BACKFILL_DAYS` | 30 | сколько дней истории сгенерировать при первом старте |
| `GEN_PRODUCTS`, `GEN_INITIAL_CLIENTS` | 500, 20000 | размер каталога и стартовой клиентской базы |
| `GEN_ANOMALY_RATE` | 1 | множитель частоты аномалий (0 — без аномалий) |
| `GEN_LOG_LEVEL` | INFO | уровень логов |
| `GEN_MAX_BACKOFF_SEC` | 10 | потолок паузы между повторами при ошибке базы |

## Superset

Superset настраивается сам. `superset-init` выполняет миграции метабазы в Postgres, создаёт администратора и
роли. `superset-bootstrap` через REST API создаёт подключение к ClickHouse (драйвер `clickhouse-connect`),
датасеты с метриками, графики и дашборд. Повторный запуск обновляет объекты, а не дублирует их.
Код: [`superset/bootstrap/bootstrap_dashboard.py`](superset/bootstrap/bootstrap_dashboard.py).

Дашборд **«Интернет-магазин: продажи в реальном времени»** обновляется каждые 30 секунд, кэш данных живёт
10 секунд. На нём 12 графиков, с пометкой **(MV)** — построенные на агрегатах материализованных представлений:

- **KPI с трендом (MV):** выручка за 24 часа, заказов сегодня, средний чек сегодня. Плюс KPI «аномалий сегодня».
- **Временные ряды:**
  - заказов в минуту за последние 3 часа (MV);
  - выручка по категориям за сутки (MV);
  - заказы по часам за 30 дней: видны суточная и недельная сезонность и тренд (MV).
- **Разбивка по категориям:** столбцы с выручкой по категориям (MV), круговая диаграмма способов оплаты (MV),
  таблица среднего чека по способам оплаты (MV).
- **Таблицы:** топ-10 товаров по выручке, последние аномалии.
- **Фильтры:** «Период», «Категория», «Способ оплаты», «Статус заказа». По умолчанию в статусе выбраны
  «Оплачен» и «Ожидает оплаты». Графики реального времени имеют свой период и фильтр «Период» не
  применяют. Включена кросс-фильтрация по клику на график.

Метрики заданы так, чтобы не сломать неаддитивные величины: «Заказы» = `uniqExactMerge(orders_state)`,
«Средний чек» = `sum(revenue) / uniqExactMerge(orders_state)`.

Superset показывает время в UTC: драйвер возвращает `datetime` с часовым поясом сервера, а Superset приводит его
к UTC. Поэтому в датасетах есть вычисляемые столбцы «Время (местное)», которые используются на осях и в таблицах.
Фильтр по периоду идёт по исходным столбцам `ts_minute` и `order_datetime`, а не по вычисляемым: с них начинается
ключ сортировки, и условие попадает в первичный индекс (см. [«Как увидеть работу индекса»](#как-увидеть-работу-индекса)).

![Дашборд Superset](docs/img/superset_dashboard.png)

Тот же дашборд с фильтром «Категория = Электроника»: все графики пересчитались только по электронике.

![Дашборд с фильтром по категории](docs/img/superset_dashboard_filtered.png)

## Jupyter Notebook

[`notebooks/analysis.ipynb`](notebooks/analysis.ipynb) открывается из контейнера по адресу http://localhost:8888
(токен из `.env`). Ноутбук подключается к ClickHouse пользователем только для чтения и выполняет 10
аналитических запросов:

1. обзор данных и свежесть потока;
2. проверка, что MV совпадают с сырыми данными, и наглядный двойной счёт при неправильном подсчёте заказов;
3. суточная сезонность для будней и выходных;
4. динамика по дням и оценка тренда регрессией;
5. категории: выручка, доля, средняя скидка;
6. способы оплаты: средний чек и доля сорвавшихся заказов;
7. аномалии по правилам (`v_anomalies`);
8. распределение числа заказов клиента в минуту: почему порог «5 за минуту» отделяет ботов;
9. отношение цены в заказе к базовой цене;
10. статистический поиск всплесков и провалов потока: факт против ожидаемого суточного профиля.

В конце ноутбука — итоговые цифры и выводы. Перезапустить ноутбук целиком без браузера:
`docker compose exec jupyter jupyter nbconvert --to notebook --execute --inplace work/analysis.ipynb`.

| | |
|---|---|
| ![Суточная сезонность](notebooks/img/daily_seasonality.png) | ![Динамика по дням и тренд](notebooks/img/daily_trend.png) |
| ![Выручка по категориям](notebooks/img/revenue_by_category.png) | ![Всплески и провалы потока](notebooks/img/flow_anomalies.png) |

## Сценарий демонстрации

1. **Запуск одной командой:** `docker compose up -d`, затем `docker compose ps` — все сервисы healthy.
2. **Живая генерация и хранение.** Пачка уходит раз в 2 секунды, сводка в логе генератора выводится раз в минуту:
   `docker compose logs -f generator`. Число строк растёт с каждой пачкой:

   ```bash
   docker compose exec clickhouse clickhouse-client --user shop_writer --password writer_pass -q "SELECT count(), max(order_datetime), now() FROM shop.fact_order_items"
   ```

3. **Materialized View наполняется вместе с фактом** и совпадает с сырыми данными (все проверки — в разделе
   [«Проверки»](#проверки)):

   ```bash
   docker compose exec clickhouse clickhouse-client --user shop_writer --password writer_pass -q "SELECT ts_minute, uniqExactMerge(orders_state) AS orders, sum(revenue) AS revenue FROM shop.agg_sales_by_category GROUP BY ts_minute ORDER BY ts_minute DESC LIMIT 5"
   docker compose exec clickhouse clickhouse-client --user shop_writer --password writer_pass -q "SELECT (SELECT uniqExact(order_id) FROM shop.fact_order_items) AS raw, (SELECT uniqExactMerge(orders_state) FROM shop.agg_sales_by_category) AS mv"
   ```

4. **Дашборд и фильтр:** http://localhost:8088/superset/dashboard/shop-realtime/. Выберите категорию в фильтре
   слева: графики пересчитаются. Каждые 30 секунд дашборд сам подтягивает новые заказы, а генератор за это
   время успевает записать 15 пачек.
5. **Ноутбук:** http://localhost:8888, `analysis.ipynb` → Run All.
6. **Сохранность после перезапуска:** запомните `count()` из шага 2, затем выполните `docker compose down` и
   `docker compose up -d`. Данные на месте, генератор пишет в лог «продолжаем с этого момента» и догоняет
   пропущенные минуты. `docker compose down -v` удалит volumes, и всё начнётся с нуля.
7. **Отказ базы:** `docker compose stop clickhouse`. Генератор пишет в лог повторы с паузами 1, 2, 4, 8, 10 с.
   После `docker compose start clickhouse` он в течение 10 секунд записывает всё, что накопилось за время
   простоя (в логе: «получилось с попытки N»).
8. **Аномалия вживую:** `docker compose kill -s SIGUSR1 generator`. Заказы «бота» попадут в ClickHouse через
   пару секунд. До 30 секунд уйдёт на автообновление дашборда, после чего «бот» появится в «Последних аномалиях»
   и в KPI «Аномалий сегодня». Нажмите «Обновить дашборд», чтобы не ждать.

## Проверки

Команды для `clickhouse-client` (как в сценарии выше: `docker compose exec clickhouse clickhouse-client --user
shop_writer --password writer_pass -q "…"`). Ожидаемый результат указан в комментарии.

```sql
-- 1. MV совпадают с сырыми данными: три одинаковые строки
SELECT 'raw', uniqExact(order_id), sum(line_amount), count() FROM shop.fact_order_items
UNION ALL SELECT 'mv_category', uniqExactMerge(orders_state), sum(revenue), sum(items) FROM shop.agg_sales_by_category
UNION ALL SELECT 'mv_payment', uniqExactMerge(orders_state), sum(revenue), sum(items) FROM shop.agg_sales_by_payment;

-- 2. MV не потеряла категорию: 0. MV берёт категорию из словаря через dictGet; если товара не было в словаре
--    в момент вставки, в агрегат навсегда записалась бы пустая категория
SELECT count() FROM shop.agg_sales_by_category WHERE category = '';

-- 3. Нет заказов раньше регистрации их клиента: 0 (и после перезапусков генератора)
SELECT count() FROM shop.fact_order_items AS f
INNER JOIN (SELECT client_id, registered_at FROM shop.dim_clients FINAL) AS c ON c.client_id = f.client_id
WHERE f.order_datetime < c.registered_at;

-- 4. Условие по времени попадает в первичный индекс: в секции PrimaryKey есть Condition по времени
EXPLAIN indexes = 1 SELECT sum(revenue) FROM shop.agg_sales_by_payment WHERE ts_minute >= now() - INTERVAL 24 HOUR;

-- 5. Число кусков под контролем: десятки, а не тысячи
SELECT table, count() AS parts, sum(rows) FROM system.parts WHERE active AND database = 'shop' GROUP BY table;
```

Ноутбук выполняет проверки 1 и 2 в разделе «Обзор данных».

## Структура репозитория

```
.
├── docker-compose.yml          # все сервисы, volumes, healthcheck, порядок старта
├── .env.example                # все настройки и креды (скопировать в .env)
├── clickhouse/
│   ├── config.d/custom.xml     # часовой пояс, логи в stdout, без лишних системных журналов
│   └── initdb/                 # 01 схема · 02 словарь и пользователь · 03 агрегаты и MV · 04 представления
├── generator/                  # Python-сервис генерации (Dockerfile, app/)
├── superset/                   # образ Superset + драйверы, superset_config.py, bootstrap/
├── jupyter/                    # образ Jupyter + clickhouse-connect, pandas, matplotlib
├── notebooks/                  # analysis.ipynb и картинки графиков
├── scripts/screenshots.py      # скриншот дашборда для README (Playwright)
├── docs/guide.md               # разбор решений, путь заказа, вопросы к защите, проверки
├── docs/img/                   # скриншоты
└── pyproject.toml              # настройки линтера ruff
```

## Разработка

- Линт и форматирование: `pip install ruff && ruff check . && ruff format --check .`
- Скриншот дашборда (Playwright в сетевом пространстве контейнера Superset, логин из `.env`):

  ```bash
  docker run --rm --network container:$(docker compose ps -q superset) --env-file .env -v "$PWD:/work" -w /work \
    mcr.microsoft.com/playwright/python:v1.65.3-noble \
    sh -c "pip install -q --break-system-packages playwright==1.65.3 && python scripts/screenshots.py docs/img"
  ```

- Пересоздать всё с нуля: `docker compose down -v && docker compose up -d --build`.
