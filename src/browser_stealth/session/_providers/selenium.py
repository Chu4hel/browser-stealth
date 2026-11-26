"""Адаптер Selenium для BrowserSession."""

from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import threading
from collections.abc import Callable
from typing import Any

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.antidetect.core import apply_antidetect_selenium
from browser_stealth.antidetect.flags import sanitize_browser_args
from browser_stealth.exceptions import BrowserSessionConfigurationError, OptionalDependencyError
from browser_stealth.fs import ensure_dir
from browser_stealth.launchers._browser_paths import discover_browser_executable
from browser_stealth.profiles.hygiene import sanitize_profile
from browser_stealth.proxy.adapters import get_selenium_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import (
    configured_proxy_status,
    inherited_proxy_status,
    profile_path,
)
from browser_stealth.session.hooks import Observer, RouteGuard
from browser_stealth.session.models import (
    BrowserSessionConfig,
    NavigationRequest,
    NavigationResult,
    ProviderCapabilities,
    ResourceOwnership,
)
from browser_stealth.session.protocol import (
    AdapterLease,
    ProviderSnapshot,
    SessionOpenRequest,
)


class _SyncWorker:
    """Последовательный worker thread с владением поздними async-результатами."""

    def __init__(self) -> None:
        self._queue: queue.Queue[
            tuple[Callable[[], Any], concurrent.futures.Future[Any]] | None
        ] = queue.Queue()
        self._cancelled: set[asyncio.Future[Any]] = set()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    async def run(self, function: Callable[[], Any]) -> Any:
        """Выполняет sync-функцию, не отменяя её thread future."""
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put((function, future))
        wrapped = asyncio.wrap_future(future)
        try:
            return await asyncio.shield(wrapped)
        except asyncio.CancelledError:
            self._cancelled.add(wrapped)
            raise
        else:
            self._cancelled.discard(wrapped)
            return wrapped.result()

    async def wait_cancelled(self) -> list[Any]:
        """Дожидается результатов, чьи async-вызовы были отменены."""
        if not self._cancelled:
            return []
        pending = tuple(self._cancelled)
        results = await asyncio.gather(*pending, return_exceptions=True)
        self._cancelled.difference_update(pending)
        return list(results)

    def stop(self) -> None:
        """Останавливает thread после обработки очереди."""
        self._queue.put(None)
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            function, future = item
            if future.cancelled():
                continue
            try:
                future.set_result(function())
            except BaseException as exc:
                future.set_exception(exc)


