"""Клиент протокола WebDriver BiDi на основе WebSockets."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Literal

from browser_stealth.bidi.endpoint import parse_bidi_url, redact_bidi_url
from browser_stealth.bidi.exceptions import (
    BiDiCommandError,
    BiDiConnectionError,
    BiDiError,
    BiDiProtocolError,
    BiDiSessionError,
    BiDiTimeoutError,
)
from browser_stealth.connection import is_browser_connection_error, is_ws_closed
from browser_stealth.logging import get_logger as setup_logger
from browser_stealth.redaction import safe_message

if TYPE_CHECKING:
    import websockets.asyncio.client

logger = setup_logger(__name__)

EventHandler = Callable[[dict[str, object]], Awaitable[None] | None]
_ClientState = Literal["new", "connecting", "connected", "ready", "closing", "closed"]
_STATIC_COMMANDS = frozenset({"session.status", "session.new"})
_SESSION_TRANSITIONS = frozenset({"session.new", "session.end"})
_CLOSE_TIMEOUT = 5.0


class BiDiClient:
    """Асинхронный клиент WebDriver BiDi с одной привязанной сессией.

    Клиент можно подключить один раз. После ``close()`` или успешного
    ``session_end()`` он терминален и не подлежит повторному использованию.
    Низкоуровневый ``close()`` закрывает только WebSocket и не отправляет
    ``session.end``; завершение созданной сессии выполняет ``BiDiSession``.
    """

    def __init__(self, ws_url: str) -> None:
        """Инициализирует неподключённый клиент.

        Args:
            ws_url: Стандартный BiDi URL ``/session`` или ``/session/{sessionId}``.

        Raises:
            ValueError: Если URL не является корректным WebDriver BiDi endpoint.
        """
        self.endpoint = parse_bidi_url(ws_url)
        self.ws_url = self.endpoint.url
        self._ws: websockets.asyncio.client.ClientConnection | None = None
        self._command_id = 0
        self._pending_commands: dict[int, tuple[str, asyncio.Future[dict[str, object]]]] = {}
        self._event_listeners: dict[str, list[EventHandler]] = defaultdict(list)
        self._listen_task: asyncio.Task[None] | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._state: _ClientState = "new"
        self._session_id: str | None = self.endpoint.session_id
        self._redaction_session_id: str | None = self.endpoint.session_id
        self._session_bound = False
        self._session_created = False
        self._session_new_error_code: str | None = None
        self._session_transition = False
        self._declared_capabilities: dict[str, object] = {}

    @property
    def is_connected(self) -> bool:
        """Проверяет активность WebSocket и работу listener-задачи."""
        if self._state not in {"connected", "ready"} or self._ws is None:
            return False
        if is_ws_closed(self._ws):
            return False
        return self._listen_task is not None and not self._listen_task.done()

    @property
    def session_id(self) -> str | None:
        """Возвращает идентификатор привязанной сессии."""
        return self._session_id

    @property
    def session_bound(self) -> bool:
        """Проверяет, что WebSocket подтверждённо связан с сессией."""
        return self._session_bound

    @property
    def declared_capabilities(self) -> dict[str, object]:
        """Возвращает копию метаданных, объявленных созданной сессией."""
        return dict(self._declared_capabilities)

    @property
    def session_created(self) -> bool:
        """Проверяет, что сессия создана этим клиентом."""
        return self._session_created

    async def connect(self) -> None:
        """Устанавливает WebSocket-соединение с BiDi endpoint.

        Повторный вызов при активном соединении ничего не делает. Клиент можно
        подключить только из состояния ``new``; ошибка, отмена или закрытие
        делают его терминальным.

        Raises:
            BiDiConnectionError: Если соединение установить не удалось.
            BiDiSessionError: Если клиент уже был закрыт или используется повторно.
            ImportError: Если пакет websockets не установлен.
        """
        async with self._lifecycle_lock:
            if self.is_connected:
                return
            if self._state != "new":
                raise BiDiSessionError("Закрытый BiDiClient нельзя подключить повторно")

            self._state = "connecting"
            try:
                import websockets
            except ImportError as err:
                self._state = "closed"
                raise ImportError(
                    "Для работы с WebDriver BiDi установите пакет websockets: "
                    "pip install browser-stealth[bidi]"
                ) from err

            try:
                ws = await websockets.connect(self.ws_url)
            except asyncio.CancelledError:
                self._state = "closed"
                raise
            except Exception as exc:
                self._state = "closed"
                raise BiDiConnectionError(
                    f"Не удалось подключиться к WebDriver BiDi по адресу "
                    f"{redact_bidi_url(self.ws_url)}: {self._safe_message(exc)}"
                ) from exc

            self._ws = ws
            self._session_bound = self.endpoint.is_pre_associated
            self._state = "ready" if self._session_bound else "connected"
            try:
                self._listen_task = asyncio.create_task(self._listen_loop(ws))
            except Exception:
                self._ws = None
                self._state = "closed"
                await ws.close()
                raise
            logger.debug("Установлено соединение WebDriver BiDi с %s", redact_bidi_url(self.ws_url))

    async def close(self) -> None:
        """Идемпотентно закрывает WebSocket и завершает жизненный цикл клиента.

        Незавершённые команды немедленно получают ``BiDiConnectionError``.
        Listener отменяется с ожиданием до 5 секунд, затем WebSocket закрывается
        с отдельным таймаутом 5 секунд. Идентификатор и привязка сессии очищаются,
        а клиент переходит в терминальное состояние ``closed``. Команда
        ``session.end`` не отправляется даже если сессия создана этим клиентом.
        """
        async with self._lifecycle_lock:
            if self._state == "closed":
                return

            self._state = "closing"
            ws = self._ws
            listen_task = self._listen_task
            self._ws = None
            self._listen_task = None
            self._fail_pending_commands(
                BiDiConnectionError("Соединение закрыто до получения ответа")
            )

            try:
                if listen_task is not None and listen_task is not asyncio.current_task():
                    if not listen_task.done():
                        listen_task.cancel()
                    done, pending = await asyncio.wait({listen_task}, timeout=_CLOSE_TIMEOUT)
                    for task in done:
                        self._consume_task_result(task)
                    for task in pending:
                        task.cancel()
                        task.add_done_callback(self._consume_task_result)
            finally:
                try:
                    if ws is not None:
                        try:
                            async with asyncio.timeout(_CLOSE_TIMEOUT):
                                await ws.close()
                        except Exception as exc:
                            logger.debug(
                                "Ошибка закрытия WebSocket BiDi: %s", self._safe_message(exc)
                            )
                finally:
                    self._session_id = None
                    self._session_bound = False
                    self._state = "closed"

    async def send_command(
        self,
        method: str,
        params: dict[str, object] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Отправляет команду WebDriver BiDi и ожидает ответ.

        Args:
            method: Имя метода WebDriver BiDi.
            params: Параметры команды; ``None`` эквивалентно пустому словарю.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Содержимое поля ``result``; пустой результат возвращается как ``{}``.

        Raises:
            BiDiConnectionError: Если клиент не подключён или соединение разорвано.
            BiDiSessionError: Если команда несовместима с текущей привязкой сессии
                или уже выполняется другая операция ``session.new``/``session.end``.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        ws = self._require_command_connection(method)
        self._command_id += 1
        command_id = self._command_id
        payload: dict[str, object] = {
            "id": command_id,
            "method": method,
            "params": params or {},
        }
        future: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        self._pending_commands[command_id] = (method, future)

        try:
            async with asyncio.timeout(timeout):
                await ws.send(json.dumps(payload))
                return await future
        except TimeoutError as err:
            raise BiDiTimeoutError(
                f"Превышен таймаут {timeout}с ожидания команды '{method}' (id={command_id})"
            ) from err
        except asyncio.CancelledError:
            future.cancel()
            raise
        except Exception as exc:
            if isinstance(exc, BiDiError):
                if method == "session.new" and isinstance(exc, BiDiCommandError):
                    self._session_new_error_code = exc.error_code
                raise
            if is_browser_connection_error(exc) or is_ws_closed(ws):
                raise BiDiConnectionError(
                    f"Соединение WebDriver BiDi разорвано при выполнении '{method}': "
                    f"{self._safe_message(exc)}"
                ) from exc
            raise
        finally:
            self._pending_commands.pop(command_id, None)
            if method in _SESSION_TRANSITIONS:
                self._session_transition = False
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                _ = future.exception()

    def on(self, event_name: str, handler: EventHandler) -> None:
        """Регистрирует обработчик события WebDriver BiDi.

        Обработчик вызывается в listener-задаче; awaitable-результат ожидается.
        Ошибки обработчиков фиксируются в логе и не прерывают приём сообщений.

        Args:
            event_name: Имя события или ``*`` для всех событий.
            handler: Синхронный или асинхронный обработчик параметров события.
        """
        self._event_listeners[event_name].append(handler)

    def remove_listener(self, event_name: str, handler: EventHandler) -> None:
        """Удаляет первую регистрацию обработчика события.

        Если обработчик не зарегистрирован, вызов ничего не делает.

        Args:
            event_name: Имя события, для которого зарегистрирован обработчик.
            handler: Удаляемый обработчик параметров события.
        """
        listeners = self._event_listeners.get(event_name)
        if listeners and handler in listeners:
            listeners.remove(handler)

    async def _listen_loop(self, ws: websockets.asyncio.client.ClientConnection) -> None:
        """Принимает сообщения до закрытия WebSocket."""
        try:
            async for raw_message in ws:
                try:
                    data = json.loads(raw_message)
                    if not isinstance(data, dict):
                        raise BiDiProtocolError(
                            "Сообщение WebDriver BiDi должно быть объектом JSON"
                        )
                    await self._dispatch_message(data)
                except BiDiProtocolError as exc:
                    self._fail_pending_commands(exc)
                    logger.debug(
                        "Некорректное сообщение WebDriver BiDi: %s", self._safe_message(exc)
                    )
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    error = BiDiProtocolError(
                        "Сообщение WebDriver BiDi не является корректным JSON"
                    )
                    self._fail_pending_commands(error)
                    logger.debug("Ошибка JSON WebDriver BiDi: %s", self._safe_message(exc))
                except Exception as exc:
                    logger.debug("Ошибка при обработке сообщения BiDi: %s", self._safe_message(exc))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(
                "WebSocket BiDi соединение завершено с ошибкой: %s", self._safe_message(exc)
            )
        finally:
            self._fail_pending_commands(
                BiDiConnectionError("WebSocket WebDriver BiDi закрыт до получения ответа")
            )
            if self._ws is ws:
                self._ws = None
            if self._listen_task is asyncio.current_task():
                self._listen_task = None
            self._session_id = None
            self._session_bound = False
            self._state = "closed"

    async def _dispatch_message(self, message: dict[str, object]) -> None:
        """Сопоставляет ответ с командой либо запускает обработчики события."""
        command_id = message.get("id")
        if "id" in message and (not isinstance(command_id, int) or isinstance(command_id, bool)):
            self._fail_pending_commands(
                BiDiProtocolError("Command response содержит некорректный id")
            )
            return
        if isinstance(command_id, int):
            pending = self._pending_commands.get(command_id)
            if pending is not None:
                method, future = self._pending_commands.pop(command_id)
                if future.done():
                    return
                message_type = message.get("type")
                if message_type == "error":
                    error_code = message.get("error")
                    if not isinstance(error_code, str) or not error_code:
                        future.set_exception(
                            BiDiProtocolError("Error response не содержит error code")
                        )
                        return
                    error_data = message.get("data")
                    future.set_exception(
                        BiDiCommandError(
                            error_code,
                            str(message.get("message", "")),
                            error_data if isinstance(error_data, dict) else None,
                        )
                    )
                    return
                if message_type != "success":
                    future.set_exception(
                        BiDiProtocolError(
                            "Command response должен содержать type='success' или 'error'"
                        )
                    )
                    return

                raw_result = message.get("result")
                if not isinstance(raw_result, dict):
                    future.set_exception(BiDiProtocolError("Поле result должно быть объектом"))
                    return
                result = raw_result

                if method == "session.new":
                    session_id = result.get("sessionId")
                    if not isinstance(session_id, str) or not session_id:
                        future.set_exception(
                            BiDiProtocolError("session.new response не содержит sessionId")
                        )
                        return
                    self._session_id = session_id
                    self._redaction_session_id = session_id
                    self._session_bound = True
                    self._session_created = True
                    capabilities = result.get("capabilities")
                    if isinstance(capabilities, dict):
                        self._declared_capabilities = dict(capabilities)
                    self._state = "ready"
                elif method == "session.end":
                    self._session_id = None
                    self._session_bound = False
                    self._state = "closing"

                future.set_result(result)
                return

        if message.get("type") == "event" or isinstance(message.get("method"), str):
            event_method = message.get("method")
            raw_params = message.get("params")
            params = raw_params if isinstance(raw_params, dict) else {}
            await self._trigger_event(str(event_method) if event_method else "", params)

    async def _trigger_event(self, event_name: str, params: dict[str, object]) -> None:
        """Вызывает подписчиков на событие."""
        handlers = list(self._event_listeners.get(event_name, [])) + list(
            self._event_listeners.get("*", [])
        )
        for handler in handlers:
            try:
                result = handler(params)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.debug(
                    "Ошибка в обработчике события BiDi '%s': %s",
                    event_name,
                    self._safe_message(exc),
                )

    async def session_status(self, timeout: float = 30.0) -> dict[str, object]:
        """Возвращает статус готовности удалённой стороны к созданию сессий.

        Команда доступна по подключённому WebSocket до привязки сессии.

        Args:
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.status``, включая признак готовности ``ready``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        return await self.send_command("session.status", timeout=timeout)

    async def session_new(
        self,
        capabilities: dict[str, object] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Создаёт BiDi-only сессию и привязывает WebSocket к ней.

        Команда доступна только для подключённого непривязанного WebSocket.
        Успешный ответ сохраняет идентификатор и объявленные capabilities сессии.
        Повторный вызов после привязки запрещён.

        Args:
            capabilities: Запрошенные capabilities; ``None`` или пустой словарь
                означают ``{"alwaysMatch": {}}``.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.new``; обязательный ``sessionId`` сохраняется
            как идентификатор сессии клиента.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket уже привязан или выполняется другая
                операция ``session.new``/``session.end``.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру или не содержит
                ``sessionId``.
        """
        params: dict[str, object] = {"capabilities": capabilities or {"alwaysMatch": {}}}
        return await self.send_command("session.new", params, timeout=timeout)

    async def session_end(self, timeout: float = 5.0) -> dict[str, object]:
        """Завершает текущую BiDi-сессию и снимает привязку WebSocket.

        Требует привязанной сессии. После успешного ответа клиент терминален:
        новая сессия на этом WebSocket не создаётся, а транспорт нужно закрыть
        методом ``close()``.

        Args:
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.end``; обычно возвращается ``{}``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если сессия не привязана или выполняется другая
                операция ``session.new``/``session.end``.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        return await self.send_command("session.end", timeout=timeout)

    async def session_subscribe(
        self,
        events: list[str],
        contexts: list[str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Подписывает WebSocket на события текущей сессии.

        Args:
            events: Имена событий, на которые нужно подписаться.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.subscribe``; обычно возвращается ``{}``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        params: dict[str, object] = {"events": events}
        if contexts is not None:
            params["contexts"] = contexts
        return await self.send_command("session.subscribe", params, timeout=timeout)

    async def session_unsubscribe(
        self,
        events: list[str],
        contexts: list[str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Отписывает WebSocket от событий текущей сессии.

        Args:
            events: Имена событий, от которых нужно отписаться.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.unsubscribe``; обычно возвращается ``{}``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        params: dict[str, object] = {"events": events}
        if contexts is not None:
            params["contexts"] = contexts
        return await self.send_command("session.unsubscribe", params, timeout=timeout)

    async def browsing_context_get_tree(
        self,
        max_depth: int | None = None,
        root: str | None = None,
        timeout: float = 30.0,
    ) -> list[dict[str, object]]:
        """Возвращает дерево контекстов браузера.

        Args:
            max_depth: Максимальная глубина дерева; при ``None`` параметр не передаётся.
            root: Корневой контекст; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Список контекстов из поля ``contexts``; если поле отсутствует,
            возвращается пустой список.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру или поле
                ``contexts`` не является списком.
        """
        params: dict[str, object] = {}
        if max_depth is not None:
            params["maxDepth"] = max_depth
        if root is not None:
            params["root"] = root
        result = await self.send_command("browsingContext.getTree", params, timeout=timeout)
        contexts = result.get("contexts")
        if contexts is None:
            return []
        if not isinstance(contexts, list):
            raise BiDiProtocolError(
                "browsingContext.getTree response содержит некорректный contexts"
            )
        return [context for context in contexts if isinstance(context, dict)]

    async def browsing_context_navigate(
        self,
        context: str,
        url: str,
        wait: str = "complete",
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Выполняет переход по URL в контексте.

        Args:
            context: Идентификатор контекста браузера.
            url: Целевой URL.
            wait: Режим ожидания навигации, например ``complete`` или ``interactive``.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``browsingContext.navigate``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        params: dict[str, object] = {"context": context, "url": url, "wait": wait}
        return await self.send_command("browsingContext.navigate", params, timeout=timeout)

    async def browsing_context_create(
        self,
        type: str = "tab",
        reference_context: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Создаёт контекст вкладки или окна.

        Args:
            type: Тип контекста: ``tab`` или ``window``.
            reference_context: Идентификатор контекста, относительно которого
                создаётся новый; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``browsingContext.create``, включая идентификатор ``context``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        params: dict[str, object] = {"type": type}
        if reference_context is not None:
            params["referenceContext"] = reference_context
        return await self.send_command("browsingContext.create", params, timeout=timeout)

    async def browsing_context_close(
        self,
        context: str,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Закрывает контекст браузера.

        Args:
            context: Идентификатор закрываемого контекста.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``browsingContext.close``; обычно возвращается ``{}``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        return await self.send_command(
            "browsingContext.close", {"context": context}, timeout=timeout
        )

    async def script_evaluate(
        self,
        expression: str,
        target: dict[str, object],
        await_promise: bool = True,
        result_ownership: str = "none",
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Вычисляет JavaScript в целевом контексте.

        Args:
            expression: Выражение JavaScript для вычисления.
            target: Дескриптор цели BiDi, например ``{"context": context_id}``.
            await_promise: Ожидать ли Promise и возвращать его результат.
            result_ownership: Режим владения результатом по протоколу BiDi.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``script.evaluate`` с удалённым значением и метаданными.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        params: dict[str, object] = {
            "expression": expression,
            "target": target,
            "awaitPromise": await_promise,
            "resultOwnership": result_ownership,
        }
        return await self.send_command("script.evaluate", params, timeout=timeout)

    async def script_call_function(
        self,
        function_declaration: str,
        target: dict[str, object],
        arguments: list[dict[str, object]] | None = None,
        await_promise: bool = True,
        result_ownership: str = "none",
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Вызывает JavaScript-функцию в целевом контексте.

        Args:
            function_declaration: Объявление вызываемой функции JavaScript.
            target: Дескриптор цели BiDi, например ``{"context": context_id}``.
            arguments: Аргументы функции в формате BiDi Value; при ``None``
                параметр не передаётся.
            await_promise: Ожидать ли Promise, возвращённый функцией.
            result_ownership: Режим владения результатом по протоколу BiDi.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``script.callFunction`` с удалённым значением и метаданными.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        params: dict[str, object] = {
            "functionDeclaration": function_declaration,
            "target": target,
            "awaitPromise": await_promise,
            "resultOwnership": result_ownership,
        }
        if arguments is not None:
            params["arguments"] = arguments
        return await self.send_command("script.callFunction", params, timeout=timeout)

    async def script_add_preload_script(
        self,
        function_declaration: str,
        arguments: list[dict[str, object]] | None = None,
        contexts: list[str] | None = None,
        sandbox: str | None = None,
        timeout: float = 30.0,
    ) -> str:
        """Добавляет preload script и возвращает его идентификатор.

        Args:
            function_declaration: Объявление JavaScript-функции preload script.
            arguments: Аргументы функции в формате BiDi Value; при ``None``
                параметр не передаётся.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            sandbox: Идентификатор песочницы; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Идентификатор добавленного preload script из поля ``script``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру или не содержит
                идентификатор ``script``.
        """
        params: dict[str, object] = {"functionDeclaration": function_declaration}
        if arguments is not None:
            params["arguments"] = arguments
        if contexts is not None:
            params["contexts"] = contexts
        if sandbox is not None:
            params["sandbox"] = sandbox
        result = await self.send_command("script.addPreloadScript", params, timeout=timeout)
        script_id = result.get("script")
        if not isinstance(script_id, str) or not script_id:
            raise BiDiProtocolError("script.addPreloadScript response не содержит script")
        return script_id

    async def script_remove_preload_script(
        self,
        script: str,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Удаляет preload script.

        Args:
            script: Идентификатор удаляемого preload script.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``script.removePreloadScript``; обычно возвращается ``{}``.

        Raises:
            BiDiConnectionError: Если WebSocket не подключён или разорван.
            BiDiSessionError: Если WebSocket не привязан к сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        return await self.send_command(
            "script.removePreloadScript", {"script": script}, timeout=timeout
        )

    def _require_command_connection(
        self, method: str
    ) -> websockets.asyncio.client.ClientConnection:
        if not self.is_connected or self._ws is None:
            raise BiDiConnectionError("BiDiClient не подключён или соединение уже закрыто")
        if method in _SESSION_TRANSITIONS:
            if self._session_transition:
                raise BiDiSessionError("Другая session-операция уже выполняется")
            if method == "session.new" and self._session_bound:
                raise BiDiSessionError("WebSocket уже привязан к сессии; session.new запрещён")
            if method == "session.end" and not self._session_bound:
                raise BiDiSessionError("session.end требует привязанной WebDriver BiDi сессии")
            self._session_transition = True
        elif method not in _STATIC_COMMANDS and not self._session_bound:
            raise BiDiSessionError(
                "WebSocket WebDriver BiDi не привязан к сессии. "
                "Используйте /session/{sessionId} или сначала выполните session.new"
            )
        assert self._ws is not None
        return self._ws

    def _fail_pending_commands(self, error: BiDiError) -> None:
        pending = list(self._pending_commands.values())
        self._pending_commands.clear()
        for method, future in pending:
            if not future.done():
                if isinstance(error, BiDiConnectionError):
                    future.set_exception(
                        BiDiConnectionError(f"Команда '{method}' не завершена: {error}")
                    )
                else:
                    future.set_exception(BiDiProtocolError(str(error)))

    def _redaction_identifiers(self) -> frozenset[str]:
        return frozenset(
            identifier
            for identifier in (
                self.endpoint.session_id,
                self._session_id,
                self._redaction_session_id,
            )
            if isinstance(identifier, str) and identifier
        )

    def _safe_message(self, value: object) -> str:
        text = safe_message(value)
        for identifier in self._redaction_identifiers():
            text = re.sub(re.escape(identifier), "[REDACTED]", text, flags=re.IGNORECASE)
        return text

    @staticmethod
    def _consume_task_result(task: asyncio.Task[object]) -> None:
        if task.cancelled():
            return
        try:
            _ = task.exception()
        except asyncio.CancelledError:
            pass


__all__ = ["BiDiClient"]
