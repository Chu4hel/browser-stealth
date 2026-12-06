"""Полуавтоматический скрипт актуализации версий Chrome Stable из Chromium Dash API."""

from __future__ import annotations

import argparse
import json
import re
import urllib.request
from pathlib import Path

from browser_stealth.fs import atomic_write

CHROMIUMDASH_URL = (
    "https://chromiumdash.appspot.com/fetch_releases?channel=Stable&platform=Windows&num=5"
)
TARGET_FILE = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "browser_stealth"
    / "fingerprint"
    / "_chrome_versions.py"
)


def fetch_latest_chrome_release(
    url: str = CHROMIUMDASH_URL,
    timeout: float = 10.0,
) -> tuple[int, str]:
    """Загружает актуальную Stable-версию Chrome из Chromium Dash API.

    Args:
        url: URL эндпоинта Chromium Dash.
        timeout: Таймаут HTTP-запроса в секундах.

    Returns:
        Кортеж `(major_version, full_version)`.

    Raises:
        RuntimeError: Если ответ пустой или не содержит валидной версии Chrome.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "browser-stealth-updater/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    if not isinstance(payload, list) or not payload:
        raise RuntimeError(f"Неожиданный формат ответа Chromium Dash: {payload!r}")

    versions: list[tuple[tuple[int, ...], str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        ver = str(item.get("version") or "").strip()
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ver):
            parsed = tuple(int(part) for part in ver.split("."))
            versions.append((parsed, ver))

    if not versions:
        raise RuntimeError("В ответе Chromium Dash не найдено валидных версий Chrome.")

    versions.sort(reverse=True)
    best_tuple, best_full = versions[0]
    return best_tuple[0], best_full


def render_chrome_versions_module(major: int, full_version: str, window: int = 4) -> str:
    """Формирует содержимое модуля `_chrome_versions.py`.

    Args:
        major: Актуальная мажорная версия Chrome Stable.
        full_version: Полная версия Chrome (например, '158.0.8127.107').
        window: Ширина диапазона поддерживаемых мажорных версий.

    Returns:
        Исходный код модуля констант версий Chrome.
    """
    min_major = max(1, major - max(0, window))
    return (
        '"""Централизованные константы актуальных версий Chrome/Chromium для генераторов отпечатков."""\n\n'
        "from __future__ import annotations\n\n"
        "import re\n\n"
        f"DEFAULT_CHROME_MAJOR: int = {major}\n"
        '"""Актуальная мажорная версия Chrome Stable (обновляется scripts/update_chrome_versions.py)."""\n\n'
        f"DEFAULT_CHROME_MIN_MAJOR: int = {min_major}\n"
        '"""Нижняя граница поддерживаемого диапазона мажорных версий Chrome."""\n\n'
        f"DEFAULT_CHROME_MAX_MAJOR: int = {major}\n"
        '"""Верхняя граница поддерживаемого диапазона мажорных версий Chrome."""\n\n'
        'DEFAULT_CHROME_VERSION: str = f"{DEFAULT_CHROME_MAJOR}.0.0.0"\n'
        f'DEFAULT_CHROME_FULL_VERSION: str = "{full_version}"\n\n\n'
        "def replace_chrome_version(user_agent: str, chrome_version: str = DEFAULT_CHROME_VERSION) -> str:\n"
        '    """Заменяет версию Chrome в строке User-Agent на указанную.\n\n'
        "    Args:\n"
        "        user_agent: Исходная строка User-Agent.\n"
        "        chrome_version: Целевая версия Chrome (например, '158.0.0.0' или '158.0.8127.107').\n\n"
        "    Returns:\n"
        "        Обновленная строка User-Agent.\n"
        '    """\n'
        '    return re.sub(r"Chrome/\\d+(?:\\.\\d+)*", f"Chrome/{chrome_version}", user_agent)\n'
    )


def main() -> None:
    """Точка входа CLI-скрипта обновления версий Chrome."""
    parser = argparse.ArgumentParser(
        description="Обновление актуальных версий Chrome в browser-stealth"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Показать найденную версию без записи файла"
    )
    parser.add_argument(
        "--window", type=int, default=4, help="Ширина диапазона мажорных версий (по умолчанию 4)"
    )
    args = parser.parse_args()

    major, full_version = fetch_latest_chrome_release()
    content = render_chrome_versions_module(
        major=major, full_version=full_version, window=args.window
    )

    print(f"Latest Chrome Stable: major={major}, full={full_version}")
    if args.dry_run:
        print(f"[dry-run] Target file: {TARGET_FILE}")
        return

    atomic_write(TARGET_FILE, content, encoding="utf-8")
    print(f"Updated {TARGET_FILE}")


if __name__ == "__main__":
    main()
