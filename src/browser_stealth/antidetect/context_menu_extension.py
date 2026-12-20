"""Нативный пункт контекстного меню Chrome через MV3-расширение."""

from __future__ import annotations

from pathlib import Path

NATIVE_COPY_MENU_ID = "bs-copy-to-system"
NATIVE_COPY_MENU_TITLE = "Копировать в системный буфер"


def get_context_menu_extension_dir() -> Path:
    """Возвращает путь к каталогу unpacked-расширения нативного меню ПКМ.

    Returns:
        Путь к каталогу с manifest.json и background.js.
    """
    return Path(__file__).resolve().parent / "extension" / "context_menu_copy"


def get_context_menu_launch_args(extension_dir: str | Path | None = None) -> list[str]:
    """Возвращает аргументы запуска Chromium для загрузки расширения нативного меню.

    Расширение работает только в persistent-профиле (user_data_dir), поэтому
    аргументы нужно передавать при запуске браузера до создания контекста.

    Args:
        extension_dir: Необязательный путь к каталогу расширения.

    Returns:
        Аргументы командной строки ``--disable-extensions-except`` и ``--load-extension``.
    """
    path = (
        Path(extension_dir).resolve()
        if extension_dir is not None
        else get_context_menu_extension_dir()
    )
    return [
        f"--disable-extensions-except={path}",
        f"--load-extension={path}",
    ]


__all__ = [
    "NATIVE_COPY_MENU_ID",
    "NATIVE_COPY_MENU_TITLE",
    "get_context_menu_extension_dir",
    "get_context_menu_launch_args",
]
