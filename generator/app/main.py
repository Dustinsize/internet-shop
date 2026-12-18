"""Главный цикл генератора.

Генерация «привязана ко времени»: курсор указывает, до какого момента данные уже записаны.
  * Первый старт: курсор = сейчас − GEN_BACKFILL_DAYS → история догоняется пачками по 6 часов.
  * Обычная работа: раз в GEN_BATCH_INTERVAL_SEC генерируется всё, что произошло с курсора до «сейчас».
  * ClickHouse недоступен: пачка повторяется с backoff, курсор стоит. Когда база вернётся,
    следующая пачка покроет весь пропущенный интервал — поток без дыр и без дублей.
  * Перезапуск: курсор = время последнего заказа в ClickHouse.
Сигналы: SIGTERM/SIGINT — дописать текущую пачку и выйти; SIGUSR1 — вбросить аномалию «бот».
Оба сигнала прерывают паузу между пачками, поэтому реакция не ждёт следующих GEN_BATCH_INTERVAL_SEC.
"""

from __future__ import annotations

import logging
import signal
import sys
import threading
import time
from datetime import datetime, timedelta

from .config import Config
from .demand import Demand
from .sink import ClickHouseSink, Stopped
from .world import CLIENT_COLUMNS, CLIENTS_TABLE, FACT_COLUMNS, FACT_TABLE, World

log = logging.getLogger("generator")

CATCHUP_THRESHOLD = timedelta(minutes=2)  # отстали больше — догонка (интервал пачек 2 с)
STATS_EVERY_SEC = 60
PRODUCTS_REFRESH_SEC = 60


def _fmt(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def run(cfg: Config) -> int:
    stop = threading.Event()
    burst_requested = threading.Event()
    wake = threading.Event()  # прерывает паузу между пачками

    def on_stop(signum, _frame):
        log.info("Получен %s: дописываем текущую пачку и выходим", signal.Signals(signum).name)
        stop.set()
        wake.set()

    def on_burst(_signum, _frame):
        burst_requested.set()
        wake.set()

    signal.signal(signal.SIGTERM, on_stop)
    signal.signal(signal.SIGINT, on_stop)
    if hasattr(signal, "SIGUSR1"):
        signal.signal(signal.SIGUSR1, on_burst)

    log.info("Старт генератора: %s", cfg.describe())
    sink = ClickHouseSink(cfg, stop)
    demand = Demand(
        cfg.seed,
        cfg.tz,
        cfg.orders_per_minute,
        cfg.new_clients_per_minute,
        cfg.trend_pct_per_week,
        cfg.trend_epoch,
        cfg.anomaly_rate,
    )
    try:
        sink.connect()
        sink.wait_for_schema()
        world = World.bootstrap(cfg, demand, sink)
        _loop(cfg, sink, world, demand, stop, burst_requested, wake)
    except Stopped as exc:
        log.warning("%s. Незаписанный интервал будет сгенерирован заново при следующем старте.", exc)
    finally:
        sink.close()
    log.info("Генератор остановлен")
    return 0


def _loop(
    cfg: Config,
    sink: ClickHouseSink,
    world: World,
    demand: Demand,
    stop: threading.Event,
    burst_requested: threading.Event,
    wake: threading.Event,
) -> None:
    chunk = timedelta(minutes=cfg.catchup_chunk_minutes)
    stats = {"orders": 0, "items": 0, "clients": 0, "batches": 0}
    anomalies_total: dict[str, int] = {}
    last_stats = time.monotonic()
    last_products = time.monotonic()
    catchup_started: float | None = None

    while not stop.is_set():
        tick = time.monotonic()
        now = datetime.now(cfg.tz).replace(microsecond=0)

        if burst_requested.is_set():
            burst_requested.clear()
            event = demand.add_manual_burst(now)
            log.warning("Ручная аномалия: «бот» сделает ~%d заказов за минуту с %s", event.orders, event.start)

        lag = now - world.cursor
        catching_up = lag > CATCHUP_THRESHOLD
        end = min(now, world.cursor + chunk) if catching_up else now
        if end <= world.cursor:
            _pause(wake, cfg.batch_interval_sec)
            continue
        if catching_up and catchup_started is None:
            catchup_started = time.monotonic()
            log.info("Догоняем поток: отставание %s", str(lag).split(".")[0])

        batch = world.generate(world.cursor, end)
        sink.insert(CLIENTS_TABLE, CLIENT_COLUMNS, batch.clients)
        sink.insert(FACT_TABLE, FACT_COLUMNS, batch.items)
        world.cursor = end
        sink.heartbeat()

        stats["orders"] += batch.orders
        stats["items"] += len(batch.items)
        stats["clients"] += len(batch.clients)
        stats["batches"] += 1
        for kind, n in batch.anomalies.items():
            anomalies_total[kind] = anomalies_total.get(kind, 0) + n

        if catching_up:
            log.info(
                "Догонка: записано до %s — заказов %s, позиций %s, новых клиентов %s",
                end.strftime("%Y-%m-%d %H:%M"),
                _fmt(batch.orders),
                _fmt(len(batch.items)),
                _fmt(len(batch.clients)),
            )
            continue  # без паузы: история пишется так быстро, как успевает ClickHouse

        if catchup_started is not None:
            log.info(
                "Догнали реальное время за %.0f с, дальше — поток раз в %.1f с",
                time.monotonic() - catchup_started,
                cfg.batch_interval_sec,
            )
            catchup_started = None
            last_stats = time.monotonic()
            stats = dict.fromkeys(stats, 0)
            anomalies_total.clear()

        if time.monotonic() - last_products >= PRODUCTS_REFRESH_SEC:
            world.publish_products(sink, now, reason="смена акций")
            last_products = time.monotonic()

        if time.monotonic() - last_stats >= STATS_EVERY_SEC:
            extra = ", ".join(f"{k}: {v}" for k, v in sorted(anomalies_total.items())) or "нет"
            log.info(
                "За %.0f с: пачек %d, заказов %s, позиций %s, новых клиентов %s; аномалий — %s",
                time.monotonic() - last_stats,
                stats["batches"],
                _fmt(stats["orders"]),
                _fmt(stats["items"]),
                _fmt(stats["clients"]),
                extra,
            )
            stats = dict.fromkeys(stats, 0)
            anomalies_total.clear()
            last_stats = time.monotonic()

        _pause(wake, max(0.0, cfg.batch_interval_sec - (time.monotonic() - tick)))


def _pause(wake: threading.Event, seconds: float) -> None:
    """Пауза до следующей пачки; SIGTERM или SIGUSR1 обрывают её сразу."""
    wake.wait(seconds)
    wake.clear()


def main() -> int:
    cfg = Config.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-10s | %(message)s",
        stream=sys.stdout,
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("clickhouse_connect").setLevel(logging.WARNING)
    return run(cfg)
