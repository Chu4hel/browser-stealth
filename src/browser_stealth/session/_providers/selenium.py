"""Адаптер Selenium для BrowserSession."""

from __future__ import annotations

import asyncio
import concurrent.futures
import queue
import threading
from collections.abc import Callable
from typing import Any, cast

from browser_stealth.antidetect import get_browser_launch_args
from browser_stealth.antidetect.core import apply_antidetect_selenium
from browser_stealth.antidetect.flags import sanitize_browser_args
from browser_stealth.antidetect.plan import AntidetectApplyReport, AntidetectPlan
from browser_stealth.exceptions import BrowserSessionConfigurationError, OptionalDependencyError
from browser_stealth.fs import ensure_dir
from browser_stealth.launchers._browser_paths import discover_browser_executable
from browser_stealth.profiles.adapters.selenium import import_selenium_profile
from browser_stealth.profiles.hygiene import sanitize_profile
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.proxy.adapters import get_selenium_proxy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.session._common import (
    configured_proxy_status,
    inherited_proxy_status,
    profile_path,
    rollback_open,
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
        """Выполняет sync-функцию, не отменяя её thread future.

        Args:
            function: Синхронная функция без аргументов для выполнения в потоке.

        Returns:
            Результат выполнения переданной функции.
        """
        future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._queue.put((function, future))
        wrapped = asyncio.wrap_future(future)
        try:
            return await asyncio.shield(wrapped)
        except asyncio.CancelledError:
            self._cancelled.add(wrapped)
            wrapped.add_done_callback(self._consume_future_result)
            raise
        else:
            self._cancelled.discard(wrapped)
            return wrapped.result()

    async def wait_cancelled(self, timeout: float | None = None) -> list[Any]:
        """Ограниченно дожидается результатов, чьи async-вызовы были отменены.

        Args:
            timeout: Максимальное время ожидания в секундах или ``None``.

        Returns:
            Список результатов или исключений завершившихся отменённых задач.
        """
        pending = tuple(self._cancelled)
        if not pending:
            return []
        if timeout is not None and timeout <= 0:
            done = {future for future in pending if future.done()}
        else:
            done, _ = await asyncio.wait(pending, timeout=timeout)
        results = [self._future_result(future) for future in done]
        self._cancelled.difference_update(done)
        return results

    async def stop(self) -> None:
        """Останавливает thread после обработки очереди без блокировки event loop."""
        self._queue.put(None)
        await asyncio.to_thread(self._thread.join, 5.0)
        if self._thread.is_alive():
            raise TimeoutError("Selenium worker thread не завершился")

    @staticmethod
    def _consume_future_result(future: asyncio.Future[Any]) -> None:
        try:
            future.exception()
        except asyncio.CancelledError:
            pass

    @staticmethod
    def _future_result(future: asyncio.Future[Any]) -> Any:
        try:
            return future.result()
        except asyncio.CancelledError:
            return None
        except BaseException as exc:
            return exc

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
        """Возвращает возможности Selenium.

        Returns:
            Матрица возможностей провайдера ``ProviderCapabilities``.
        """
        return ProviderCapabilities(
            launch=True,
            attach=True,
            persistent_profile=True,
            launch_proxy=True,
            route_interception="top_level",
            wait_modes=("none", "load"),
            waits_exact=False,
            new_page=True,
            pages=True,
            native=True,
            native_context=False,
            refresh=True,
            profile_data=True,
            antidetect=True,
            rollback=True,
        )

    def validate_config(self, config: BrowserSessionConfig) -> None:
        """Проверяет конфигурацию до side effects.

        Args:
            config: Конфигурация браузерной сессии.
        """
        if config.endpoint is not None:
            raise BrowserSessionConfigurationError(
                "Selenium attach использует driver, а не CDP/BiDi endpoint"
            )
        if config.mode == "launch" and config.driver is not None:
            raise BrowserSessionConfigurationError("mode='launch' несовместим с переданным driver")
        if config.mode == "attach" and config.driver is None:
            raise BrowserSessionConfigurationError("Для Selenium attach требуется driver")

    async def prepare(
        self, config: BrowserSessionConfig, proxy: ProxyConfig | None
    ) -> SessionOpenRequest:
        """Готовит owned launch или borrowed driver.

        Args:
            config: Конфигурация браузерной сессии.
            proxy: Конфигурация прокси или ``None``.

        Returns:
            Подготовленный запрос открытия сессии ``SessionOpenRequest``.
        """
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
                profile_directory=config.temporary_profile,
            ),
            proxy=proxy,
            proxy_status=configured_proxy_status(proxy, method="cli"),
        )

    async def open(self, request: SessionOpenRequest) -> AdapterLease:
        """Запускает Chrome или заимствует переданный WebDriver.

        Args:
            request: Подготовленный запрос открытия сессии.

        Returns:
            Активный lease ресурсов провайдера ``AdapterLease``.
        """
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

        async def close_driver(target_driver: Any) -> None:
            try:
                await worker.run(target_driver.quit)
            except Exception:
                service = getattr(target_driver, "service", None)
                stop = getattr(service, "stop", None)
                if callable(stop):
                    await worker.run(stop)
                raise

        async def rollback() -> None:
            try:
                target_driver = driver
                late_results = await worker.wait_cancelled()
                for result in late_results:
                    if isinstance(result, BaseException):
                        continue
                    if hasattr(result, "quit"):
                        target_driver = result
                if owned and target_driver is not None:
                    await close_driver(target_driver)
            finally:
                await worker.stop()

        try:
            if owned:
                options = self._build_options(webdriver, request)
                driver = await worker.run(lambda: webdriver.Chrome(options=options))
        except BaseException:
            await rollback_open(request, "provider_open", rollback)
            raise

        async def cleanup() -> None:
            try:
                if owned and driver is not None:
                    await close_driver(driver)
            finally:
                await worker.wait_cancelled(timeout=0)
                await worker.stop()

        return AdapterLease(
            native=driver,
            connection=driver,
            ownership=(
                ResourceOwnership(
                    browser_process=True,
                    browser_context=True,
                    protocol_session=True,
                    driver_runtime=True,
                    profile_directory=request.config.temporary_profile,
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
                "page_load_strategy": str(
                    request.config.provider_options.get("page_load_strategy", "normal")
                ),
            },
            cleanup=cleanup,
        )

    async def install_route_guard(self, lease: AdapterLease, guard: RouteGuard) -> None:
        """Core route guard выполняется до driver.get.

        Args:
            lease: Активный lease провайдера.
            guard: Обработчик проверки маршрутов.
        """
        return

    async def install_observer(self, lease: AdapterLease, observer: Observer) -> None:
        """Native observer для Selenium отсутствует.

        Args:
            lease: Активный lease провайдера.
            observer: Наблюдатель событий сессии.
        """
        return

    async def goto(self, lease: AdapterLease, request: NavigationRequest) -> NavigationResult:
        """Выполняет driver.get в worker thread.

        Args:
            lease: Активный lease провайдера.
            request: Параметры навигации.

        Returns:
            Результат навигации ``NavigationResult``.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        default_strategy = str(lease.provider_state.get("page_load_strategy", "normal"))

        def _navigate() -> None:
            driver = lease.native
            strategy_changed = False
            if request.wait_until == "none":
                strategy_setter = getattr(driver, "set_page_load_strategy", None)
                if callable(strategy_setter):
                    strategy_setter("none")
                    strategy_changed = True
            timeout_setter = getattr(driver, "set_page_load_timeout", None)
            if request.timeout is not None and callable(timeout_setter):
                timeout_setter(request.timeout)
            try:
                driver.get(request.url)
            finally:
                if strategy_changed:
                    restore_setter = getattr(driver, "set_page_load_strategy", None)
                    if callable(restore_setter):
                        try:
                            restore_setter(default_strategy)
                        except Exception:
                            pass

        await worker.run(_navigate)
        current_url = await worker.run(lambda: lease.native.current_url)
        return NavigationResult(
            requested_url=request.url,
            final_url=current_url if isinstance(current_url, str) else None,
            wait_until=request.wait_until,
            wait_exact=False,
        )

    async def new_page(self, lease: AdapterLease) -> Any:
        """Открывает новую вкладку и возвращает её handle.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Идентификатор нового окна (window handle) Selenium.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        await worker.run(lambda: lease.native.switch_to.new_window("tab"))
        return await worker.run(lambda: lease.native.current_window_handle)

    async def pages(self, lease: AdapterLease) -> tuple[Any, ...]:
        """Возвращает handles текущих окон Selenium.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Кортеж идентификаторов открытых окон Selenium.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        handles = await worker.run(lambda: lease.native.window_handles)
        return tuple(handles)

    async def apply_profile(
        self,
        lease: AdapterLease,
        profile: BrowserProfile,
        *,
        strict: bool,
    ) -> ProfileApplicationReport:
        """Применяет переносимые данные профиля через worker thread.

        Args:
            lease: Активный lease провайдера.
            profile: Профиль браузера.
            strict: Прерывать ли применение при неподдерживаемых полях.

        Returns:
            Отчёт о применении профиля ``ProfileApplicationReport``.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        return cast(
            ProfileApplicationReport,
            await worker.run(lambda: import_selenium_profile(lease.native, profile, strict=strict)),
        )

    async def apply_antidetect(
        self,
        lease: AdapterLease,
        plan: AntidetectPlan,
    ) -> AntidetectApplyReport:
        """Применяет post-launch antidetect через worker thread.

        Args:
            lease: Активный lease провайдера.
            plan: План антидетекта.

        Returns:
            Отчёт о применении антидетекта ``AntidetectApplyReport``.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        await worker.run(
            lambda: apply_antidetect_selenium(lease.native, config=plan.config, strict=True)
        )
        return AntidetectApplyReport(
            state="applied",
            applied=("antidetect",),
            warnings=plan.warnings,
        )

    async def check_connection(self, lease: AdapterLease) -> bool:
        """Выполняет реальную команду чтения без повторного подключения.

        Args:
            lease: Активный lease провайдера.

        Returns:
            ``True``, если драйвер Selenium отвечает на команды.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        current_url = await worker.run(lambda: lease.native.current_url)
        return isinstance(current_url, str)

    async def describe(self, lease: AdapterLease) -> ProviderSnapshot:
        """Возвращает проверенное соединение и текущий URL.

        Args:
            lease: Активный lease провайдера.

        Returns:
            Снимок состояния провайдера ``ProviderSnapshot``.
        """
        worker: _SyncWorker = lease.provider_state["worker"]
        connected = await self.check_connection(lease)
        try:
            current_url = await worker.run(lambda: lease.native.current_url)
        except Exception:
            current_url = None
        return ProviderSnapshot(
            connected=connected,
            current_url=current_url if isinstance(current_url, str) else None,
            browser_name="Chromium",
        )

    async def close(self, lease: AdapterLease) -> None:
        """Завершает owned driver или освобождает borrowed worker.

        Args:
            lease: Активный lease провайдера.
        """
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
        if config.headless is True and not any(
            argument == "--headless" or argument.startswith("--headless=") for argument in args
        ):
            options.add_argument("--headless=new")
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
