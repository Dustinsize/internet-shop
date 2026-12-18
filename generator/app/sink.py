"""Запись в ClickHouse: подключение, ожидание схемы, вставки пачками с повтором и backoff.

* Любая операция повторяется при ошибке с экспоненциальной паузой (1, 2, 4, 8 … до GEN_MAX_BACKOFF_SEC = 10 с)
  и случайным разбросом ±15 %, пока не получится или пока процесс не попросят остановиться.
* Каждая пачка уходит с insert_deduplication_token. Если ClickHouse успел записать пачку, но ответ
  потерялся, повтор с тем же токеном ClickHouse отбросит — дублей в таблице и в MV не будет.
* Значения в SQL не склеиваются со строкой запроса: они передаются параметрами ClickHouse
  (`{db:Identifier}`, `{names:Array(String)}` …) и подставляются на сервере с проверкой типа.
"""

from __future__ import annotations

import contextlib
import logging
import random
import threading
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import clickhouse_connect

from .config import Config

log = logging.getLogger("clickhouse")

REQUIRED_OBJECTS = (
    "dim_products",
    "dim_clients",
    "dim_date",
    "fact_order_items",
    "agg_sales_by_category",
    "agg_sales_by_payment",
    "mv_sales_by_category",
    "mv_sales_by_payment",
    "dict_products",
)


class Stopped(Exception):
    """Остановка процесса во время ожидания ClickHouse."""


class ClickHouseSink:
    def __init__(self, cfg: Config, stop: threading.Event):
        self.cfg = cfg
        self.stop = stop
        self.client = None
        self.run_id = uuid.uuid4().hex[:12]
        self.seq = 0
        self.heartbeat_path = Path(cfg.heartbeat_file)

    # ---------------- служебное ----------------
    def heartbeat(self) -> None:
        with contextlib.suppress(OSError):
            self.heartbeat_path.touch()

    def _connect(self):
        client = clickhouse_connect.get_client(
            host=self.cfg.ch_host,
            port=self.cfg.ch_port,
            username=self.cfg.ch_user,
            password=self.cfg.ch_password,
            database=self.cfg.ch_database,
            connect_timeout=5,
            send_receive_timeout=120,
            autogenerate_session_id=False,
        )
        log.info("Подключились к ClickHouse %s (версия %s)", self.cfg.ch_host, client.server_version)
        return client

    def _retry(self, what: str, action: Callable[[Any], Any]) -> Any:
        attempt = 0
        while True:
            try:
                if self.client is None:
                    self.client = self._connect()
                result = action(self.client)
                if attempt:
                    log.info("%s: получилось с попытки %d", what, attempt + 1)
                return result
            except Exception as exc:  # любая ошибка сети/БД ведёт к повтору
                attempt += 1
                if self.stop.is_set():
                    raise Stopped(f"{what}: остановка во время ожидания ClickHouse") from exc
                if _looks_like_connection_error(exc):
                    self.client = None  # пересоздадим подключение
                delay = min(self.cfg.max_backoff_sec, 2 ** (attempt - 1)) * random.uniform(0.85, 1.15)
                level = logging.WARNING if attempt < 10 or attempt % 10 == 0 else logging.DEBUG
                log.log(
                    level,
                    "%s: ошибка (%s: %s). Попытка %d, повтор через %.1f с",
                    what,
                    type(exc).__name__,
                    _short(exc),
                    attempt,
                    delay,
                )
                self.heartbeat()  # процесс жив, просто ждёт базу
                self.stop.wait(delay)  # при остановке выйдем сразу и сделаем последнюю попытку

    # ---------------- публичные операции ----------------
    def connect(self) -> None:
        self._retry("Подключение к ClickHouse", lambda client: client.command("SELECT 1"))

    def wait_for_schema(self) -> None:
        sql = """
            SELECT count() FROM (
                SELECT name FROM system.tables
                WHERE database = {db:String} AND has({names:Array(String)}, name)
                UNION DISTINCT
                SELECT name FROM system.dictionaries
                WHERE database = {db:String} AND has({names:Array(String)}, name)
            )
        """
        params = {"db": self.cfg.ch_database, "names": list(REQUIRED_OBJECTS)}

        def check(client):
            found = int(client.command(sql, parameters=params))
            if found < len(REQUIRED_OBJECTS):
                raise RuntimeError(f"схема ещё не готова: {found} из {len(REQUIRED_OBJECTS)} объектов")
            return found

        self._retry("Проверка схемы", check)
        log.info("Схема %s на месте", self.cfg.ch_database)

    def query_rows(self, sql: str, parameters: dict[str, Any] | None = None) -> list[tuple]:
        return self._retry("Запрос", lambda client: client.query(sql, parameters=parameters).result_rows)

    def query_one(self, sql: str, parameters: dict[str, Any] | None = None) -> tuple:
        rows = self.query_rows(sql, parameters)
        return rows[0] if rows else ()

    def command(self, sql: str, parameters: dict[str, Any] | None = None, quiet: bool = False) -> Any:
        if quiet:
            try:
                return self.client.command(sql, parameters=parameters) if self.client else None
            except Exception as exc:  # noqa: BLE001
                log.debug("Команда %s не выполнена: %s", sql, _short(exc))
                return None
        return self._retry("Команда", lambda client: client.command(sql, parameters=parameters))

    def insert(self, table: str, columns: Sequence[str], rows: list[tuple]) -> None:
        if not rows:
            return
        self.seq += 1
        settings = {
            "insert_deduplication_token": f"{self.run_id}:{table}:{self.seq}",
            "deduplicate_blocks_in_dependent_materialized_views": 1,
        }
        self._retry(
            f"Вставка в {table} ({len(rows)} строк)",
            lambda client: client.insert(table, rows, column_names=list(columns), settings=settings),
        )
        self.heartbeat()

    def close(self) -> None:
        if self.client is not None:
            with contextlib.suppress(Exception):
                self.client.close()


def _looks_like_connection_error(exc: Exception) -> bool:
    text = f"{type(exc).__name__} {exc}".lower()
    return any(s in text for s in ("connection", "timeout", "timed out", "refused", "resolve", "reset", "unreachable"))


def _short(exc: Exception, limit: int = 300) -> str:
    text = " ".join(str(exc).split())
    return text if len(text) <= limit else text[:limit] + "…"
