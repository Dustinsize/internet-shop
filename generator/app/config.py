"""Настройки генератора из переменных окружения."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import TypeVar
from zoneinfo import ZoneInfo

T = TypeVar("T")


def _env(name: str, default: T, cast: Callable[[str], T]) -> T:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return cast(raw.strip())
    except ValueError as exc:
        raise SystemExit(f"Некорректное значение {name}={raw!r}: {exc}") from exc


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Не задана переменная окружения {name} (см. .env.example)")
    return value


@dataclass(frozen=True)
class Config:
    # подключение к ClickHouse
    ch_host: str
    ch_port: int
    ch_user: str
    ch_password: str
    ch_database: str
    # модель данных
    tz: ZoneInfo
    seed: int
    batch_interval_sec: float
    orders_per_minute: float
    new_clients_per_minute: float
    trend_pct_per_week: float
    trend_epoch: datetime
    backfill_days: float
    products: int
    initial_clients: int
    anomaly_rate: float
    # служебное
    log_level: str
    catchup_chunk_minutes: int
    max_backoff_sec: float
    heartbeat_file: str

    @classmethod
    def from_env(cls) -> Config:
        tz = ZoneInfo(_env("TZ", "Asia/Vladivostok", str))
        epoch_day = _env("GEN_TREND_EPOCH", date(2026, 11, 1), date.fromisoformat)
        cfg = cls(
            ch_host=_env("CLICKHOUSE_HOST", "clickhouse", str),
            ch_port=_env("CLICKHOUSE_PORT", 8123, int),
            ch_user=_required("CLICKHOUSE_USER"),
            ch_password=_required("CLICKHOUSE_PASSWORD"),
            ch_database=_env("CLICKHOUSE_DB", "shop", str),
            tz=tz,
            seed=_env("GEN_SEED", 42, int),
            batch_interval_sec=_env("GEN_BATCH_INTERVAL_SEC", 2.0, float),
            orders_per_minute=_env("GEN_ORDERS_PER_MINUTE", 60.0, float),
            new_clients_per_minute=_env("GEN_NEW_CLIENTS_PER_MINUTE", 0.6, float),
            trend_pct_per_week=_env("GEN_TREND_PCT_PER_WEEK", 3.0, float),
            trend_epoch=datetime(epoch_day.year, epoch_day.month, epoch_day.day, tzinfo=tz),
            backfill_days=_env("GEN_BACKFILL_DAYS", 30.0, float),
            products=_env("GEN_PRODUCTS", 500, int),
            initial_clients=_env("GEN_INITIAL_CLIENTS", 20000, int),
            anomaly_rate=_env("GEN_ANOMALY_RATE", 1.0, float),
            log_level=_env("GEN_LOG_LEVEL", "INFO", str).upper(),
            catchup_chunk_minutes=_env("GEN_CATCHUP_CHUNK_MINUTES", 360, int),
            max_backoff_sec=_env("GEN_MAX_BACKOFF_SEC", 10.0, float),
            heartbeat_file=_env("GEN_HEARTBEAT_FILE", "/tmp/heartbeat", str),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        checks = {
            "GEN_BATCH_INTERVAL_SEC должен быть > 0": self.batch_interval_sec > 0,
            "GEN_ORDERS_PER_MINUTE должен быть > 0": self.orders_per_minute > 0,
            "GEN_NEW_CLIENTS_PER_MINUTE должен быть ≥ 0": self.new_clients_per_minute >= 0,
            "GEN_BACKFILL_DAYS должен быть ≥ 0": self.backfill_days >= 0,
            "GEN_PRODUCTS должен быть ≥ 50": self.products >= 50,
            "GEN_INITIAL_CLIENTS должен быть ≥ 100": self.initial_clients >= 100,
            "GEN_ANOMALY_RATE должен быть ≥ 0": self.anomaly_rate >= 0,
            "GEN_CATCHUP_CHUNK_MINUTES должен быть ≥ 1": self.catchup_chunk_minutes >= 1,
        }
        errors = [msg for msg, ok in checks.items() if not ok]
        if errors:
            raise SystemExit("Ошибки конфигурации: " + "; ".join(errors))

    def describe(self) -> str:
        """Настройки для лога (без пароля)."""
        return (
            f"ClickHouse={self.ch_host}:{self.ch_port}/{self.ch_database} user={self.ch_user}, "
            f"TZ={self.tz.key}, seed={self.seed}, interval={self.batch_interval_sec}s, "
            f"orders/min={self.orders_per_minute}, new clients/min={self.new_clients_per_minute}, "
            f"trend={self.trend_pct_per_week}%/нед от {self.trend_epoch.date()}, "
            f"backfill={self.backfill_days} дн., products={self.products}, "
            f"initial clients={self.initial_clients}, anomaly x{self.anomaly_rate}"
        )
