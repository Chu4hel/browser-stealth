"""Адаптеры и фабрики конфигурации прокси для Playwright, Selenium и nodriver."""

import inspect
from collections.abc import AsyncGenerator, Awaitable, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Literal

from browser_stealth.proxy.extension import ChromeProxyExtension
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.proxy.parser import parse_proxy
from browser_stealth.proxy.tunnel import AsyncProxyTunnel


def get_playwright_proxy(
    proxy: ProxyConfig | str | dict[str, object],
) -> dict[str, str]:
    """Формирует словарь параметров прокси для передачи в Playwright BrowserType.launch.

    Args:
        proxy: Конфигурация прокси (ProxyConfig, строка или dict).

    Returns:
        Словарь с параметрами server, username, password для Playwright.
    """
    cfg = parse_proxy(proxy)
    return cfg.to_playwright()


def get_selenium_proxy(
    proxy: ProxyConfig | str | dict[str, object],
    options: object | None = None,
) -> dict[str, str] | None:
    """Формирует параметры прокси для Selenium или добавляет их в переданный объект Options.

    Args:
        proxy: Конфигурация прокси (ProxyConfig, строка или dict).
        options: Опциональный экземпляр webdriver Options (например, ChromeOptions).

    Returns:
        Словарь capabilities прокси, если options не передан, иначе None.
    """
    cfg = parse_proxy(proxy)
    if options is not None and hasattr(options, "add_argument"):
        options.add_argument(cfg.to_chrome_arg())
        return None
    return cfg.to_selenium()


def get_nodriver_proxy_args(
    proxy: ProxyConfig | str | dict[str, object],
) -> list[str]:
    """Возвращает список аргументов запуска браузера для nodriver.

    Если прокси не требует авторизации, возвращает флаг `--proxy-server`.
    Если прокси требует авторизацию, генерирует Manifest v3 расширение через
    `ChromeProxyExtension` с авто-очисткой при завершении приложения.

    Args:
        proxy: Конфигурация прокси (ProxyConfig, строка или dict).

    Returns:
        Список флагов командной строки для запуска Chromium.
    """
    cfg = parse_proxy(proxy)
    if not cfg.has_auth:
        return [cfg.to_chrome_arg()]

    ext = ChromeProxyExtension(cfg, register_lifecycle_cleanup=True)
    return ext.get_chrome_args()


@dataclass(slots=True)
class NodriverProxyResources:
    """Scoped proxy-ресурсы для managed nodriver-сессии."""

    args: list[str]
    method: str
    _cleanup: Callable[[], Awaitable[None] | None]
    _closed: bool = False

    async def close(self) -> None:
        """Идемпотентно освобождает proxy-ресурсы."""
        if self._closed:
            return
        self._closed = True
        result = self._cleanup()
        if inspect.isawaitable(result):
            await result


async def acquire_nodriver_proxy(
    proxy: ProxyConfig | str | dict[str, object],
    mode: Literal["auto", "extension", "tunnel"] = "auto",
) -> NodriverProxyResources:
    """Создаёт proxy-ресурсы с явным session-scoped cleanup.

    Args:
        proxy: Конфигурация прокси.
        mode: Режим проксирования.

    Returns:
        Аргументы запуска и владелец ресурсов.
    """
    cfg = parse_proxy(proxy)
    if mode == "tunnel" or (mode == "auto" and cfg.protocol.startswith("socks")):
        tunnel = AsyncProxyTunnel(cfg)
        try:
            await tunnel.start()
        except BaseException:
            await tunnel.stop()
            raise
        return NodriverProxyResources(
            args=[tunnel.to_chrome_arg()],
            method="tunnel",
            _cleanup=tunnel.stop,
        )

    if not cfg.has_auth:
        return NodriverProxyResources(
            args=[cfg.to_chrome_arg()],
            method="cli",
            _cleanup=lambda: None,
        )

    extension = ChromeProxyExtension(cfg, register_lifecycle_cleanup=False)
    try:
        args = extension.get_chrome_args()
    except BaseException:
        extension.cleanup()
        raise
    return NodriverProxyResources(
        args=args,
        method="extension",
        _cleanup=extension.cleanup,
    )


@contextmanager
def nodriver_proxy(
    proxy: ProxyConfig | str | dict[str, object],
) -> Generator[list[str], None, None]:
    """Контекстный менеджер аргументов запуска nodriver с авто-очисткой расширения.

    Args:
        proxy: Конфигурация прокси (ProxyConfig, строка или dict).

    Yields:
        Список флагов командной строки для nodriver.
    """
    cfg = parse_proxy(proxy)
    if not cfg.has_auth:
        yield [cfg.to_chrome_arg()]
    else:
        with ChromeProxyExtension(cfg, register_lifecycle_cleanup=False) as ext:
            yield ext.get_chrome_args()


@asynccontextmanager
async def async_nodriver_proxy(
    proxy: ProxyConfig | str | dict[str, object],
    mode: Literal["auto", "extension", "tunnel"] = "auto",
) -> AsyncGenerator[list[str], None]:
    """Асинхронный контекстный менеджер прокси для nodriver.

    Поддерживает режим авто-расширения (`extension`) или локального туннеля (`tunnel`).

    Args:
        proxy: Конфигурация прокси (ProxyConfig, строка или dict).
        mode: Режим проксирования ('auto', 'extension', 'tunnel').

    Yields:
        Список флагов командной строки для nodriver.
    """
    cfg = parse_proxy(proxy)
    if mode == "tunnel" or (mode == "auto" and cfg.protocol.startswith("socks")):
        async with AsyncProxyTunnel(cfg) as tunnel:
            yield [tunnel.to_chrome_arg()]
    else:
        if not cfg.has_auth:
            yield [cfg.to_chrome_arg()]
        else:
            with ChromeProxyExtension(cfg, register_lifecycle_cleanup=False) as ext:
                yield ext.get_chrome_args()
