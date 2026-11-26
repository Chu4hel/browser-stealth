"""Высокоуровневая сессия WebDriver BiDi и контекстные менеджеры."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Self

from browser_stealth.bidi.client import BiDiClient
from browser_stealth.bidi.endpoint import BiDiEndpoint, resolve_bidi_endpoint
from browser_stealth.bidi.exceptions import BiDiError, BiDiProtocolError, BiDiSessionError
from browser_stealth.logging import get_logger as setup_logger

logger = setup_logger(__name__)


def extract_bidi_url(target: str | object) -> str:
    """Извлекает и проверяет WebDriver BiDi WebSocket URL.

    Args:
        target: URL ``ws://``/``wss://`` либо Selenium WebDriver с BiDi capability.

    Returns:
        Стандартный BiDi WebSocket URL.

    Raises:
        ValueError: Если BiDi endpoint отсутствует или некорректен.
    """
    return resolve_bidi_endpoint(target).url


class BiDiSession:
    """Высокоуровневая сессия управления браузером через WebDriver BiDi.

    Поддерживает borrowed-сессию, созданную браузером или Selenium WebDriver,
    и owned BiDi-only сессию. Метод ``close()`` всегда закрывает принадлежащий
    объекту WebSocket, но отправляет ``session.end`` только для owned-сессии.
    После закрытия объект терминален и не может быть запущен повторно.
    """

    def __init__(
        self,
        endpoint_or_driver: str | object,
        *,
        auto_create_session: bool = False,
    ) -> None:
        """Инициализирует ещё не подключённую сессию.

        Args:
            endpoint_or_driver: BiDi URL либо Selenium WebDriver с BiDi capability.
            auto_create_session: Создать owned BiDi-only сессию через ``session.new``;
                доступно только для непривязанного URL ``/session``.

        Raises:
            ValueError: Если endpoint некорректен.
            BiDiSessionError: Если режим создания сессии не соответствует endpoint.
        """
        self.endpoint: BiDiEndpoint = resolve_bidi_endpoint(endpoint_or_driver)
        if auto_create_session and not isinstance(endpoint_or_driver, str):
            raise BiDiSessionError(
                "Selenium WebDriver предоставляет borrowed-сессию; "
                "auto_create_session=True можно использовать только с URL /session"
            )
        self.ws_url = self.endpoint.url
        self.auto_create_session = auto_create_session
        if auto_create_session and self.endpoint.is_pre_associated:
            raise BiDiSessionError(
                "auto_create_session=True нельзя использовать с pre-associated /session/{sessionId}"
            )
        if not auto_create_session and not self.endpoint.is_pre_associated:
            raise BiDiSessionError(
                "Endpoint /session не привязан к сессии; укажите auto_create_session=True"
            )

        self.client = BiDiClient(self.ws_url)
        self.session_id: str | None = self.endpoint.session_id
        self.active_context_id: str | None = None
        self.declared_capabilities: dict[str, object] = {}
        self._owns_session = auto_create_session
        self._closed = False
        self._started = False
        self._lifecycle_lock = asyncio.Lock()

        capabilities = getattr(endpoint_or_driver, "capabilities", None)
        if isinstance(capabilities, Mapping):
            self.declared_capabilities = dict(capabilities)

    @property
    def owns_session(self) -> bool:
        """Проверяет, что объект владеет сессией и должен завершить её через ``session.end``."""
        return self._owns_session

    async def __aenter__(self) -> Self:
        """Подключается к браузеру и инициализирует сессию.

        Вызывает ``start()``; при ошибке запуска ресурсы очищаются внутри него.
        """
        await self.start()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> None:
        """Всегда закрывает соединение, в том числе при исключении в контексте.

        Owned-сессия завершается через ``session.end``; borrowed-сессия остаётся
        неудалённой, а закрывается только принадлежащий объекту WebSocket.
        """
        await self.close()

    async def start(self) -> None:
        """Подключается, подтверждает привязку и получает начальное дерево контекстов.

        Для owned-сессии создаёт её через ``session.new`` и выбирает первый контекст
        верхнего уровня как активный. Повторный вызов после успешного старта ничего
        не делает; параллельные вызовы сериализуются. Команды ``session.new`` и
        ``browsingContext.getTree`` используют отдельные таймауты 30 секунд.

        При ошибке или отмене выполняет очистку: при необходимости завершает
        owned-сессию, закрывает WebSocket и делает объект терминальным. Исходное
        исключение пробрасывается без маскировки ошибками очистки.

        Raises:
            BiDiConnectionError: Если не удалось установить или сохранить соединение.
            BiDiSessionError: Если объект уже закрыт или сессия несовместима с endpoint.
            BiDiTimeoutError: Если истёк таймаут команды запуска.
            BiDiCommandError: Если браузер вернул ошибку команды запуска.
            BiDiProtocolError: Если ответ запуска имеет некорректную структуру.
            ImportError: Если пакет websockets не установлен.
        """
        async with self._lifecycle_lock:
            if self._closed:
                raise BiDiSessionError("Закрытую BiDiSession нельзя запустить повторно")
            if self._started:
                return

            try:
                await self.client.connect()
                if self.auto_create_session:
                    result = await self.client.session_new()
                    capabilities = result.get("capabilities")
                    if isinstance(capabilities, dict):
                        self.declared_capabilities = capabilities
                self.session_id = self.client.session_id
                contexts = await self.client.browsing_context_get_tree(max_depth=0)
                self.active_context_id = self._first_context(contexts)
                self._started = True
            except BaseException:
                try:
                    await self._close_locked()
                except BaseException as cleanup_error:
                    logger.debug(
                        "Ошибка очистки BiDiSession после неуспешного старта: %s",
                        self.client._safe_message(cleanup_error),
                    )
                raise

    async def close(self) -> None:
        """Идемпотентно завершает owned-сессию и всегда закрывает свой WebSocket.

        Для owned-сессии отправляет ``session.end`` с таймаутом 5 секунд. Ошибка
        этой команды логируется и не мешает закрытию WebSocket. Borrowed-сессия
        не завершается: закрывается только принадлежащий объекту WebSocket.
        После очистки идентификатор сессии и активного контекста сброшены, а
        повторный ``start()`` запрещён. Параллельные вызовы сериализуются.
        """
        async with self._lifecycle_lock:
            await self._close_locked()

    async def _close_locked(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._owns_session and self.client.session_bound and self.client.is_connected:
                try:
                    await self.client.session_end()
                except Exception as exc:
                    logger.debug(
                        "Не удалось завершить owned BiDi-сессию: %s",
                        self.client._safe_message(exc),
                    )
        finally:
            try:
                await self.client.close()
            finally:
                self.session_id = None
                self.active_context_id = None
                self._started = False

    async def get_contexts(self) -> list[dict[str, object]]:
        """Возвращает активные контексты верхнего уровня.

        Использует таймаут команды 30 секунд.

        Returns:
            Список контекстов, полученных с ``maxDepth=0``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        return await self.client.browsing_context_get_tree(max_depth=0)

    async def new_tab(self) -> str:
        """Создаёт вкладку и делает её активной.

        Returns:
            Идентификатор созданного контекста.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ не содержит идентификатор контекста.
        """
        result = await self.client.browsing_context_create(type="tab")
        context_id = result.get("context")
        if not isinstance(context_id, str) or not context_id:
            raise BiDiProtocolError("browsingContext.create response не содержит context")
        self.active_context_id = context_id
        return context_id

    async def close_tab(self, context_id: str | None = None) -> None:
        """Закрывает вкладку и при необходимости выбирает новый активный контекст.

        Если закрыт активный контекст, первый контекст верхнего уровня становится
        новым активным; при отсутствии других контекстов активный контекст очищается.

        Args:
            context_id: Идентификатор закрываемой вкладки; при ``None`` используется
                текущий активный контекст.

        Raises:
            BiDiError: Если не указан идентификатор контекста для закрытия.
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        target = context_id or self.active_context_id
        if not target:
            raise BiDiError("Не указан идентификатор контекста для закрытия")
        await self.client.browsing_context_close(target)
        if target == self.active_context_id:
            contexts = await self.get_contexts()
            self.active_context_id = self._first_context(contexts)

    async def navigate(
        self,
        url: str,
        context_id: str | None = None,
        wait: str = "complete",
    ) -> dict[str, object]:
        """Осуществляет переход по URL.

        Если активный контекст не выбран, используется первый контекст верхнего
        уровня; при его отсутствии создаётся новая вкладка. Каждая команда
        использует стандартный таймаут 30 секунд.

        Args:
            url: Целевой URL.
            context_id: Идентификатор контекста; при ``None`` используется активный
                контекст или контекст, выбранный автоматически.
            wait: Режим ожидания навигации, например ``complete`` или ``interactive``.

        Returns:
            Результат ``browsingContext.navigate``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        target = context_id or self.active_context_id
        if not target:
            contexts = await self.get_contexts()
            target = self._first_context(contexts)
            self.active_context_id = target
            if not target:
                target = await self.new_tab()
        return await self.client.browsing_context_navigate(context=target, url=url, wait=wait)

    async def evaluate(
        self,
        expression: str,
        context_id: str | None = None,
        await_promise: bool = True,
    ) -> dict[str, object]:
        """Выполняет JavaScript в контексте страницы.

        Args:
            expression: Выражение JavaScript для вычисления.
            context_id: Идентификатор контекста; при ``None`` используется активный.
            await_promise: Ожидать ли Promise и возвращать его результат.

        Returns:
            Результат ``script.evaluate`` с удалённым значением и метаданными.

        Raises:
            BiDiError: Если нет активного контекста для выполнения JavaScript.
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        target = context_id or self.active_context_id
        if not target:
            raise BiDiError("Нет активного контекста для выполнения JavaScript")
        return await self.client.script_evaluate(
            expression=expression,
            target={"context": target},
            await_promise=await_promise,
        )

    async def evaluate_value(
        self,
        expression: str,
        context_id: str | None = None,
    ) -> object:
        """Вычисляет выражение с ожиданием Promise и извлекает значение результата.

        Args:
            expression: Выражение JavaScript для вычисления.
            context_id: Идентификатор контекста; при ``None`` используется активный.

        Returns:
            Значение поля ``result.value`` либо ``None``, если вложенный результат
            не является объектом или не содержит значение.

        Raises:
            BiDiError: Если нет активного контекста для выполнения JavaScript.
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ команды имеет некорректную структуру.
        """
        result = await self.evaluate(expression, context_id=context_id)
        payload = result.get("result")
        if isinstance(payload, dict):
            return payload.get("value")
        return None

    async def add_preload_script(
        self,
        function_declaration: str,
        arguments: list[dict[str, object]] | None = None,
        contexts: list[str] | None = None,
        sandbox: str | None = None,
    ) -> str:
        """Добавляет preload script для сессии или выбранных контекстов.

        Команда использует стандартный таймаут 30 секунд.

        Args:
            function_declaration: Объявление JavaScript-функции preload script.
            arguments: Аргументы функции в формате BiDi Value; при ``None``
                параметр не передаётся.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            sandbox: Идентификатор песочницы; при ``None`` параметр не передаётся.

        Returns:
            Идентификатор добавленного preload script.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру или не содержит
                идентификатор ``script``.
        """
        return await self.client.script_add_preload_script(
            function_declaration=function_declaration,
            arguments=arguments,
            contexts=contexts,
            sandbox=sandbox,
        )

    async def remove_preload_script(self, script_id: str) -> dict[str, object]:
        """Удаляет preload script.

        Команда использует стандартный таймаут 30 секунд.

        Args:
            script_id: Идентификатор удаляемого preload script.

        Returns:
            Результат ``script.removePreloadScript``; обычно возвращается ``{}``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк таймаут ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        return await self.client.script_remove_preload_script(script_id)

    @staticmethod
    def _first_context(contexts: list[dict[str, object]]) -> str | None:
        if not contexts:
            return None
        context = contexts[0].get("context")
        return context if isinstance(context, str) and context else None


@asynccontextmanager
async def bidi_session(
    endpoint_or_driver: str | object,
    *,
    auto_create_session: bool = False,
) -> AsyncIterator[BiDiSession]:
    """Асинхронный контекстный менеджер WebDriver BiDi.

    При входе вызывает ``start()`` и выдаёт инициализированную сессию. При выходе
    всегда вызывает ``close()``, в том числе при исключении в контексте: owned-сессия
    завершается через ``session.end``, а borrowed-сессия остаётся неудалённой.

    Args:
        endpoint_or_driver: BiDi URL или Selenium WebDriver.
        auto_create_session: Создавать ли owned BiDi-only сессию.

    Yields:
        Инициализированная сессия BiDiSession.

    Raises:
        ValueError: Если BiDi endpoint отсутствует или некорректен.
        BiDiError: Если не удалось подключиться, создать или инициализировать сессию.
        ImportError: Если пакет websockets не установлен.
    """
    session = BiDiSession(endpoint_or_driver, auto_create_session=auto_create_session)
    async with session:
        yield session


__all__ = ["BiDiSession", "bidi_session", "extract_bidi_url"]
