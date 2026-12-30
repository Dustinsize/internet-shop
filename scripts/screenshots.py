"""Скриншоты дашборда Superset для README.

Запускается в контейнере Playwright, который делит сетевое пространство с контейнером Superset,
поэтому Superset доступен как http://localhost:8088. Логин и пароль берутся из .env:

    docker run --rm --network container:$(docker compose ps -q superset) --env-file .env \
        -v "$PWD:/work" -w /work mcr.microsoft.com/playwright/python:v1.65.3-noble \
        python scripts/screenshots.py docs/img
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

BASE = os.environ.get("SCREENSHOT_BASE_URL", "http://localhost:8088")
SLUG = "shop-realtime"
FILTER_VALUE = "Электроника"
CLIP_TOP = {"x": 0, "y": 0, "width": 1600, "height": 1000}


def main(out_dir: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    user = os.environ["SUPERSET_ADMIN_USER"]
    password = os.environ["SUPERSET_ADMIN_PASSWORD"]

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1600, "height": 1000}, locale="ru-RU")

        page.goto(f"{BASE}/login/")
        page.locator("input[type=password]").wait_for(timeout=60_000)
        page.locator("input:not([type=password]):not([type=hidden])").first.fill(user)
        page.locator("input[type=password]").fill(password)
        page.keyboard.press("Enter")
        page.wait_for_url(lambda url: "/login" not in url, timeout=60_000)

        page.goto(f"{BASE}/superset/dashboard/{SLUG}/")
        page.wait_for_load_state("networkidle", timeout=120_000)
        page.wait_for_timeout(8_000)  # анимации ECharts и догрузка графиков
        errors = page.locator(".ant-alert-error, [data-test=chart-error]").count()
        print(f"Ошибок на дашборде: {errors}")
        page.screenshot(path=str(out / "superset_dashboard.png"), full_page=True)
        print(f"Сохранено: {out}/superset_dashboard.png")

        # Тот же дашборд с фильтром «Категория = Электроника»: показывает, что фильтр работает
        try:
            label = page.get_by_text("Категория", exact=True).first
            label.locator("xpath=following::div[contains(@class, 'ant-select')][1]").click()
            page.locator(".ant-select-item-option", has_text=FILTER_VALUE).first.click()
            page.keyboard.press("Escape")
            page.get_by_role("button", name="Apply filters").click()
            page.wait_for_load_state("networkidle", timeout=120_000)
            page.wait_for_timeout(8_000)
            page.screenshot(path=str(out / "superset_dashboard_filtered.png"), clip=CLIP_TOP)
            print(f"Сохранено: {out}/superset_dashboard_filtered.png (фильтр «{FILTER_VALUE}»)")
        except PlaywrightError as exc:  # скриншот с фильтром — необязательная часть
            print(f"Не удалось применить фильтр: {exc}")
        browser.close()


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "docs/img")
