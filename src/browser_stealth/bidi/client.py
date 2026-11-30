"""Клиент протокола WebDriver BiDi на основе асинхронного транспорта."""

from __future__ import annotations

import asyncio
import json

from browser_stealth.bidi._domains import BrowsingContextDomain, ScriptDomain, SessionDomain
from browser_stealth.bidi._events import BiDiEventBus, EventHandler
from browser_stealth.bidi._protocol import (
    decode_command_response,
    parse_bidi_message,
    redact_session_identifiers,
)
from browser_stealth.bidi._state import BiDiSessionState
from browser_stealth.bidi.endpoint import parse_bidi_url, redact_bidi_url
from browser_stealth.bidi.exceptions import (
    BiDiConnectionError,
    BiDiError,
    BiDiProtocolError,
    BiDiSessionError,
    BiDiTimeoutError,
)
from browser_stealth.bidi.transport import (
    BiDiTransport,
    BiDiTransportFactory,
    connect_websockets_transport,
)
from browser_stealth.connection import is_browser_connection_error
from browser_stealth.logging import get_logger as setup_logger

logger = setup_logger(__name__)

_CLOSE_TIMEOUT = 5.0


class BiDiClient:
    """Асинхронный клиент WebDriver BiDi с композицией доменных фасадов.

    Клиент можно подключить один раз. После ``close()`` или успешного
    ``session.end()`` он терминален и не подлежит повторному использованию.
    """

    def __init__(
        self,
        ws_url: str,
        *,
        transport_factory: BiDiTransportFactory | None = None,
    ) -> None:
        """Инициализирует неподключённый клиент.

        Args:
            ws_url: Стандартный BiDi URL ``/session`` или ``/session/{sessionId}``.
            transport_factory: Фабрика создания транспорта (по умолчанию ``websockets``).

        Raises:
            ValueError: Если URL не является корректным WebDriver BiDi endpoint.
        """
        self.endpoint = parse_bidi_url(ws_url)
        self.ws_url = self.endpoint.url
        self._transport_factory: BiDiTransportFactory = (
            transport_factory or connect_websockets_transport
        )
        self._transport: BiDiTransport | None = None
        self._command_id = 0
        self._pending_commands: dict[int, tuple[str, asyncio.Future[dict[str, object]]]] = {}
        self._listen_task: asyncio.Task[None] | None = None
        self._lifecycle_lock = asyncio.Lock()
        self._session_state = BiDiSessionState(self.endpoint.session_id)

        self.events = BiDiEventBus()
        self.session = SessionDomain(self)
        self.browsing_context = BrowsingContextDomain(self)
        self.script = ScriptDomain(self)

    @property
    def is_connected(self) -> bool:
        """Проверяет активность транспорта и работу listener-задачи."""
        if self._session_state.state not in {"connected", "ready"} or self._transport is None:
            return False
        if self._transport.is_closed():
            return False
        return self._listen_task is not None and not self._listen_task.done()

    @property
    def session_id(self) -> str | None:
        """Возвращает идентификатор привязанной сессии."""
        return self._session_state.session_id

    @property
    def session_bound(self) -> bool:
        """Проверяет, что транспорт подтверждённо связан с сессией."""
        return self._session_state.session_bound

    @property
    def declared_capabilities(self) -> dict[str, object]:
        """Возвращает копию метаданных, объявленных созданной сессией."""
        return dict(self._session_state.declared_capabilities)

    @property
    def session_created(self) -> bool:
        """Проверяет, что сессия создана этим клиентом."""
        return self._session_state.session_created

    @property
    def last_session_new_error_code(self) -> str | None:
        """Возвращает код ошибки последней неуспешной команды ``session.new``."""
        return self._session_state.last_session_new_error_code

    def redaction_identifiers(self) -> frozenset[str]:
        """Возвращает идентификаторы сессии, подлежащие маскированию в логах.

        Returns:
            Множество непустых идентификаторов сессии.
        """
        return self._session_state.redaction_identifiers(self.endpoint.session_id)

    def safe_message(self, value: object) -> str:
        """Формирует безопасное сообщение об ошибке без идентификаторов сессии.

        Args:
            value: Исходное исключение или текст.

        Returns:
            Строка с замаскированными идентификаторами сессии.
        """
        return redact_session_identifiers(value, self.redaction_identifiers())

    async def connect(self) -> None:
        """Устанавливает транспортное соединение с BiDi endpoint.

        Raises:
            BiDiConnectionError: Если соединение установить не удалось.
            BiDiSessionError: Если клиент уже был закрыт или используется повторно.
            ImportError: Если пакет ``websockets`` не установлен.
        """
        async with self._lifecycle_lock:
            if self.is_connected:
                return
            if self._session_state.state != "new":
                raise BiDiSessionError("Закрытый BiDiClient нельзя подключить повторно")

            self._session_state.state = "connecting"
            try:
                transport = await self._transport_factory(self.ws_url)
            except BaseException:
                self._session_state.state = "closed"
                raise

            self._transport = transport
            self._session_state.mark_connected(pre_associated=self.endpoint.is_pre_associated)
            try:
                self._listen_task = asyncio.create_task(self._listen_loop(transport))
            except Exception:
                self._transport = None
                self._session_state.mark_closed()
                await transport.close()
                raise
            logger.debug("Установлено соединение WebDriver BiDi с %s", redact_bidi_url(self.ws_url))

    async def close(self) -> None:
        """Идемпотентно закрывает транспорт и завершает жизненный цикл клиента."""
        async with self._lifecycle_lock:
            if self._session_state.state == "closed":
                return

            self._session_state.state = "closing"
            transport = self._transport
            listen_task = self._listen_task
            self._transport = None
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
                    if transport is not None:
                        try:
                            async with asyncio.timeout(_CLOSE_TIMEOUT):
                                await transport.close()
                        except Exception as exc:
                            logger.debug(
                                "Ошибка закрытия WebSocket BiDi: %s", self.safe_message(exc)
                            )
                finally:
                    self._session_state.mark_closed()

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
            BiDiSessionError: Если команда несовместима с текущим состоянием сессии.
            BiDiTimeoutError: Если истёк общий таймаут отправки и ожидания ответа.
            BiDiCommandError: Если браузер вернул ошибку команды.
            BiDiProtocolError: Если ответ имеет некорректную структуру.
        """
        self._session_state.begin_command(method, is_connected=self.is_connected)
        transport = self._transport
        assert transport is not None

        self._command_id += 1
        command_id = self._command_id
        payload: dict[str, object] = {
            "id": command_id,
            "method": method,
            "params": params or {},
        }
        future: asyncio.Future[dict[str, object]] = asyncio.get_running_loop().create_future()
        self._pending_commands[command_id] = (method, future)

        command_error: BaseException | None = None
        try:
            async with asyncio.timeout(timeout):
                await transport.send(json.dumps(payload))
                return await future
        except TimeoutError as err:
            raise BiDiTimeoutError(
                f"Превышен таймаут {timeout}с ожидания команды '{method}' (id={command_id})"
            ) from err
        except asyncio.CancelledError:
            future.cancel()
            raise
        except Exception as exc:
            command_error = exc
            if isinstance(exc, BiDiError):
                raise
            if is_browser_connection_error(exc) or transport.is_closed():
                raise BiDiConnectionError(
                    f"Соединение WebDriver BiDi разорвано при выполнении '{method}': "
                    f"{self.safe_message(exc)}"
                ) from exc
            raise
        finally:
            self._pending_commands.pop(command_id, None)
            self._session_state.finish_command(method, command_error)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                _ = future.exception()

    async def _listen_loop(self, transport: BiDiTransport) -> None:
        """Принимает входящие сообщения до закрытия транспорта."""
        try:
            async for raw_message in transport:
                try:
                    data = parse_bidi_message(raw_message)
                    await self._dispatch_message(data)
                except BiDiProtocolError as exc:
                    self._fail_pending_commands(exc)
                    logger.debug(
                        "Некорректное сообщение WebDriver BiDi: %s", self.safe_message(exc)
                    )
                except Exception as exc:
                    logger.debug("Ошибка при обработке сообщения BiDi: %s", self.safe_message(exc))
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug(
                "WebSocket BiDi соединение завершено с ошибкой: %s", self.safe_message(exc)
            )
        finally:
            self._fail_pending_commands(
                BiDiConnectionError("WebSocket WebDriver BiDi закрыт до получения ответа")
            )
            if self._transport is transport:
                self._transport = None
            if self._listen_task is asyncio.current_task():
                self._listen_task = None
            self._session_state.mark_closed()

    async def _dispatch_message(self, message: dict[str, object]) -> None:
        """Сопоставляет ответ с командой либо публикует событие в шину."""
        command_id = message.get("id")
        if "id" in message and (not isinstance(command_id, int) or isinstance(command_id, bool)):
            self._fail_pending_commands(
                BiDiProtocolError("Command response содержит некорректный id")
            )
            return

        if isinstance(command_id, int):
            pending = self._pending_commands.pop(command_id, None)
            if pending is not None:
                method, future = pending
                if future.done():
                    return
                try:
                    result = decode_command_response(message)
                    self._session_state.apply_command_result(method, result)
                except BiDiError as exc:
                    future.set_exception(exc)
                    return
                future.set_result(result)
                return

        if message.get("type") == "event" or isinstance(message.get("method"), str):
            event_method = message.get("method")
            raw_params = message.get("params")
            params = raw_params if isinstance(raw_params, dict) else {}
            await self.events.emit(
                str(event_method) if event_method else "",
                params,
                format_error=self.safe_message,
            )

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

    @staticmethod
    def _consume_task_result(task: asyncio.Task[object]) -> None:
        if task.cancelled():
            return
        try:
            _ = task.exception()
        except asyncio.CancelledError:
            pass


__all__ = ["BiDiClient", "EventHandler"]
