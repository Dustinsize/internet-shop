"""Модель спроса во времени: суточная и недельная сезонность, тренд, акции и редкие события.

Всё расписание (акции на товары, распродажи, сбои, «боты») детерминировано от GEN_SEED и даты,
поэтому история, сгенерированная задним числом, и поток в реальном времени согласованы.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from .catalog import CATEGORIES

# Относительная активность по часам местного времени (00:00 … 23:00): ночью мало заказов,
# пик в обед и вечером. Нормируется к среднему 1.
_HOURLY_RAW = (
    0.30,
    0.18,
    0.12,
    0.10,
    0.10,
    0.15,
    0.30,
    0.55,
    0.80,
    0.95,
    1.05,
    1.15,
    1.30,
    1.25,
    1.15,
    1.10,
    1.10,
    1.20,
    1.40,
    1.65,
    1.80,
    1.70,
    1.25,
    0.70,
)
_HOURLY_MEAN = sum(_HOURLY_RAW) / len(_HOURLY_RAW)
HOURLY_PROFILE = tuple(v / _HOURLY_MEAN for v in _HOURLY_RAW)

# Пн … Вс: в выходные покупают больше
WEEKDAY_FACTOR = (0.95, 0.93, 0.97, 1.00, 1.05, 1.18, 1.12)

# Скидочные акции: время делится на недели, в каждой неделе у товара может быть одна акция
PROMO_SLOT = timedelta(days=7)
PROMO_PROBABILITY = 0.18
PROMO_PCTS = (5, 10, 15, 20, 25, 30, 40, 50)
PROMO_PCT_WEIGHTS = (10, 18, 18, 16, 12, 12, 8, 6)


@dataclass(frozen=True)
class Campaign:
    product_id: int
    start: datetime
    end: datetime
    pct: int


@dataclass(frozen=True)
class Event:
    kind: str  # flash_sale | outage | burst
    start: datetime
    end: datetime
    rate_multiplier: float = 1.0
    category: str | None = None  # для распродажи
    orders: int = 0  # для «бота»: сколько заказов за окно
    client_pick: float = 0.0  # для «бота»: какого клиента взять (доля от списка)

    def overlap_seconds(self, t0: datetime, t1: datetime) -> float:
        return max(0.0, (min(t1, self.end) - max(t0, self.start)).total_seconds())


class Demand:
    def __init__(
        self,
        seed: int,
        tz: ZoneInfo,
        orders_per_minute: float,
        new_clients_per_minute: float,
        trend_pct_per_week: float,
        trend_epoch: datetime,
        anomaly_rate: float,
    ):
        self.seed = seed
        self.tz = tz
        self.orders_per_minute = orders_per_minute
        self.new_clients_per_minute = new_clients_per_minute
        self.trend_base = 1 + trend_pct_per_week / 100
        self.trend_epoch = trend_epoch
        self.anomaly_rate = anomaly_rate
        self.promo_epoch = datetime(2024, 1, 1, tzinfo=tz)  # понедельник
        self.manual_events: list[Event] = []

    # ---------------- интенсивность ----------------
    def seasonality(self, ts: datetime) -> float:
        local = ts.astimezone(self.tz)
        pos = local.hour + local.minute / 60
        h0 = int(pos) % 24
        frac = pos - int(pos)
        hourly = HOURLY_PROFILE[h0] * (1 - frac) + HOURLY_PROFILE[(h0 + 1) % 24] * frac
        return hourly * WEEKDAY_FACTOR[local.weekday()]

    def trend(self, ts: datetime) -> float:
        weeks = (ts - self.trend_epoch).total_seconds() / (7 * 86400)
        return self.trend_base**weeks

    def base_orders_rate(self, ts: datetime) -> float:
        """Ожидаемое число заказов в минуту в момент ts без учёта событий."""
        return self.orders_per_minute * self.seasonality(ts) * self.trend(ts)

    def registrations_rate(self, ts: datetime) -> float:
        return self.new_clients_per_minute * self.seasonality(ts) * self.trend(ts)

    # ---------------- события ----------------
    def events_between(self, t0: datetime, t1: datetime) -> list[Event]:
        day = t0.astimezone(self.tz).date() - timedelta(days=1)
        last = t1.astimezone(self.tz).date()
        found: list[Event] = []
        while day <= last:
            found.extend(e for e in self._events_on(day) if e.overlap_seconds(t0, t1) > 0)
            day += timedelta(days=1)
        found.extend(e for e in self.manual_events if e.overlap_seconds(t0, t1) > 0)
        return found

    def add_manual_burst(self, now: datetime) -> Event:
        """Ручная аномалия для демонстрации: `docker compose kill -s SIGUSR1 generator`."""
        rnd = random.Random()
        event = Event("burst", now, now + timedelta(seconds=60), orders=rnd.randint(20, 35), client_pick=rnd.random())
        self.manual_events.append(event)
        self.manual_events = [e for e in self.manual_events if e.end > now - timedelta(hours=1)]
        return event

    @lru_cache(maxsize=4096)  # noqa: B019 — объект живёт всё время работы процесса
    def _events_on(self, day: date) -> tuple[Event, ...]:
        rnd = random.Random(f"{self.seed}:events:{day.isoformat()}")
        midnight = datetime(day.year, day.month, day.day, tzinfo=self.tz)
        events: list[Event] = []
        # Распродажа в категории: всплеск заказов, ~раз в 3 дня, днём или вечером
        if rnd.random() < 0.35:
            start = midnight + timedelta(hours=rnd.uniform(10, 21))
            events.append(
                Event(
                    "flash_sale",
                    start,
                    start + timedelta(minutes=rnd.uniform(20, 45)),
                    rate_multiplier=rnd.uniform(2.5, 3.5),
                    category=rnd.choice(CATEGORIES),
                )
            )
        # Сбой: заказы почти перестают поступать, ~раз в 8 дней
        if rnd.random() < 0.12:
            start = midnight + timedelta(hours=rnd.uniform(8, 23))
            events.append(Event("outage", start, start + timedelta(minutes=rnd.uniform(10, 25)), rate_multiplier=0.05))
        # «Бот»: один клиент делает десятки заказов за минуту
        if self.anomaly_rate > 0:
            for _ in range(_poisson(rnd, 1.2 * self.anomaly_rate)):
                start = midnight + timedelta(seconds=rnd.uniform(0, 86400 - 60))
                events.append(
                    Event(
                        "burst",
                        start,
                        start + timedelta(seconds=60),
                        orders=rnd.randint(15, 40),
                        client_pick=rnd.random(),
                    )
                )
        return tuple(events)

    # ---------------- скидочные акции ----------------
    def promo_slot(self, ts: datetime) -> int:
        return int((ts - self.promo_epoch) // PROMO_SLOT)

    @lru_cache(maxsize=200_000)  # noqa: B019
    def campaign(self, product_id: int, slot: int) -> Campaign | None:
        rnd = random.Random(f"{self.seed}:promo:{product_id}:{slot}")
        if rnd.random() > PROMO_PROBABILITY:
            return None
        slot_start = self.promo_epoch + slot * PROMO_SLOT
        offset_h = rnd.randrange(0, 96)
        duration_h = rnd.randrange(48, min(120, 168 - offset_h))
        pct = rnd.choices(PROMO_PCTS, weights=PROMO_PCT_WEIGHTS)[0]
        start = slot_start + timedelta(hours=offset_h)
        return Campaign(product_id, start, start + timedelta(hours=duration_h), pct)

    def active_discount_pct(self, product_id: int, ts: datetime) -> int:
        camp = self.campaign(product_id, self.promo_slot(ts))
        if camp and camp.start <= ts < camp.end:
            return camp.pct
        return 0

    def dimension_campaign(self, product_id: int, now: datetime) -> Campaign | None:
        """Что показать в справочнике: текущая акция, иначе ближайшая запланированная."""
        slot = self.promo_slot(now)
        for s in (slot, slot + 1):
            camp = self.campaign(product_id, s)
            if camp and now < camp.end:
                return camp
        return None


def _poisson(rnd: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 50:  # нормальное приближение для больших λ
        return max(0, round(rnd.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rnd.random()
        if p <= limit:
            return k
        k += 1


poisson = _poisson
