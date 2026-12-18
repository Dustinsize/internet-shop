"""Состояние генератора (каталог, клиенты, счётчики id) и генерация пачек данных за интервал времени.

В ClickHouse нет автоинкремента и внешних ключей, поэтому:
  * id назначает генератор — единственный писатель; при старте он продолжает с max(id) + 1;
  * ссылочную целостность обеспечивает порядок записи: сначала справочники, потом факты,
    и заказ никогда не ссылается на клиента, зарегистрированного позже самого заказа.

Инвариант держится и после перезапуска. Клиенты пишутся раньше заказов своей пачки, поэтому в dim_clients
могут оказаться регистрации позже последнего записанного заказа (хвост пачки или пачка, чья вставка факта
не прошла). При старте такие клиенты не попадают в пул покупателей сразу, а ждут в очереди, пока время
генерации не дойдёт до их регистрации. Новые регистрации до max(registered_at) уже записанных клиентов
не генерируются: этот интервал регистраций уже есть в базе, иначе появились бы клиенты-«двойники».

Все запросы параметризованы (`{db:Identifier}`, `{table:Identifier}`): значения не склеиваются с SQL.
"""

from __future__ import annotations

import bisect
import heapq
import logging
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import accumulate
from typing import TYPE_CHECKING

from .catalog import (
    AGE_GROUPS,
    GENDERS,
    PAYMENT_CARD,
    PAYMENT_INSTALLMENT,
    PAYMENT_ON_DELIVERY,
    PAYMENT_SBP,
    STATUS_AWAITING,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_PAID,
    Product,
    client_activity,
    client_profile,
    generate_catalog,
    max_qty_for,
    product_popularity,
    segment_category_weights,
)
from .config import Config
from .demand import Demand, poisson

if TYPE_CHECKING:
    from .sink import ClickHouseSink

log = logging.getLogger("world")

FACT_TABLE = "fact_order_items"
FACT_COLUMNS = (
    "order_item_id",
    "order_id",
    "order_datetime",
    "product_id",
    "client_id",
    "payment_method",
    "quantity",
    "unit_price",
    "discount_amount",
    "line_amount",
    "order_status",
)
CLIENTS_TABLE = "dim_clients"
CLIENT_COLUMNS = ("client_id", "gender", "age_group", "reg_city", "registered_at")
PRODUCTS_TABLE = "dim_products"
PRODUCT_COLUMNS = (
    "product_id",
    "name",
    "category",
    "brand",
    "base_price",
    "color",
    "size",
    "discount_pct",
    "discount_start",
    "discount_end",
    "updated_at",
)

LINES_CUM = list(accumulate((55, 24, 11, 6, 3, 1)))  # 1…6 позиций в заказе
QTY_CUM = list(accumulate((80, 14, 4, 1.5, 0.5)))  # 1…5 штук в позиции
PROMO_SHARE = 0.15  # доля позиций, которые покупатель выбрал «из акций»
FIRST_ORDER_PROB = 0.45  # новый клиент делает первый заказ вскоре после регистрации
FIRST_ORDER_DELAY_MIN = 15  # среднее время до первого заказа, минут
ANOMALY_LINE_PROB = 0.0003  # вероятность каждого типа аномалии на позицию (× GEN_ANOMALY_RATE)
FIRST_ORDER_ID = 1_000_001
FIRST_ITEM_ID = 1

SEGMENTS = [(g, a) for g, _ in GENDERS for a, _ in AGE_GROUPS]
SEGMENT_INDEX = {s: i for i, s in enumerate(SEGMENTS)}


def kop(value: int) -> Decimal:
    """Копейки → Decimal с двумя знаками (деньги считаем в целых, чтобы не было ошибок float)."""
    return Decimal(value).scaleb(-2)


class _Sampler:
    """Выбор элемента с весами за O(log n) по накопленным весам."""

    def __init__(self, items: list, weights: list[float]):
        self.items = items
        self.cum = list(accumulate(weights))
        self.total = self.cum[-1]

    def pick(self, rnd: random.Random):
        idx = bisect.bisect_right(self.cum, rnd.random() * self.total)
        return self.items[min(idx, len(self.items) - 1)]


def _pick_index(cum: list[float], rnd: random.Random) -> int:
    return min(bisect.bisect_right(cum, rnd.random() * cum[-1]), len(cum) - 1)


