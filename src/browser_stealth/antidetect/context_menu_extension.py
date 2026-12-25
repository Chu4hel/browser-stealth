"""Нативный пункт контекстного меню Chrome через MV3-расширение."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

NATIVE_COPY_MENU_ID = "bs-copy-to-system"
NATIVE_COPY_MENU_TITLE = "Копировать в системный буфер"


def get_context_menu_extension_dir() -> Path:
    """Возвращает путь к каталогу unpacked-расширения нативного меню ПКМ.

    Returns:
        Путь к каталогу с manifest.json и background.js.
    """
    return Path(__file__).resolve().parent / "extension" / "context_menu_copy"


def merge_extension_launch_args(
    args: Sequence[str],
    *extension_dirs: str | Path,
) -> list[str]:
    """Объединяет существующие аргументы расширений Chromium с новыми каталогами.

    Args:
        args: Существующие аргументы запуска (например, от ChromeProxyExtension).
        *extension_dirs: Каталоги расширений, которые нужно добавить.

    Returns:
        Список аргументов, где ``--load-extension`` и ``--disable-extensions-except``
        содержат объединённый список каталогов без потери уже подключённых расширений.
    """
    dirs: list[str] = []
    prefixes = ("--load-extension=", "--disable-extensions-except=")
    for arg in args:
        for prefix in prefixes:
            if arg.startswith(prefix):
                for item in arg[len(prefix) :].split(","):
                    if item and item not in dirs:
                        dirs.append(item)
    for directory in extension_dirs:
        resolved = str(Path(directory).resolve())
        if resolved not in dirs:
            dirs.append(resolved)
    remaining = [arg for arg in args if not arg.startswith(prefixes)]
    if not dirs:
        return list(args)
    joined = ",".join(dirs)
    return [
        *remaining,
        f"--disable-extensions-except={joined}",
        f"--load-extension={joined}",
    ]


def get_context_menu_launch_args(
    extension_dir: str | Path | None = None,
    *,
    existing_args: Sequence[str] | None = None,
) -> list[str]:
    """Возвращает аргументы запуска Chromium для загрузки расширения нативного меню.

    Расширение работает только в persistent-профиле (user_data_dir), поэтому
    аргументы нужно передавать при запуске браузера до создания контекста.
    Если в запуске уже используются другие расширения (например, прокси), передайте
    их аргументы в ``existing_args``, чтобы не потерять их при подключении меню.

    Args:
        extension_dir: Необязательный путь к каталогу расширения.
        existing_args: Существующие аргументы запуска с расширениями.

    Returns:
        Аргументы командной строки ``--disable-extensions-except`` и ``--load-extension``.
    """
    path = (
        Path(extension_dir).resolve()
        if extension_dir is not None
        else get_context_menu_extension_dir()
    )
    if existing_args:
        return merge_extension_launch_args(existing_args, path)
    return [
        f"--disable-extensions-except={path}",
        f"--load-extension={path}",
    ]


__all__ = [
    "NATIVE_COPY_MENU_ID",
    "NATIVE_COPY_MENU_TITLE",
    "get_context_menu_extension_dir",
    "get_context_menu_launch_args",
    "merge_extension_launch_args",
]
