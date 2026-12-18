"""Справочные данные магазина: каталог товаров и профили клиентов.

Каталог — это SKU (товар × цвет × размер), собранные из реальных типов товаров, брендов и моделей,
чтобы в топ-N на дашборде не было бессмыслицы вроде «Пылесос Apple».
Всё детерминировано от GEN_SEED: при одинаковом сиде получается одинаковый каталог.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

ELECTRONICS = "Электроника"
APPLIANCES = "Бытовая техника"
CLOTHES = "Одежда"
SHOES = "Обувь"
BEAUTY = "Красота и здоровье"
HOME = "Дом и кухня"
SPORT = "Спорт и отдых"
KIDS = "Детские товары"
BOOKS = "Книги"

CLOTHES_SIZES = ("XS", "S", "M", "L", "XL", "XXL")
SHOE_SIZES = tuple(str(s) for s in range(36, 46))
NO_SIZE = ("—",)


@dataclass(frozen=True)
class ProductType:
    category: str
    title: str
    weight: float  # доля типа в каталоге (сколько SKU)
    models: dict[str, list[tuple[str, int | None]]]  # бренд -> [(модель, цена или None)]
    price_range: tuple[int, int]  # для моделей без явной цены
    colors: tuple[str, ...] = ("—",)
    sizes: tuple[str, ...] = NO_SIZE
    size_markup: tuple[float, ...] | None = None  # множитель цены по размеру (память, объём)
    max_qty: int = 2  # сколько штук обычно берут в одной позиции
    name_template: str = "{title} {brand} {model}"


PRODUCT_TYPES: tuple[ProductType, ...] = (
    # ---------------- Электроника ----------------
    ProductType(
        ELECTRONICS,
        "Смартфон",
        5,
        {
            "Samsung": [("Galaxy A15", 14990), ("Galaxy A35", 27990), ("Galaxy A55", 36990), ("Galaxy S24", 74990)],
            "Xiaomi": [("Redmi 13", 12990), ("Redmi Note 13", 19990), ("POCO X6 Pro", 29990)],
            "Apple": [("iPhone 13", 54990), ("iPhone 15", 79990)],
            "HONOR": [("X8b", 18990), ("200 Lite", 24990)],
            "realme": [("C67", 13990), ("12 Pro", 29990)],
        },
        (12990, 79990),
        colors=("чёрный", "белый", "синий", "зелёный", "фиолетовый"),
        sizes=("128 ГБ", "256 ГБ"),
        size_markup=(1.0, 1.18),
        max_qty=1,
    ),
    ProductType(
        ELECTRONICS,
        "Наушники беспроводные",
        4,
        {
            "Apple": [("AirPods 3", 17990), ("AirPods Pro 2", 22990)],
            "Samsung": [("Galaxy Buds FE", 6990)],
            "Xiaomi": [("Redmi Buds 5", 2990)],
            "JBL": [("Tune 520BT", 4490), ("Wave Beam", 4990)],
            "Sony": [("WH-CH520", 5490)],
        },
        (2990, 22990),
        colors=("чёрный", "белый", "синий"),
        max_qty=2,
    ),
    ProductType(
        ELECTRONICS,
        "Ноутбук",
        2,
        {
            "Lenovo": [("IdeaPad Slim 3", 49990), ("ThinkPad E14", 79990)],
            "ASUS": [("Vivobook 15", 45990), ("TUF Gaming A15", 89990)],
            "HUAWEI": [("MateBook D 16", 64990)],
            "Apple": [("MacBook Air 13 M2", 99990)],
        },
        (45990, 99990),
        colors=("серый", "серебристый", "чёрный"),
        sizes=("8/512 ГБ", "16/512 ГБ", "16/1024 ГБ"),
        size_markup=(1.0, 1.15, 1.3),
        max_qty=1,
    ),
    ProductType(
        ELECTRONICS,
        "Умные часы",
        2,
        {
            "Apple": [("Watch SE", 24990)],
            "Samsung": [("Galaxy Watch 6", 19990)],
            "Xiaomi": [("Smart Band 8", 3490), ("Redmi Watch 4", 7990)],
            "HUAWEI": [("Watch Fit 3", 11990)],
        },
        (3490, 24990),
        colors=("чёрный", "серебристый", "розовый"),
        max_qty=1,
    ),
    ProductType(
        ELECTRONICS,
        "Внешний аккумулятор",
        2,
        {
            "Xiaomi": [("Power Bank 20000", 2490)],
            "Anker": [("PowerCore 10000", 2990)],
            "Baseus": [("Bipow 20000", 1990)],
        },
        (1990, 2990),
        colors=("чёрный", "белый"),
        max_qty=2,
    ),
    ProductType(
        ELECTRONICS,
        "Чехол для смартфона",
        3,
        {
            "Deppa": [("Air Case", 590)],
            "Spigen": [("Ultra Hybrid", 1490)],
            "Baseus": [("Simple Series", 690)],
        },
        (590, 1490),
        colors=("прозрачный", "чёрный", "синий", "розовый"),
        max_qty=3,
    ),
    # ---------------- Бытовая техника ----------------
    ProductType(
        APPLIANCES,
        "Робот-пылесос",
        2,
        {
            "Xiaomi": [("Robot Vacuum S10", 19990)],
            "Dreame": [("D10 Plus", 29990)],
            "Polaris": [("PVCR 3200", 15990)],
        },
        (15990, 29990),
        colors=("белый", "чёрный"),
        max_qty=1,
    ),
    ProductType(
        APPLIANCES,
        "Электрочайник",
        3,
        {
            "Tefal": [("Express", 2490)],
            "Redmond": [("RK-G178", 3490)],
            "Xiaomi": [("Electric Kettle 2", 2990)],
            "Polaris": [("PWK 1725", 1990)],
        },
        (1990, 3490),
        colors=("белый", "чёрный", "серебристый"),
        max_qty=2,
    ),
    ProductType(
        APPLIANCES,
        "Микроволновая печь",
        2,
        {
            "Samsung": [("MS23K3513", 11990)],
            "LG": [("MS2042DB", 9990)],
            "Midea": [("MM720", 7490)],
        },
        (7490, 11990),
        colors=("белый", "чёрный"),
        max_qty=1,
    ),
    ProductType(
        APPLIANCES,
        "Блендер",
        2,
        {
            "Philips": [("HR2041", 3990)],
            "Bosch": [("MMB6141", 8990)],
            "Redmond": [("RSB-M3401", 2990)],
        },
        (2990, 8990),
        colors=("белый", "чёрный"),
        max_qty=1,
    ),
    ProductType(
        APPLIANCES,
        "Утюг",
        2,
        {
            "Philips": [("DST 3020", 4490)],
            "Tefal": [("FV2867", 5990)],
            "Braun": [("TexStyle 7", 6990)],
        },
        (4490, 6990),
        colors=("белый", "синий", "фиолетовый"),
        max_qty=1,
    ),
    ProductType(
        APPLIANCES,
        "Фен",
        2,
        {
            "Dyson": [("Supersonic", 44990)],
            "Philips": [("BHD 360", 3490)],
            "Polaris": [("PHD 2077", 2490)],
        },
        (2490, 44990),
        colors=("чёрный", "розовый", "фиолетовый"),
        max_qty=1,
    ),
    # ---------------- Одежда ----------------
    ProductType(
        CLOTHES,
        "Футболка",
        5,
        {
            "Befree": [("базовая", None), ("оверсайз", None)],
            "Gloria Jeans": [("с принтом", None), ("базовая", None)],
            "O'STIN": [("поло", None)],
            "Uniqlo": [("U Crew", None)],
        },
        (690, 2990),
        colors=("белый", "чёрный", "серый", "бежевый", "синий", "зелёный"),
        sizes=CLOTHES_SIZES,
        max_qty=3,
    ),
    ProductType(
        CLOTHES,
        "Джинсы",
        3,
        {
            "Gloria Jeans": [("прямые", None), ("скинни", None)],
            "Levi's": [("501 Original", 8990), ("511 Slim", 8490)],
            "O'STIN": [("мом", None)],
            "Befree": [("широкие", None)],
        },
        (1990, 4990),
        colors=("синий", "голубой", "чёрный"),
        sizes=tuple(f"W{w}" for w in range(26, 37, 2)),
        max_qty=2,
    ),
    ProductType(
        CLOTHES,
        "Худи",
        3,
        {
            "Befree": [("оверсайз", None)],
            "Demix": [("спортивное", None)],
            "Nike": [("Club Fleece", 6990)],
            "Gloria Jeans": [("на молнии", None)],
        },
        (1990, 4490),
        colors=("чёрный", "серый", "бежевый", "зелёный"),
        sizes=CLOTHES_SIZES,
        max_qty=2,
    ),
    ProductType(
        CLOTHES,
        "Куртка зимняя",
        2,
        {
            "Outventure": [("пуховик", 12990)],
            "Columbia": [("Puffect", 19990)],
            "Finn Flare": [("удлинённая", 16990)],
        },
        (12990, 19990),
        colors=("чёрный", "синий", "бежевый", "хаки"),
        sizes=CLOTHES_SIZES,
        max_qty=1,
    ),
    ProductType(
        CLOTHES,
        "Платье",
        2,
        {
            "Love Republic": [("миди", None), ("мини", None)],
            "ZARINA": [("трикотажное", None)],
            "Befree": [("рубашка", None)],
        },
        (1990, 5990),
        colors=("чёрный", "бежевый", "красный", "синий", "зелёный"),
        sizes=("40", "42", "44", "46", "48"),
        max_qty=2,
    ),
    ProductType(
        CLOTHES,
        "Носки, 5 пар",
        2,
        {"Conte": [("хлопковые", 590)], "Demix": [("спортивные", 690)]},
        (590, 690),
        colors=("белый", "чёрный", "серый", "микс"),
        sizes=("23-25", "25-27", "27-29"),
        max_qty=4,
    ),
    # ---------------- Обувь ----------------
    ProductType(
        SHOES,
        "Кроссовки",
        5,
        {
            "Nike": [("Air Max 90", 12990), ("Revolution 7", 5990)],
            "adidas": [("Runfalcon 3.0", 5490), ("Superstar", 9990)],
            "PUMA": [("Smash v2", 4990)],
            "New Balance": [("574", 10990)],
        },
        (4990, 12990),
        colors=("белый", "чёрный", "серый", "синий"),
        sizes=SHOE_SIZES,
        max_qty=1,
    ),
    ProductType(
        SHOES,
        "Ботинки зимние",
        3,
        {
            "ECCO": [("Track 25", 16990)],
            "Rieker": [("на меху", 7990)],
            "Timberland": [("6-Inch Premium", 21990)],
            "Ralf Ringer": [("Arctic", 8990)],
        },
        (7990, 21990),
        colors=("чёрный", "коричневый"),
        sizes=SHOE_SIZES,
        max_qty=1,
    ),
    ProductType(
        SHOES,
        "Кеды",
        2,
        {
            "Converse": [("Chuck Taylor All Star", 6990)],
            "Vans": [("Old Skool", 7490)],
            "Demix": [("Canvas", 2490)],
        },
        (2490, 7490),
        colors=("белый", "чёрный", "красный"),
        sizes=SHOE_SIZES,
        max_qty=1,
    ),
    # ---------------- Красота и здоровье ----------------
    ProductType(
        BEAUTY,
        "Шампунь",
        4,
        {
            "Head & Shoulders": [("Основной уход", 449)],
            "Pantene": [("Aqua Light", 399)],
            "L'Oréal Paris": [("Elseve", 449)],
            "Clear": [("Ultimate Control", 429)],
        },
        (399, 449),
        sizes=("250 мл", "400 мл"),
        size_markup=(1.0, 1.4),
        max_qty=4,
    ),
    ProductType(
        BEAUTY,
        "Крем для лица",
        3,
        {
            "Nivea": [("Care", 499)],
            "Garnier": [("Гиалуроновый алоэ", 549)],
            "La Roche-Posay": [("Effaclar Duo+", 1990)],
            "CeraVe": [("увлажняющий", 1590)],
        },
        (499, 1990),
        sizes=("50 мл",),
        max_qty=3,
    ),
    ProductType(
        BEAUTY,
        "Зубная щётка электрическая",
        2,
        {
            "Oral-B": [("Vitality Pro", 3290), ("Pro 3", 6990)],
            "Philips": [("Sonicare 3100", 5990)],
        },
        (3290, 6990),
        colors=("белый", "чёрный", "розовый"),
        max_qty=2,
    ),
    ProductType(
        BEAUTY,
        "Туалетная вода",
        2,
        {
            "Hugo Boss": [("Bottled", 8990)],
            "Lacoste": [("L.12.12 Blanc", 6990)],
            "Davidoff": [("Cool Water", 4490)],
            "Lanvin": [("Éclat d'Arpège", 5990)],
        },
        (4490, 8990),
        sizes=("50 мл", "100 мл"),
        size_markup=(1.0, 1.45),
        max_qty=1,
    ),
    ProductType(
        BEAUTY,
        "Тушь для ресниц",
        2,
        {
            "Maybelline": [("Lash Sensational", 749)],
            "Vivienne Sabo": [("Cabaret", 349)],
            "L'Oréal Paris": [("Paradise Extatic", 899)],
        },
        (349, 899),
        colors=("чёрный", "коричневый"),
        max_qty=3,
    ),
    ProductType(
        BEAUTY,
        "Витамины",
        2,
        {
            "Эвалар": [("Витамин D3 2000 МЕ", 390)],
            "Solgar": [("Омега-3", 1990)],
            "Фармстандарт": [("Компливит", 290)],
        },
        (290, 1990),
        sizes=("60 капсул", "120 капсул"),
        size_markup=(1.0, 1.7),
        max_qty=4,
    ),
    # ---------------- Дом и кухня ----------------
    ProductType(
        HOME,
        "Сковорода",
        3,
        {
            "Tefal": [("Ingenio", 2990), ("Daily Cook", 1990)],
            "Rondell": [("Delice", 1790)],
            "Kukmara": [("литая", 1490)],
        },
        (1490, 2990),
        sizes=("24 см", "26 см", "28 см"),
        size_markup=(0.9, 1.0, 1.12),
        max_qty=2,
    ),
    ProductType(
        HOME,
        "Постельное бельё",
        3,
        {
            "Cleanelly": [("сатин", 4490)],
            "Togas": [("Леон", 8990)],
            "Ивановский текстиль": [("бязь", 1990)],
        },
        (1990, 8990),
        colors=("белый", "бежевый", "серый", "голубой"),
        sizes=("1,5-спальное", "2-спальное", "евро"),
        size_markup=(0.85, 1.0, 1.15),
        max_qty=2,
    ),
    ProductType(
        HOME,
        "Полотенце махровое",
        2,
        {"Cleanelly": [("70×140", 990)], "Mona Liza": [("банное", 790)]},
        (790, 990),
        colors=("белый", "бежевый", "серый", "голубой", "розовый"),
        max_qty=4,
    ),
    ProductType(
        HOME,
        "Набор контейнеров",
        2,
        {"Lock&Lock": [("5 шт.", 1490)], "Idea": [("3 шт.", 590)]},
        (590, 1490),
        max_qty=3,
    ),
    ProductType(
        HOME,
        "Подушка",
        2,
        {"Askona": [("Classic", 2490)], "Sleep Professor": [("Memory", 3990)]},
        (2490, 3990),
        sizes=("50×70", "70×70"),
        size_markup=(1.0, 1.15),
        max_qty=2,
    ),
    # ---------------- Спорт и отдых ----------------
    ProductType(
        SPORT,
        "Коврик для йоги",
        2,
        {"Demix": [("6 мм", 1490)], "Torneo": [("TPE 8 мм", 1990)], "Starfit": [("FM-101", 990)]},
        (990, 1990),
        colors=("фиолетовый", "синий", "чёрный", "зелёный"),
        max_qty=2,
    ),
    ProductType(
        SPORT,
        "Гантели разборные",
        2,
        {"Torneo": [("2×10 кг", 4990)], "Starfit": [("2×5 кг", 2990)]},
        (2990, 4990),
        max_qty=2,
    ),
    ProductType(
        SPORT,
        "Велосипед",
        1,
        {
            "Stern": [("Energy 1.0", 24990)],
            "Stels": [("Navigator 500", 18990)],
            "Forward": [("Apache", 21990)],
        },
        (18990, 24990),
        colors=("чёрный", "синий", "красный"),
        sizes=('26"', '27,5"', '29"'),
        size_markup=(1.0, 1.06, 1.12),
        max_qty=1,
    ),
    ProductType(
        SPORT,
        "Термос",
        2,
        {"Arctica": [("106-750", 1990)], "Stanley": [("Classic 1 л", 5990)], "Biostal": [("NB-500", 1290)]},
        (1290, 5990),
        colors=("зелёный", "чёрный", "серебристый"),
        max_qty=2,
    ),
    ProductType(
        SPORT,
        "Палатка",
        1,
        {"Outventure": [("Dalen 3", 9990)], "Tramp": [("Lite Camp 2", 6990)]},
        (6990, 9990),
        colors=("зелёный", "синий"),
        max_qty=1,
    ),
    # ---------------- Детские товары ----------------
    ProductType(
        KIDS,
        "Конструктор",
        3,
        {"LEGO": [("Classic", 3490), ("City", 5990), ("Technic", 8990)], "Banbao": [("Полиция", 1990)]},
        (1990, 8990),
        max_qty=2,
    ),
    ProductType(
        KIDS,
        "Подгузники",
        4,
        {"Pampers": [("Premium Care", 1490)], "Huggies": [("Elite Soft", 1390)], "Merries": [("M", 1690)]},
        (1390, 1690),
        sizes=("2 (4–8 кг)", "3 (6–11 кг)", "4 (9–14 кг)", "5 (11–16 кг)"),
        max_qty=4,
    ),
    ProductType(
        KIDS,
        "Кукла",
        2,
        {"Barbie": [("Dreamtopia", 1990)], "Baby Born": [("интерактивная", 5990)]},
        (1990, 5990),
        max_qty=2,
    ),
    ProductType(
        KIDS,
        "Мягкая игрушка",
        2,
        {"Budi Basa": [("Зайка Ми", 1490)], "Orange Toys": [("Медведь", 990)]},
        (990, 1490),
        colors=("белый", "бежевый", "розовый"),
        max_qty=3,
    ),
    ProductType(
        KIDS,
        "Детская коляска",
        1,
        {"Happy Baby": [("Ultima V3", 21990)], "Tutis": [("Mimi", 39990)]},
        (21990, 39990),
        colors=("серый", "бежевый", "графит"),
        max_qty=1,
    ),
    # ---------------- Книги (бренд = издательство, размер = обложка) ----------------
    ProductType(
        BOOKS,
        "Книга",
        3,
        {
            "АСТ": [("«Мастер и Маргарита»", 590), ("«1984»", 490)],
            "Азбука": [("«Преступление и наказание»", 390), ("«Три товарища»", 590)],
            "Эксмо": [("«Война и мир»", 890)],
        },
        (390, 890),
        sizes=("твёрдая обложка", "мягкая обложка"),
        size_markup=(1.0, 0.7),
        max_qty=3,
        name_template="{title} {model}",
    ),
    ProductType(
        BOOKS,
        "Книга",
        2,
        {
            "Питер": [("«Грокаем алгоритмы»", 1490), ("«Чистый код»", 1690)],
            "АСТ": [("«Думай медленно… решай быстро»", 990)],
        },
        (990, 1690),
        sizes=("твёрдая обложка", "мягкая обложка"),
        size_markup=(1.0, 0.75),
        max_qty=2,
        name_template="{title} {model}",
    ),
)

CATEGORIES = (ELECTRONICS, APPLIANCES, CLOTHES, SHOES, BEAUTY, HOME, SPORT, KIDS, BOOKS)

# Базовая доля категории в спросе (по позициям заказов)
CATEGORY_DEMAND = {
    ELECTRONICS: 0.12,
    APPLIANCES: 0.07,
    CLOTHES: 0.17,
    SHOES: 0.09,
    BEAUTY: 0.17,
    HOME: 0.12,
    SPORT: 0.06,
    KIDS: 0.13,
    BOOKS: 0.07,
}

# Клиенты: магазин дальневосточный, поэтому и клиенты в основном с Дальнего Востока
CITIES = (
    ("Владивосток", 30),
    ("Хабаровск", 18),
    ("Благовещенск", 8),
    ("Южно-Сахалинск", 7),
    ("Уссурийск", 6),
    ("Якутск", 6),
    ("Комсомольск-на-Амуре", 5),
    ("Петропавловск-Камчатский", 5),
    ("Находка", 4),
    ("Чита", 4),
    ("Артём", 3),
    ("Биробиджан", 2),
    ("Магадан", 2),
)
AGE_GROUPS = (("18-24", 16), ("25-34", 31), ("35-44", 26), ("45-54", 15), ("55+", 12))
GENDERS = (("Ж", 54), ("М", 46))

# Как пол и возраст смещают интерес к категориям (множители к CATEGORY_DEMAND)
GENDER_AFFINITY = {
    "Ж": {BEAUTY: 1.6, CLOTHES: 1.2, KIDS: 1.25, HOME: 1.15, ELECTRONICS: 0.75, SPORT: 0.8},
    "М": {BEAUTY: 0.45, ELECTRONICS: 1.4, SPORT: 1.35, APPLIANCES: 1.05, CLOTHES: 0.8, KIDS: 0.75},
}
AGE_AFFINITY = {
    "18-24": {ELECTRONICS: 1.3, CLOTHES: 1.3, SHOES: 1.2, KIDS: 0.3, HOME: 0.6, APPLIANCES: 0.6},
    "25-34": {KIDS: 1.6, ELECTRONICS: 1.1},
    "35-44": {KIDS: 1.3, HOME: 1.25, APPLIANCES: 1.2},
    "45-54": {HOME: 1.3, APPLIANCES: 1.25, KIDS: 0.6, CLOTHES: 0.9},
    "55+": {HOME: 1.35, BOOKS: 1.5, ELECTRONICS: 0.7, KIDS: 0.5, SPORT: 0.6, CLOTHES: 0.8},
}

PAYMENT_CARD = "Банковская карта"
PAYMENT_SBP = "СБП"
PAYMENT_INSTALLMENT = "Рассрочка"
PAYMENT_ON_DELIVERY = "При получении"

STATUS_PAID = "Оплачен"
STATUS_AWAITING = "Ожидает оплаты"
STATUS_CANCELLED = "Отменён"
STATUS_FAILED = "Ошибка оплаты"


@dataclass
class Product:
    product_id: int
    name: str
    category: str
    brand: str
    base_price_kop: int  # цена в копейках: деньги считаем в целых числах
    color: str
    size: str
    max_qty: int
    popularity: float = field(default=1.0)


def _pretty_price(rub: float) -> int:
    """Округление до «магазинных» цен: 12 990, 1 490, 499."""
    if rub >= 10000:
        return max(round(rub / 1000) * 1000 - 10, 990)
    if rub >= 1000:
        return max(round(rub / 100) * 100 - 10, 590)
    return max(round(rub / 10) * 10 - 1, 49)


def product_popularity(seed: int, product_id: int, price_kop: int) -> float:
    """Популярность SKU: случайный разброс + дешёвое покупают чаще. Детерминирована от id."""
    rnd = random.Random(f"{seed}:popularity:{product_id}")
    return rnd.lognormvariate(0.0, 0.7) * (price_kop / 100) ** -0.35


def generate_catalog(n_products: int, seed: int) -> list[Product]:
    rng = random.Random(f"{seed}:catalog")
    total_weight = sum(t.weight for t in PRODUCT_TYPES)
    products: list[Product] = []
    pid = 1
    for ptype in PRODUCT_TYPES:
        # все уникальные SKU типа (модель × цвет × размер), из них берём нужное количество
        combos = [
            (brand, model, price, color, size_idx)
            for brand, models in ptype.models.items()
            for model, price in models
            for color in ptype.colors
            for size_idx in range(len(ptype.sizes))
        ]
        rng.shuffle(combos)
        count = min(len(combos), max(2, round(n_products * ptype.weight / total_weight)))
        for brand, model, price, color, size_idx in combos[:count]:
            markup = ptype.size_markup[size_idx] if ptype.size_markup else 1.0
            if price is None:
                lo, hi = ptype.price_range
                # модель без явной цены получает свою цену детерминированно (одну для всех цветов)
                model_rng = random.Random(f"{seed}:price:{ptype.title}:{brand}:{model}")
                price_rub = _pretty_price(math.exp(model_rng.uniform(math.log(lo), math.log(hi))) * markup)
            elif markup != 1.0:
                price_rub = _pretty_price(price * markup)
            else:
                price_rub = price
            products.append(
                Product(
                    product_id=pid,
                    name=ptype.name_template.format(title=ptype.title, brand=brand, model=model),
                    category=ptype.category,
                    brand=brand,
                    base_price_kop=price_rub * 100,
                    color=color,
                    size=ptype.sizes[size_idx],
                    max_qty=ptype.max_qty,
                    popularity=product_popularity(seed, pid, price_rub * 100),
                )
            )
            pid += 1
    return products


def max_qty_for(name: str) -> int:
    """Типичное количество в позиции для товара, загруженного из ClickHouse (по типу в названии)."""
    for ptype in PRODUCT_TYPES:
        if name.startswith(ptype.title):
            return ptype.max_qty
    return 2


def _weighted(rnd: random.Random, options: tuple[tuple[str, int], ...]) -> str:
    values, weights = zip(*options, strict=True)
    return rnd.choices(values, weights=weights)[0]


def client_profile(seed: int, client_id: int) -> tuple[str, str, str]:
    """Пол, возрастная группа и город клиента. Детерминированы от id."""
    rnd = random.Random(f"{seed}:client:{client_id}")
    return _weighted(rnd, GENDERS), _weighted(rnd, AGE_GROUPS), _weighted(rnd, CITIES)


def client_activity(seed: int, client_id: int) -> float:
    """Насколько часто клиент покупает: тяжёлый хвост (немного постоянных покупателей)."""
    return random.Random(f"{seed}:activity:{client_id}").lognormvariate(0.0, 1.1)


def segment_category_weights(gender: str, age_group: str) -> dict[str, float]:
    weights = {}
    for cat in CATEGORIES:
        w = CATEGORY_DEMAND[cat]
        w *= GENDER_AFFINITY.get(gender, {}).get(cat, 1.0)
        w *= AGE_AFFINITY.get(age_group, {}).get(cat, 1.0)
        weights[cat] = w
    return weights
