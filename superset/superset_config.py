"""Конфигурация Superset. Все секреты и адреса — из переменных окружения (.env)."""

import os


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"Не задана переменная окружения {name}")
    return value


SECRET_KEY = _env("SUPERSET_SECRET_KEY")

# Метаданные Superset (дашборды, графики, пользователи) — отдельный Postgres
SQLALCHEMY_DATABASE_URI = (
    "postgresql+psycopg2://"
    f"{_env('SUPERSET_DB_USER')}:{_env('SUPERSET_DB_PASSWORD')}"
    f"@{_env('SUPERSET_DB_HOST', 'superset-db')}:{_env('SUPERSET_DB_PORT', '5432')}"
    f"/{_env('SUPERSET_DB_NAME')}"
)

# Кэш — отдельный Redis. Результаты запросов кэшируются ненадолго (10 с),
# чтобы дашборд с автообновлением показывал свежие данные из потока.
REDIS_HOST = _env("REDIS_HOST", "superset-redis")
REDIS_PORT = _env("REDIS_PORT", "6379")


def _redis_cache(db: int, prefix: str, timeout: int) -> dict:
    return {
        "CACHE_TYPE": "RedisCache",
        "CACHE_DEFAULT_TIMEOUT": timeout,
        "CACHE_KEY_PREFIX": prefix,
        "CACHE_REDIS_HOST": REDIS_HOST,
        "CACHE_REDIS_PORT": REDIS_PORT,
        "CACHE_REDIS_DB": db,
    }


CACHE_CONFIG = _redis_cache(0, "superset_meta_", 300)
DATA_CACHE_CONFIG = _redis_cache(1, "superset_data_", 10)
FILTER_STATE_CACHE_CONFIG = _redis_cache(2, "superset_filter_", 86400)
EXPLORE_FORM_DATA_CACHE_CONFIG = _redis_cache(3, "superset_explore_", 86400)
RATELIMIT_STORAGE_URI = f"redis://{REDIS_HOST}:{REDIS_PORT}/4"

FEATURE_FLAGS = {
    "DASHBOARD_NATIVE_FILTERS": True,
    "DASHBOARD_CROSS_FILTERS": True,
    "ALERT_REPORTS": False,
}

# Учебный стенд в локальной сети, без HTTPS
TALISMAN_ENABLED = False
WTF_CSRF_ENABLED = True
SESSION_COOKIE_SECURE = False

ROW_LIMIT = 50000
SUPERSET_WEBSERVER_TIMEOUT = 120
SQLLAB_TIMEOUT = 120

# Русская локаль чисел и дат на графиках: «1 234 567,89», «5 декабря», «пн»
D3_FORMAT = {"decimal": ",", "thousands": " ", "grouping": [3], "currency": ["", " ₽"]}
D3_TIME_FORMAT = {
    "dateTime": "%A, %e %B %Y г. %X",
    "date": "%d.%m.%Y",
    "time": "%H:%M:%S",
    "periods": ["AM", "PM"],
    "days": ["воскресенье", "понедельник", "вторник", "среда", "четверг", "пятница", "суббота"],
    "shortDays": ["вс", "пн", "вт", "ср", "чт", "пт", "сб"],
    "months": [
        "января",
        "февраля",
        "марта",
        "апреля",
        "мая",
        "июня",
        "июля",
        "августа",
        "сентября",
        "октября",
        "ноября",
        "декабря",
    ],
    "shortMonths": ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"],
}

# Интерфейс на английском (полного русского перевода в образе нет), подписи графиков — на русском
BABEL_DEFAULT_LOCALE = "en"
LANGUAGES = {"en": {"flag": "us", "name": "English"}}