class SeleniumAdapter:
    """Управляет owned и borrowed Selenium WebDriver."""

    def capabilities(self) -> ProviderCapabilities:
        """Возвращает возможности Selenium."""
        return ProviderCapabilities(
            launch=True,
            attach=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
            wait_modes=("none", "load"),
            waits_exact=False,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects."""
        if config.endpoint is not None:
            raise BrowserSessionConfigurationError(
                "Selenium attach использует driver, а не CDP/BiDi endpoint"
            )
        if config.mode == "launch" and config.driver is not None:
            raise BrowserSessionConfigurationError("mode='launch' несовместим с переданным driver")
        if config.mode in {"attach", "auto"} and config.driver is None:
            raise BrowserSessionConfigurationError("Для Selenium attach/auto требуется driver")

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Готовит owned launch или borrowed driver."""
        self.validate_config(config)
        if config.driver is not None:
            status = inherited_proxy_status(proxy)
            return SessionOpenRequest(
                config=config,
                connection_mode="attach",
                ownership_intent=ResourceOwnership(driver_runtime=True),
                proxy=proxy,
                proxy_status=status,
                warnings=status.warnings,
            )
        if proxy is not None and proxy.has_auth:
            raise BrowserSessionConfigurationError(
                "Аутентифицированный proxy для owned Selenium требует scoped-механизма"
            )
        return SessionOpenRequest(
            config=config,
            connection_mode="launch",
            ownership_intent=ResourceOwnership(
                browser_process=True,
                browser_context=True,
                protocol_session=True,
                driver_runtime=True,
            ),
            proxy=proxy,
            proxy_status=configured_proxy_status(proxy, method="cli"),
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Запускает Chrome или заимствует переданный WebDriver."""
        try:
            from selenium import webdriver
        except ImportError as exc:
            raise OptionalDependencyError(
                "Для Selenium установите browser-stealth[selenium]",
                dependency="selenium",
                hint='pip install "browser-stealth[selenium]"',
            ) from exc

        worker = _SyncWorker()
        owned = request.connection_mode == "launch"
        driver: Any = request.config.driver
        try:
            if owned:
                options = self._build_options(webdriver, request)
                driver = await worker.run(lambda: webdriver.Chrome(options=options))
                antidetect = request.config.antidetect or AntidetectConfig.preset_minimal()
                await worker.run(lambda: apply_antidetect_selenium(driver, config=antidetect))
        except BaseException:
            late_results = await worker.wait_cancelled()
            for result in late_results:
                if isinstance(result, BaseException):
                    continue
                if hasattr(result, "quit"):
                    driver = result
            if owned and driver is not None:
                try:
                    await worker.run(driver.quit)
                except Exception:
                    pass
            worker.stop()
            raise

        async def cleanup() -> None:
            try:
                if owned and driver is not None:
                    await worker.run(driver.quit)
            finally:
                await worker.wait_cancelled()
                worker.stop()

        return AdapterLease(
            native=driver,
            connection=driver,
            ownership=(
                ResourceOwnership(
                    browser_process=True,
                    browser_context=True,
                    protocol_session=True,
                    driver_runtime=True,
                )
                if owned
                else ResourceOwnership(driver_runtime=True)
            ),
            proxy_status=request.proxy_status,
            capabilities=self.capabilities(),
            provider_state={
                "profile_dir": profile_path(request.config),
                "owns_driver": owned,
                "worker": worker,
            },
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Core route guard выполняется до driver.get."""
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Native observer для Selenium отсутствует."""
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет driver.get в worker thread."""
        worker: _SyncWorker = lease.provider_state["worker"]
        await worker.run(lambda: lease.native.get(request.url))
        current_url = await worker.run(lambda: lease.native.current_url)
        return NavigationResult(
            requested_url=request.url,
            final_url=current_url if isinstance(current_url, str) else None,
            wait_until=request.wait_until,
            wait_exact=False,
        )

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает текущий URL без блокировки event loop."""
        worker: _SyncWorker = lease.provider_state["worker"]
        current_url = await worker.run(lambda: lease.native.current_url)
        return ProviderSnapshot(
            connected=True,
            current_url=current_url if isinstance(current_url, str) else None,
            browser_name="Chromium",
        )

    async def close(self, lease: AdapterLease) -> None:
        """Завершает owned driver или освобождает borrowed worker."""
        await lease.cleanup()

    @staticmethod
    def _build_options(webdriver: Any, request: SessionOpenRequest) -> Any:
        """Собирает ChromeOptions до запуска worker."""
        config = request.config
        options = webdriver.ChromeOptions()
        args = sanitize_browser_args(
            [*get_browser_launch_args(), *config.browser_args],
            policy=config.browser_args_policy,
        )
        for argument in args:
            options.add_argument(argument)
        profile = profile_path(config)
        if profile is not None:
            ensure_dir(profile)
            if config.sanitize_profile:
                sanitize_profile(profile)
            options.add_argument(f"--user-data-dir={profile}")
        executable = config.browser_executable or discover_browser_executable()
        if executable is not None:
            options.binary_location = str(executable)
        if request.proxy is not None:
            get_selenium_proxy(request.proxy, options)
        options.page_load_strategy = str(
            config.provider_options.get("page_load_strategy", "normal")
        )
        return options


__all__ = ["SeleniumAdapter"]