class ClientPool:
    """Клиенты, из которых выбираются покупатели (вес = активность клиента)."""

    def __init__(self, seed: int):
        self.seed = seed
        self.ids: list[int] = []
        self.segments: list[int] = []
        self.cum: list[float] = []
        self.total = 0.0

    def __len__(self) -> int:
        return len(self.ids)

    def add(self, client_id: int, gender: str, age_group: str) -> None:
        self.total += client_activity(self.seed, client_id)
        self.ids.append(client_id)
        self.segments.append(SEGMENT_INDEX.get((gender, age_group), 0))
        self.cum.append(self.total)

    def pick(self, rnd: random.Random) -> int:
        idx = bisect.bisect_right(self.cum, rnd.random() * self.total)
        return min(idx, len(self.ids) - 1)


@dataclass
class Batch:
    start: datetime
    end: datetime
    clients: list[tuple] = field(default_factory=list)
    items: list[tuple] = field(default_factory=list)
    orders: int = 0
    anomalies: Counter = field(default_factory=Counter)


class World:
    def __init__(
        self,
        cfg: Config,
        demand: Demand,
        products: list[Product],
        cursor: datetime,
        next_order_id: int,
        next_item_id: int,
        next_client_id: int,
    ):
        self.cfg = cfg
        self.demand = demand
        self.products = products
        self.cursor = cursor
        self.next_order_id = next_order_id
        self.next_item_id = next_item_id
        self.next_client_id = next_client_id
        self.rng = random.Random(f"{cfg.seed}:stream:{int(cursor.timestamp())}")
        self.clients = ClientPool(cfg.seed)
        self.first_orders: list[tuple[datetime, int]] = []  # (когда, индекс клиента в пуле)
        # клиенты из базы, зарегистрированные позже курсора: (registered_at, client_id, пол, возраст)
        self.pending_clients: list[tuple[datetime, int, str, str]] = []
        # до этого момента регистрации уже записаны прошлым запуском — новые раньше него не генерируем
        self.registrations_until: datetime | None = None
        self.burst_clients: dict[tuple, int] = {}
        self.published_dim: dict[int, tuple] = {}  # product_id -> (pct, start, end) в справочнике
        self._samplers: dict[tuple[int, str | None], _Sampler] = {}
        self._promo_cache: dict[int, _Sampler | None] = {}
        self.anomaly_prob = ANOMALY_LINE_PROB * cfg.anomaly_rate

    # ======================= старт: загрузка или создание справочников =======================
    @classmethod
    def bootstrap(cls, cfg: Config, demand: Demand, sink: ClickHouseSink) -> World:
        now = datetime.now(cfg.tz).replace(microsecond=0)
        db = cfg.ch_database

        max_order, max_item, max_ts, n_items = sink.query_one(
            "SELECT max(order_id), max(order_item_id), toUnixTimestamp(max(order_datetime)), count() "
            "FROM {db:Identifier}.{table:Identifier}",
            {"db": db, "table": FACT_TABLE},
        )
        backfill_start = now - timedelta(days=cfg.backfill_days)
        if n_items:
            cursor = max(datetime.fromtimestamp(max_ts + 1, cfg.tz), backfill_start)
            log.info(
                "В ClickHouse уже %s позиций, последний заказ %s — продолжаем с этого момента",
                f"{n_items:,}".replace(",", " "),
                datetime.fromtimestamp(max_ts, cfg.tz),
            )
        else:
            cursor = backfill_start
            log.info("Таблица фактов пуста: сгенерируем историю за %s дн. с %s", cfg.backfill_days, cursor)

        products = cls._load_or_create_products(cfg, sink)
        max_client = sink.query_one(
            "SELECT max(client_id) FROM {db:Identifier}.{table:Identifier}", {"db": db, "table": CLIENTS_TABLE}
        )[0]
        world = cls(
            cfg,
            demand,
            products,
            cursor,
            next_order_id=max(max_order + 1, FIRST_ORDER_ID) if n_items else FIRST_ORDER_ID,
            next_item_id=max(max_item + 1, FIRST_ITEM_ID) if n_items else FIRST_ITEM_ID,
            next_client_id=(max_client or 0) + 1,
        )
        for pid, pct, start, end in sink.query_rows(
            "SELECT product_id, discount_pct, toUnixTimestamp(discount_start), toUnixTimestamp(discount_end) "
            "FROM {db:Identifier}.{table:Identifier} FINAL",
            {"db": db, "table": PRODUCTS_TABLE},
        ):
            world.published_dim[pid] = (pct, start, end)
        world.publish_products(sink, now, reason="старт")
        world._load_or_create_clients(sink)
        return world

    @staticmethod
    def _load_or_create_products(cfg: Config, sink: ClickHouseSink) -> list[Product]:
        rows = sink.query_rows(
            "SELECT product_id, name, category, brand, toUInt64(base_price * 100), color, size "
            "FROM {db:Identifier}.{table:Identifier} FINAL ORDER BY product_id",
            {"db": cfg.ch_database, "table": PRODUCTS_TABLE},
        )
        if rows:
            products = [
                Product(
                    pid,
                    name,
                    cat,
                    brand,
                    int(price),
                    color,
                    size,
                    max_qty_for(name),
                    product_popularity(cfg.seed, pid, int(price)),
                )
                for pid, name, cat, brand, price, color, size in rows
            ]
            log.info("Каталог загружен из ClickHouse: %d товаров", len(products))
        else:
            products = generate_catalog(cfg.products, cfg.seed)
            log.info(
                "Каталог сгенерирован: %d товаров в %d категориях", len(products), len({p.category for p in products})
            )
        return products

    def _load_or_create_clients(self, sink: ClickHouseSink) -> None:
        rows = sink.query_rows(
            "SELECT client_id, gender, age_group, toUnixTimestamp(registered_at) "
            "FROM {db:Identifier}.{table:Identifier} FINAL ORDER BY registered_at, client_id",
            {"db": self.cfg.ch_database, "table": CLIENTS_TABLE},
        )
        if rows:
            for cid, gender, age, reg_ts in rows:
                registered = datetime.fromtimestamp(reg_ts, self.cfg.tz)
                if registered < self.cursor:
                    self.clients.add(cid, gender, age)
                else:  # зарегистрирован «в будущем» относительно курсора: в пул попадёт в свой момент
                    self.pending_clients.append((registered, cid, gender, age))
            last_registration = datetime.fromtimestamp(rows[-1][3], self.cfg.tz)
            if last_registration >= self.cursor:
                self.registrations_until = last_registration
            log.info("Клиенты загружены из ClickHouse: %d", len(rows))
            if self.pending_clients:
                log.info(
                    "Из них %d зарегистрированы позже курсора %s: попадут в пул по мере хода времени; "
                    "новые регистрации — только после %s",
                    len(self.pending_clients),
                    self.cursor,
                    last_registration,
                )
            return
        # Стартовая клиентская база: регистрации за полтора года до начала истории,
        # чем ближе к началу истории, тем чаще (магазин растёт)
        rnd = random.Random(f"{self.cfg.seed}:initial-clients")
        span = timedelta(days=540).total_seconds()
        times = sorted(
            self.cursor - timedelta(seconds=60 + span * rnd.random() ** 1.6) for _ in range(self.cfg.initial_clients)
        )
        rows_out = []
        for ts in times:
            cid = self.next_client_id
            self.next_client_id += 1
            gender, age, city = client_profile(self.cfg.seed, cid)
            rows_out.append((cid, gender, age, city, ts))
            self.clients.add(cid, gender, age)
        for i in range(0, len(rows_out), 50_000):
            sink.insert(CLIENTS_TABLE, CLIENT_COLUMNS, rows_out[i : i + 50_000])
        log.info("Создана стартовая клиентская база: %d клиентов", len(rows_out))

    # ======================= справочник товаров: скидки меняются со временем =======================
    def publish_products(self, sink: ClickHouseSink, now: datetime, reason: str) -> int:
        """Записывает новые версии строк dim_products для товаров, у которых сменилась акция."""
        rows = []
        stamp = datetime.now(self.cfg.tz)
        for p in self.products:
            camp = self.demand.dimension_campaign(p.product_id, now)
            state = (camp.pct, int(camp.start.timestamp()), int(camp.end.timestamp())) if camp else (0, None, None)
            if self.published_dim.get(p.product_id) == state:
                continue
            rows.append(
                (
                    p.product_id,
                    p.name,
                    p.category,
                    p.brand,
                    kop(p.base_price_kop),
                    p.color,
                    p.size,
                    camp.pct if camp else 0,
                    camp.start if camp else None,
                    camp.end if camp else None,
                    stamp,
                )
            )
            self.published_dim[p.product_id] = state
        if rows:
            sink.insert(PRODUCTS_TABLE, PRODUCT_COLUMNS, rows)
            sink.command(
                "SYSTEM RELOAD DICTIONARY {db:Identifier}.dict_products", {"db": self.cfg.ch_database}, quiet=True
            )
            log.info("Справочник товаров (%s): записано версий строк — %d", reason, len(rows))
        return len(rows)

    # ======================= генерация потока =======================
    def generate(self, t0: datetime, t1: datetime) -> Batch:
        """Все события интервала [t0, t1): регистрации клиентов и заказы. Шаг — до минуты."""
        rnd = self.rng
        batch = Batch(t0, t1)
        events = self.demand.events_between(t0, t1)
        a = t0
        while a < t1:
            b = min(t1, a.replace(second=0, microsecond=0) + timedelta(minutes=1))
            span = (b - a).total_seconds()

            multiplier, boost = 1.0, None
            for e in events:
                if e.kind in ("flash_sale", "outage") and e.start <= a < e.end:
                    multiplier *= e.rate_multiplier
                    if e.kind == "flash_sale":
                        boost = e.category

            # 1. регистрации: попадают в пул только после заказов этого шага, чтобы заказ
            #    не мог оказаться раньше регистрации своего клиента.
            #    Клиенты, уже записанные прошлым запуском на этот интервал, приходят из очереди;
            #    новые генерируются только после последней записанной регистрации.
            new_clients = []
            while self.pending_clients and self.pending_clients[0][0] < b:
                new_clients.append(self.pending_clients.pop(0))
            reg_from = a
            if self.registrations_until is not None:
                reg_from = max(a, self.registrations_until + timedelta(seconds=1))
                if b > self.registrations_until:
                    self.registrations_until = None
            reg_span = (b - reg_from).total_seconds()
            if reg_span > 0:
                for _ in range(poisson(rnd, self.demand.registrations_rate(a) * reg_span / 60)):
                    ts = reg_from + timedelta(seconds=rnd.uniform(0, reg_span))
                    cid = self.next_client_id
                    self.next_client_id += 1
                    gender, age, city = client_profile(self.cfg.seed, cid)
                    batch.clients.append((cid, gender, age, city, ts))
                    new_clients.append((ts, cid, gender, age))

            # 2. обычные заказы
            n_orders = poisson(rnd, self.demand.base_orders_rate(a) * multiplier * span / 60)
            for ts in sorted(a + timedelta(seconds=rnd.uniform(0, span)) for _ in range(n_orders)):
                self._order(batch, ts, self.clients.pick(rnd), boost)

            # 3. «бот»: десятки заказов одного клиента за минуту
            for e in events:
                if e.kind != "burst" or not len(self.clients):
                    continue
                overlap = e.overlap_seconds(a, b)
                if overlap <= 0:
                    continue
                key = (e.start, e.client_pick)
                if key not in self.burst_clients:
                    self.burst_clients[key] = int(e.client_pick * (len(self.clients) - 1))
                    log.debug("Аномалия «бот» в %s: клиент %s", e.start, self.clients.ids[self.burst_clients[key]])
                start = max(a, e.start)
                for _ in range(poisson(rnd, e.orders * overlap / 60)):
                    self._order(
                        batch,
                        start + timedelta(seconds=rnd.uniform(0, overlap)),
                        self.burst_clients[key],
                        boost,
                        burst=True,
                    )

            # 4. новые клиенты становятся доступны; часть из них скоро сделает первый заказ
            for ts, cid, gender, age in new_clients:
                self.clients.add(cid, gender, age)
                if rnd.random() < FIRST_ORDER_PROB:
                    delay = min(rnd.expovariate(1 / FIRST_ORDER_DELAY_MIN), 360)
                    heapq.heappush(self.first_orders, (ts + timedelta(minutes=delay), len(self.clients) - 1))
            while self.first_orders and self.first_orders[0][0] < b:
                ts, idx = heapq.heappop(self.first_orders)
                self._order(batch, max(ts, a), idx, boost)

            a = b

        if len(self.burst_clients) > 1000:
            self.burst_clients.clear()
        return batch

    def _product_sampler(self, segment: int, boost: str | None) -> _Sampler:
        key = (segment, boost)
        sampler = self._samplers.get(key)
        if sampler is None:
            gender, age = SEGMENTS[segment]
            cat_weights = segment_category_weights(gender, age)
            if boost:
                cat_weights[boost] *= 4.0
            pop_sum: dict[str, float] = defaultdict(float)
            for p in self.products:
                pop_sum[p.category] += p.popularity
            weights = [cat_weights.get(p.category, 0.01) * p.popularity / pop_sum[p.category] for p in self.products]
            sampler = _Sampler(self.products, weights)
            self._samplers[key] = sampler
        return sampler

    def _promo_sampler(self, ts: datetime) -> _Sampler | None:
        bucket = int(ts.timestamp()) // 3600
        if bucket not in self._promo_cache:
            probe = datetime.fromtimestamp(bucket * 3600 + 1800, self.cfg.tz)
            items, weights = [], []
            for p in self.products:
                pct = self.demand.active_discount_pct(p.product_id, probe)
                if pct:
                    items.append(p)
                    weights.append(p.popularity * pct)
            if len(self._promo_cache) > 64:
                self._promo_cache.clear()
            self._promo_cache[bucket] = _Sampler(items, weights) if items else None
        return self._promo_cache[bucket]

    def _order(self, batch: Batch, ts: datetime, client_idx: int, boost: str | None, burst: bool = False) -> None:
        rnd = self.rng
        ts = ts.replace(microsecond=0)
        client_id = self.clients.ids[client_idx]
        sampler = self._product_sampler(self.clients.segments[client_idx], boost)
        promo = self._promo_sampler(ts)

        n_lines = 1 if burst else _pick_index(LINES_CUM, rnd) + 1
        chosen: list[Product] = []
        used: set[int] = set()
        for _ in range(n_lines):
            for _attempt in range(5):
                p = promo.pick(rnd) if promo and rnd.random() < PROMO_SHARE else sampler.pick(rnd)
                if p.product_id not in used:
                    used.add(p.product_id)
                    chosen.append(p)
                    break

        order_id = self.next_order_id
        self.next_order_id += 1
        lines = []
        gross_total = 0
        for p in chosen:
            qty = _pick_index(QTY_CUM[: p.max_qty], rnd) + 1
            price = p.base_price_kop
            if rnd.random() < self.anomaly_prob:  # количество ≤ 0 или аномально большое
                qty = rnd.choice((0, -1, -2)) if rnd.random() < 0.4 else rnd.randint(60, 500)
                batch.anomalies["количество"] += 1
            if rnd.random() < self.anomaly_prob:  # цена сильно отличается от базовой
                price = max(100, round(price * rnd.choice((0.01, 0.1, 10, 25))))
                batch.anomalies["цена"] += 1
            pct = self.demand.active_discount_pct(p.product_id, ts)
            gross = qty * price
            discount = round(gross * pct / 100) if qty > 0 else 0
            line_amount = gross - discount
            if gross > 0 and rnd.random() < self.anomaly_prob:  # сумма позиции не сходится
                line_amount = gross if discount else round(gross * rnd.choice((0.1, 10)))
                batch.anomalies["сумма"] += 1
            gross_total += max(gross, 0)
            lines.append((p.product_id, qty, price, discount, line_amount))

        payment, status = self._payment_and_status(gross_total, rnd)
        for product_id, qty, price, discount, line_amount in lines:
            batch.items.append(
                (
                    self.next_item_id,
                    order_id,
                    ts,
                    product_id,
                    client_id,
                    payment,
                    qty,
                    kop(price),
                    kop(discount),
                    kop(line_amount),
                    status,
                )
            )
            self.next_item_id += 1
        batch.orders += 1
        if burst:
            batch.anomalies["бот"] += 1

    @staticmethod
    def _payment_and_status(gross_kop: int, rnd: random.Random) -> tuple[str, str]:
        rub = gross_kop / 100
        if rub >= 30000:
            weights = (40, 18, 32, 10)
        elif rub >= 5000:
            weights = (52, 26, 8, 14)
        else:
            weights = (55, 30, 0, 15)
        payment = rnd.choices((PAYMENT_CARD, PAYMENT_SBP, PAYMENT_INSTALLMENT, PAYMENT_ON_DELIVERY), weights)[0]
        r = rnd.random()
        if payment == PAYMENT_ON_DELIVERY:
            status = STATUS_AWAITING if r < 0.92 else STATUS_CANCELLED
        elif payment == PAYMENT_INSTALLMENT:  # банк отказывает чаще
            status = STATUS_PAID if r < 0.87 else STATUS_CANCELLED if r < 0.95 else STATUS_FAILED
        else:
            status = STATUS_PAID if r < 0.955 else STATUS_FAILED if r < 0.975 else STATUS_CANCELLED
        return payment, status
