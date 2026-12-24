"""Автонастройка Superset через REST API: подключение к ClickHouse, датасеты, графики и дашборд.

Запускается одноразовым контейнером superset-bootstrap после старта Superset.
Идемпотентен: объекты ищутся по имени и обновляются, поэтому повторный запуск ничего не дублирует.

Метрики на агрегатах MV считаются только из аддитивных величин:
  выручка = sum(revenue), заказы = uniqExactMerge(orders_state), средний чек = их отношение.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from urllib.parse import quote

import requests

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s bootstrap | %(message)s", stream=sys.stdout)
log = logging.getLogger("bootstrap")

URL = os.environ.get("SUPERSET_URL", "http://superset:8088").rstrip("/")
SCHEMA = os.environ.get("CLICKHOUSE_DB", "shop")
DB_NAME = "ClickHouse (shop)"
DASHBOARD_SLUG = "shop-realtime"
DASHBOARD_TITLE = "Интернет-магазин: продажи в реальном времени"
REFRESH_SEC = int(os.environ.get("SUPERSET_DASHBOARD_REFRESH_SEC", "30"))

# последние 3 часа только по завершённым минутам, чтобы текущая неполная минута не давала «провал»
LAST_3H = 'DATEADD(DATETRUNC(DATETIME("now"), minute), -3, hour) : DATETRUNC(DATETIME("now"), minute)'
LAST_24H = 'DATEADD(DATETIME("now"), -24, hour) : now'
LAST_30D = 'DATEADD(DATETIME("now"), -30, day) : now'
TODAY = "today : now"
NO_FILTER = "No filter"
DEFAULT_STATUSES = ["Оплачен", "Ожидает оплаты"]


# Superset показывает время в UTC: драйвер отдаёт datetime с часовым поясом сервера, а Superset приводит его
# к UTC. Поэтому для осей и таблиц добавляем вычисляемые столбцы «местное время»: то же показание часов,
# записанное как UTC. Фильтры по периоду по-прежнему идут по исходным столбцам ts_minute / order_datetime:
# ключ сортировки agg-таблиц начинается с ts_minute, факта — с toDate(order_datetime), поэтому условие по времени
# попадает в первичный индекс (проверка — EXPLAIN indexes = 1, см. docs/guide.md). Вычисляемый столбец
# в фильтр ставить нельзя: функция поверх столбца в WHERE не даёт использовать индекс.
def local_time(column: str) -> str:
    return f"addSeconds(toTimeZone({column}, 'UTC'), timeZoneOffset({column}))"


# ----------------------------------------------------------------------------- датасеты
# (имя, подпись, SQL-выражение, d3-формат)
MV_COMMON_METRICS = [
    ("total_revenue", "Выручка, ₽", "sum(revenue)", ",.0f"),
    ("orders_count", "Заказы", "uniqExactMerge(orders_state)", ",d"),
    ("avg_check", "Средний чек, ₽", "sum(revenue) / nullIf(uniqExactMerge(orders_state), 0)", ",.0f"),
    ("items_count", "Позиции", "sum(items)", ",d"),
]
DATASETS = {
    "agg_sales_by_category": {
        "dttm": "ts_minute",
        "local": {"ts_local": ("Время (местное)", local_time("ts_minute"), True, "DATETIME")},
        "description": "Агрегат материализованного представления mv_sales_by_category: минута × категория × статус.",
        "metrics": [
            *MV_COMMON_METRICS,
            ("units_sold", "Штук продано", "sum(quantity)", ",d"),
            (
                "avg_discount_pct",
                "Средняя скидка, %",
                "100 * sum(discount_amount) / nullIf(sum(gross_amount), 0)",
                ",.1f",
            ),
        ],
        "labels": {
            "ts_minute": "Минута",
            "category": "Категория",
            "order_status": "Статус заказа",
            "date_id": "Дата (ключ)",
        },
    },
    "agg_sales_by_payment": {
        "dttm": "ts_minute",
        "local": {"ts_local": ("Время (местное)", local_time("ts_minute"), True, "DATETIME")},
        "description": "Агрегат материализованного представления mv_sales_by_payment: минута × способ оплаты × статус.",
        "metrics": MV_COMMON_METRICS,
        "labels": {
            "ts_minute": "Минута",
            "payment_method": "Способ оплаты",
            "order_status": "Статус заказа",
            "date_id": "Дата (ключ)",
        },
    },
    "v_order_items": {
        "dttm": "order_datetime",
        "local": {"order_datetime_local": ("Время заказа (местное)", local_time("order_datetime"), True, "DATETIME")},
        "description": "Позиции заказов, соединённые со всеми измерениями (схема «звезда»).",
        "metrics": [
            ("total_revenue", "Выручка, ₽", "sum(line_amount)", ",.0f"),
            ("orders_count", "Заказы", "uniqExact(order_id)", ",d"),
            ("units_sold", "Штук продано", "sum(quantity)", ",d"),
            ("avg_check", "Средний чек, ₽", "sum(line_amount) / nullIf(uniqExact(order_id), 0)", ",.0f"),
            ("count", "Позиции", "count()", ",d"),
        ],
        "labels": {
            "order_datetime": "Время заказа",
            "product_name": "Товар",
            "category": "Категория",
            "brand": "Бренд",
            "city": "Город",
            "gender": "Пол",
            "age_group": "Возраст",
            "payment_method": "Способ оплаты",
            "order_status": "Статус заказа",
            "order_id": "Заказ",
            "client_id": "Клиент",
            "quantity": "Количество",
            "line_amount": "Сумма позиции",
        },
    },
    "v_anomalies": {
        "dttm": "event_time",
        # для таблицы — готовая строка с местным временем, сортировка — по метрике max(event_time)
        "local": {"event_time_local": ("Время", "formatDateTime(event_time, '%d.%m.%Y %H:%i:%S')", False, "STRING")},
        "description": "Аномалии, найденные правилами из описания предметной области.",
        "metrics": [
            ("count", "Аномалий", "count()", ",d"),
            ("last_seen", "Последнее появление", "max(event_time)", None),
        ],
        "labels": {
            "event_time": "Время",
            "anomaly_type": "Тип аномалии",
            "order_id": "Заказ",
            "client_id": "Клиент",
            "product_id": "Товар",
            "details": "Подробности",
        },
    },
}


COLUMN_FIELDS = (
    "id",
    "column_name",
    "type",
    "is_dttm",
    "verbose_name",
    "groupby",
    "filterable",
    "expression",
    "description",
    "python_date_format",
    "is_active",
    "advanced_data_type",
    "extra",
    "uuid",
)


# ----------------------------------------------------------------------------- REST-клиент
class Api:
    def __init__(self, url: str):
        self.url = url
        self.s = requests.Session()

    def login(self, username: str, password: str) -> None:
        r = self.s.post(
            f"{self.url}/api/v1/security/login",
            json={"username": username, "password": password, "provider": "db", "refresh": True},
            timeout=30,
        )
        r.raise_for_status()
        self.s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        r = self.s.get(f"{self.url}/api/v1/security/csrf_token/", timeout=30)
        r.raise_for_status()
        self.s.headers.update({"X-CSRFToken": r.json()["result"], "Referer": self.url})

    def call(self, method: str, path: str, **kwargs) -> dict:
        r = self.s.request(method, f"{self.url}{path}", timeout=120, **kwargs)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} → {r.status_code}: {r.text[:1500]}")
        return r.json() if r.content else {}

    def list_all(self, resource: str) -> list[dict]:
        items, page = [], 0
        while True:
            data = self.call("GET", f"/api/v1/{resource}/", params={"q": f"(page:{page},page_size:100)"})
            items.extend(data["result"])
            if not data["result"] or len(items) >= data["count"]:
                return items
            page += 1


def wait_and_login(api: Api) -> None:
    user, password = os.environ["SUPERSET_ADMIN_USER"], os.environ["SUPERSET_ADMIN_PASSWORD"]
    for attempt in range(1, 61):
        try:
            api.login(user, password)
            log.info("Вошли в Superset как %s", user)
            return
        except Exception as exc:  # noqa: BLE001
            log.info("Superset ещё не готов (%s), попытка %d", exc, attempt)
            time.sleep(5)
    raise SystemExit("Не удалось войти в Superset")


# ----------------------------------------------------------------------------- подключение
def clickhouse_uri() -> str:
    user = quote(os.environ["CLICKHOUSE_RO_USER"], safe="")
    password = quote(os.environ["CLICKHOUSE_RO_PASSWORD"], safe="")
    host = os.environ.get("CLICKHOUSE_HOST", "clickhouse")
    port = os.environ.get("CLICKHOUSE_PORT", "8123")
    return f"clickhousedb://{user}:{password}@{host}:{port}/{SCHEMA}"


def ensure_database(api: Api) -> int:
    uri = clickhouse_uri()
    for attempt in range(1, 31):
        try:
            api.call(
                "POST",
                "/api/v1/database/test_connection/",
                json={"database_name": DB_NAME, "sqlalchemy_uri": uri, "impersonate_user": False},
            )
            break
        except Exception as exc:  # noqa: BLE001
            log.info("ClickHouse пока недоступен из Superset (%s), попытка %d", str(exc)[:200], attempt)
            time.sleep(5)
    else:
        raise SystemExit("Superset не может подключиться к ClickHouse")

    payload = {
        "database_name": DB_NAME,
        "sqlalchemy_uri": uri,
        "expose_in_sqllab": True,
        "allow_run_async": False,
        "allow_ctas": False,
        "allow_cvas": False,
        "allow_dml": False,
        "cache_timeout": 10,
        "extra": json.dumps({"allows_virtual_table_explore": True, "metadata_params": {}, "engine_params": {}}),
    }
    existing = [d for d in api.list_all("database") if d["database_name"] == DB_NAME]
    if existing:
        db_id = existing[0]["id"]
        api.call("PUT", f"/api/v1/database/{db_id}", json=payload)
        log.info("Подключение «%s» обновлено (id=%s)", DB_NAME, db_id)
    else:
        db_id = api.call("POST", "/api/v1/database/", json=payload)["id"]
        log.info("Создано подключение «%s» (id=%s): драйвер clickhouse-connect", DB_NAME, db_id)
    return db_id


# ----------------------------------------------------------------------------- датасеты
def ensure_dataset(api: Api, db_id: int, existing: list[dict], table: str, spec: dict) -> int:
    found = [d for d in existing if d["table_name"] == table and d.get("schema") == SCHEMA]
    if found:
        ds_id = found[0]["id"]
        api.call("PUT", f"/api/v1/dataset/{ds_id}/refresh")  # пересинхронизировать столбцы
    else:
        ds_id = api.call("POST", "/api/v1/dataset/", json={"database": db_id, "schema": SCHEMA, "table_name": table})[
            "id"
        ]
    ds = api.call("GET", f"/api/v1/dataset/{ds_id}")["result"]

    metric_ids = {m["metric_name"]: m["id"] for m in ds.get("metrics", [])}
    metrics = []
    for name, label, expression, fmt in spec["metrics"]:
        item = {"metric_name": name, "verbose_name": label, "expression": expression, "d3format": fmt}
        if name in metric_ids:
            item["id"] = metric_ids[name]
        metrics.append(item)

    columns = []
    for col in ds.get("columns", []):
        item = {k: col[k] for k in COLUMN_FIELDS if k in col}
        name = item["column_name"]
        if name in spec["labels"]:
            item["verbose_name"] = spec["labels"][name]
        if name == spec["dttm"]:
            item["is_dttm"] = True
        if name in spec["local"]:
            item["verbose_name"], item["expression"], item["is_dttm"], item["type"] = spec["local"][name]
        columns.append(item)
    existing_names = {c["column_name"] for c in columns}
    for name, (label, expression, is_dttm, col_type) in spec["local"].items():
        if name not in existing_names:
            columns.append(
                {
                    "column_name": name,
                    "verbose_name": label,
                    "expression": expression,
                    "type": col_type,
                    "is_dttm": is_dttm,
                    "groupby": True,
                    "filterable": False,
                    "is_active": True,
                }
            )

    api.call(
        "PUT",
        f"/api/v1/dataset/{ds_id}?override_columns=false",
        json={
            "main_dttm_col": spec["dttm"],
            "cache_timeout": 10,
            "description": spec["description"],
            "metrics": metrics,
            "columns": columns,
        },
    )
    log.info("Датасет %s.%s готов (id=%s, метрик %d)", SCHEMA, table, ds_id, len(metrics))
    return ds_id


# ----------------------------------------------------------------------------- графики
def time_filter(column: str, time_range: str) -> dict:
    return {
        "expressionType": "SIMPLE",
        "subject": column,
        "operator": "TEMPORAL_RANGE",
        "comparator": time_range,
        "clause": "WHERE",
        "sqlExpression": None,
        "isExtra": False,
        "isNew": False,
        "datasourceWarning": False,
        "filterOptionName": f"time_{column}",
    }


def chart_specs(ds: dict[str, int]) -> list[dict]:
    cat, pay, items, anom = (
        ds["agg_sales_by_category"],
        ds["agg_sales_by_payment"],
        ds["v_order_items"],
        ds["v_anomalies"],
    )

    def kpi(key, name, ds_id, metric, time_col, time_range, subheader, fmt):
        return {
            "key": key,
            "name": name,
            "viz": "big_number_total",
            "ds": ds_id,
            "realtime": True,
            "params": {
                "metric": metric,
                "adhoc_filters": [time_filter(time_col, time_range)],
                "subheader": subheader,
                "header_font_size": 0.4,
                "subheader_font_size": 0.15,
                "y_axis_format": fmt,
            },
        }

    def kpi_trend(key, name, metric, time_range, fmt):
        # Big Number с трендом: линия — по часам, число — метрика за весь период (aggregation=raw,
        # отдельный запрос без группировки), поэтому заказы и средний чек считаются корректно.
        return {
            "key": key,
            "name": name,
            "viz": "big_number",
            "ds": cat,
            "realtime": True,
            "params": {
                "x_axis": "ts_local",
                "time_grain_sqla": "PT1H",
                "metric": metric,
                "aggregation": "raw",
                "adhoc_filters": [time_filter("ts_minute", time_range)],
                "show_trend_line": True,
                "start_y_axis_at_zero": True,
                "compare_lag": "",
                "header_font_size": 0.4,
                "subheader_font_size": 0.15,
                "y_axis_format": fmt,
                "time_format": "%d.%m %H:00",
                "rolling_type": "None",
            },
        }

    return [
        kpi_trend("kpi_revenue_24h", "Выручка за 24 часа, ₽ (MV)", "total_revenue", LAST_24H, ",.0f"),
        kpi_trend("kpi_orders_today", "Заказов сегодня (MV)", "orders_count", TODAY, ",d"),
        kpi_trend("kpi_avg_check_today", "Средний чек сегодня, ₽ (MV)", "avg_check", TODAY, ",.0f"),
        kpi(
            "kpi_anomalies_today",
            "Аномалий сегодня",
            anom,
            "count",
            "event_time",
            TODAY,
            "по правилам из описания предметной области",
            ",d",
        ),
        {
            "key": "realtime_orders",
            "name": "Заказов в минуту — последние 3 часа (MV)",
            "viz": "echarts_timeseries_line",
            "ds": cat,
            "realtime": True,
            "params": {
                "x_axis": "ts_local",
                "time_grain_sqla": "PT1M",
                "metrics": ["orders_count"],
                "groupby": [],
                "adhoc_filters": [time_filter("ts_minute", LAST_3H)],
                "row_limit": 10000,
                "show_legend": False,
                "rich_tooltip": True,
                "markerEnabled": False,
                "seriesType": "line",
                "x_axis_time_format": "%H:%M",
                "tooltipTimeFormat": "%d.%m %H:%M",
                "y_axis_format": ",d",
                "truncateYAxis": False,
                "zoomable": False,
            },
        },
        {
            "key": "realtime_revenue_by_category",
            "name": "Выручка по категориям за 24 часа, шаг 15 минут (MV)",
            "viz": "echarts_area",
            "ds": cat,
            "realtime": True,
            "params": {
                "x_axis": "ts_local",
                "time_grain_sqla": "PT15M",
                "metrics": ["total_revenue"],
                "groupby": ["category"],
                "adhoc_filters": [time_filter("ts_minute", LAST_24H)],
                "row_limit": 10000,
                "stack": "Stack",
                "opacity": 0.7,
                "markerEnabled": False,
                "show_legend": True,
                "legendType": "plain",
                "legendOrientation": "top",
                "rich_tooltip": True,
                "x_axis_time_format": "%H:%M",
                "tooltipTimeFormat": "%d.%m %H:%M",
                "y_axis_format": "SMART_NUMBER",
                "order_desc": True,
            },
        },
        {
            "key": "orders_by_hour",
            "name": "Заказы по часам: суточная и недельная сезонность, тренд (MV)",
            "viz": "echarts_timeseries_line",
            "ds": cat,
            "realtime": False,
            "params": {
                "x_axis": "ts_local",
                "time_grain_sqla": "PT1H",
                "metrics": ["orders_count"],
                "groupby": [],
                "adhoc_filters": [time_filter("ts_minute", LAST_30D)],
                "row_limit": 50000,
                "show_legend": False,
                "rich_tooltip": True,
                "markerEnabled": False,
                "seriesType": "line",
                "x_axis_time_format": "%d.%m",
                "tooltipTimeFormat": "%a %d.%m %H:00",
                "y_axis_format": ",d",
                "zoomable": True,
            },
        },
        {
            "key": "revenue_by_category",
            "name": "Выручка по категориям (MV)",
            "viz": "echarts_timeseries_bar",
            "ds": cat,
            "realtime": False,
            "params": {
                "x_axis": "category",
                "metrics": ["total_revenue"],
                "groupby": [],
                "adhoc_filters": [time_filter("ts_minute", NO_FILTER)],
                "orientation": "horizontal",
                "row_limit": 100,
                "show_value": True,
                "show_legend": False,
                "y_axis_format": "SMART_NUMBER",
                "x_axis_sort": "total_revenue",
                "x_axis_sort_asc": True,
                "truncateXAxis": True,
            },
        },
        {
            "key": "payment_share",
            "name": "Способы оплаты: доля заказов (MV)",
            "viz": "pie",
            "ds": pay,
            "realtime": False,
            "params": {
                "groupby": ["payment_method"],
                "metric": "orders_count",
                "adhoc_filters": [time_filter("ts_minute", NO_FILTER)],
                "row_limit": 100,
                "sort_by_metric": True,
                "donut": True,
                "show_labels": True,
                "label_type": "percent",
                "labels_outside": True,
                "label_line": True,
                "show_legend": True,
                "legendType": "plain",
                "legendOrientation": "bottom",
                "number_format": ",d",
                "show_total": True,
                "innerRadius": 30,
                "outerRadius": 55,
            },
        },
        {
            "key": "avg_check_by_payment",
            "name": "Средний чек по способам оплаты (MV)",
            "viz": "table",
            "ds": pay,
            "realtime": False,
            "params": {
                "query_mode": "aggregate",
                "groupby": ["payment_method"],
                "metrics": ["orders_count", "avg_check"],
                "all_columns": [],
                "percent_metrics": [],
                "adhoc_filters": [time_filter("ts_minute", NO_FILTER)],
                "timeseries_limit_metric": "orders_count",
                "order_desc": True,
                "row_limit": 100,
                "show_cell_bars": True,
                "include_search": False,
                "server_pagination": False,
            },
        },
        {
            "key": "top_products",
            "name": "Топ-10 товаров по выручке",
            "viz": "table",
            "ds": items,
            "realtime": False,
            "params": {
                "query_mode": "aggregate",
                "groupby": ["product_name", "category"],
                "metrics": ["total_revenue", "units_sold", "orders_count"],
                "all_columns": [],
                "percent_metrics": [],
                "adhoc_filters": [time_filter("order_datetime", NO_FILTER)],
                "timeseries_limit_metric": "total_revenue",
                "order_desc": True,
                "row_limit": 10,
                "show_cell_bars": True,
                "include_search": False,
                "server_pagination": False,
            },
        },
        {
            "key": "anomalies",
            "name": "Последние аномалии",
            "viz": "table",
            "ds": anom,
            "realtime": False,
            "params": {
                # агрегатный режим: в «сырых строках» Superset не подставляет выражения вычисляемых столбцов
                "query_mode": "aggregate",
                "groupby": ["event_time_local", "anomaly_type", "order_id", "client_id", "details"],
                "metrics": [],
                "all_columns": [],
                "percent_metrics": [],
                "adhoc_filters": [time_filter("event_time", NO_FILTER)],
                "timeseries_limit_metric": "last_seen",
                "order_desc": True,
                "row_limit": 100,
                "include_search": True,
                "server_pagination": False,
            },
        },
    ]


def ensure_charts(api: Api, specs: list[dict], dashboard_id: int) -> dict[str, dict]:
    existing = {c["slice_name"]: c["id"] for c in api.list_all("chart")}
    result = {}
    for spec in specs:
        params = {"viz_type": spec["viz"], "datasource": f"{spec['ds']}__table", **spec["params"]}
        body = {
            "slice_name": spec["name"],
            "viz_type": spec["viz"],
            "datasource_id": spec["ds"],
            "datasource_type": "table",
            "params": json.dumps(params, ensure_ascii=False),
            "dashboards": [dashboard_id],
        }
        if spec["name"] in existing:
            chart_id = existing[spec["name"]]
            api.call("PUT", f"/api/v1/chart/{chart_id}", json=body)
        else:
            chart_id = api.call("POST", "/api/v1/chart/", json=body)["id"]
        result[spec["key"]] = {"id": chart_id, **spec}
        log.info("График «%s» (id=%s)", spec["name"], chart_id)
    return result


# ----------------------------------------------------------------------------- дашборд
INTRO = (
    "**Поток:** генератор (Python) → ClickHouse `fact_order_items` → материализованные представления → "
    "`agg_sales_by_category`, `agg_sales_by_payment`.  \n"
    "Графики с пометкой **(MV)** читают агрегаты MV: число заказов там хранится как множество "
    "`uniqExactState(order_id)`, средний чек считается при чтении. "
    f"Дашборд обновляется каждые {REFRESH_SEC} с; по умолчанию учитываются заказы со статусами "
    "«Оплачен» и «Ожидает оплаты»."
)


def build_layout(charts: dict[str, dict]) -> dict:
    rows = [
        [
            ("kpi_revenue_24h", 3, 34),
            ("kpi_orders_today", 3, 34),
            ("kpi_avg_check_today", 3, 34),
            ("kpi_anomalies_today", 3, 34),
        ],
        [("realtime_orders", 6, 56), ("realtime_revenue_by_category", 6, 56)],
        [("orders_by_hour", 12, 56)],
        [("revenue_by_category", 5, 60), ("payment_share", 4, 60), ("avg_check_by_payment", 3, 60)],
        [("top_products", 7, 64), ("anomalies", 5, 64)],
    ]
    pos: dict = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
        "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": DASHBOARD_TITLE}},
    }
    intro_row = "ROW-intro"
    pos["GRID_ID"]["children"].append(intro_row)
    pos[intro_row] = {
        "type": "ROW",
        "id": intro_row,
        "children": ["MARKDOWN-intro"],
        "parents": ["ROOT_ID", "GRID_ID"],
        "meta": {"background": "BACKGROUND_TRANSPARENT"},
    }
    pos["MARKDOWN-intro"] = {
        "type": "MARKDOWN",
        "id": "MARKDOWN-intro",
        "children": [],
        "parents": ["ROOT_ID", "GRID_ID", intro_row],
        "meta": {"width": 12, "height": 14, "code": INTRO},
    }
    for i, row in enumerate(rows, start=1):
        row_id = f"ROW-{i}"
        pos["GRID_ID"]["children"].append(row_id)
        pos[row_id] = {
            "type": "ROW",
            "id": row_id,
            "children": [],
            "parents": ["ROOT_ID", "GRID_ID"],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
        for key, width, height in row:
            chart = charts[key]
            el_id = f"CHART-{key}"
            pos[row_id]["children"].append(el_id)
            pos[el_id] = {
                "type": "CHART",
                "id": el_id,
                "children": [],
                "parents": ["ROOT_ID", "GRID_ID", row_id],
                "meta": {"chartId": chart["id"], "width": width, "height": height, "sliceName": chart["name"]},
            }
    return pos


def native_filters(charts: dict[str, dict], ds: dict[str, int]) -> list[dict]:
    all_ids = [c["id"] for c in charts.values()]
    realtime_ids = [c["id"] for c in charts.values() if c["realtime"]]

    def select_filter(fid, name, dataset_id, column, default=None, description=""):
        value = default or None
        return {
            "id": fid,
            "name": name,
            "filterType": "filter_select",
            "type": "NATIVE_FILTER",
            "targets": [{"datasetId": dataset_id, "column": {"name": column}}],
            "controlValues": {
                "multiSelect": True,
                "enableEmptyFilter": False,
                "defaultToFirstItem": False,
                "inverseSelection": False,
                "searchAllOptions": False,
            },
            "defaultDataMask": {
                "extraFormData": {"filters": [{"col": column, "op": "IN", "val": value}]} if value else {},
                "filterState": {"value": value},
                "ownState": {},
            },
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": []},
            "chartsInScope": all_ids,
            "tabsInScope": [],
            "description": description,
        }

    return [
        {
            "id": "NATIVE_FILTER-period",
            "name": "Период",
            "filterType": "filter_time",
            "type": "NATIVE_FILTER",
            "targets": [{}],
            "controlValues": {"enableEmptyFilter": False},
            "defaultDataMask": {
                "extraFormData": {"time_range": LAST_30D},
                "filterState": {"value": LAST_30D},
                "ownState": {},
            },
            "cascadeParentIds": [],
            "scope": {"rootPath": ["ROOT_ID"], "excluded": realtime_ids},
            "chartsInScope": [i for i in all_ids if i not in realtime_ids],
            "tabsInScope": [],
            "description": "Графики реального времени (KPI и последние часы) имеют свой период и не зависят от фильтра",
        },
        select_filter("NATIVE_FILTER-category", "Категория", ds["agg_sales_by_category"], "category"),
        select_filter("NATIVE_FILTER-payment", "Способ оплаты", ds["agg_sales_by_payment"], "payment_method"),
        select_filter(
            "NATIVE_FILTER-status",
            "Статус заказа",
            ds["agg_sales_by_category"],
            "order_status",
            default=DEFAULT_STATUSES,
            description="По умолчанию — оплаченные и ожидающие оплаты при получении заказы",
        ),
    ]


def ensure_dashboard(api: Api) -> int:
    found = [d for d in api.list_all("dashboard") if d.get("slug") == DASHBOARD_SLUG]
    if found:
        return found[0]["id"]
    dash_id = api.call(
        "POST",
        "/api/v1/dashboard/",
        json={"dashboard_title": DASHBOARD_TITLE, "slug": DASHBOARD_SLUG, "published": True},
    )["id"]
    log.info("Создан дашборд id=%s", dash_id)
    return dash_id


def main() -> None:
    api = Api(URL)
    wait_and_login(api)
    db_id = ensure_database(api)

    existing_datasets = api.list_all("dataset")
    ds = {table: ensure_dataset(api, db_id, existing_datasets, table, spec) for table, spec in DATASETS.items()}

    dash_id = ensure_dashboard(api)
    charts = ensure_charts(api, chart_specs(ds), dash_id)

    metadata = {
        "refresh_frequency": REFRESH_SEC,
        "timed_refresh_immune_slices": [],
        "native_filter_configuration": native_filters(charts, ds),
        "cross_filters_enabled": True,
        "color_scheme": "supersetColors",
        "label_colors": {},
        "shared_label_colors": [],
        "expanded_slices": {},
        "default_filters": "{}",
        "chart_configuration": {},
    }
    api.call(
        "PUT",
        f"/api/v1/dashboard/{dash_id}",
        json={
            "dashboard_title": DASHBOARD_TITLE,
            "slug": DASHBOARD_SLUG,
            "published": True,
            "position_json": json.dumps(build_layout(charts), ensure_ascii=False),
            "json_metadata": json.dumps(metadata, ensure_ascii=False),
        },
    )
    log.info("Дашборд готов: %s/superset/dashboard/%s/", os.environ.get("SUPERSET_PUBLIC_URL", URL), DASHBOARD_SLUG)


if __name__ == "__main__":
    main()
