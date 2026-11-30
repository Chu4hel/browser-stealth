"""Конечный автомат состояния сессии клиента WebDriver BiDi."""

from __future__ import annotations

from typing import Literal

from browser_stealth.bidi.exceptions import (
    BiDiCommandError,
    BiDiConnectionError,
    BiDiProtocolError,
    BiDiSessionError,
)

ClientState = Literal["new", "connecting", "connected", "ready", "closing", "closed"]
_STATIC_COMMANDS = frozenset({"session.status", "session.new"})
_SESSION_TRANSITIONS = frozenset({"session.new", "session.end"})


class BiDiSessionState:
    """Инкапсулирует жизненный цикл и привязку сессии ``BiDiClient``."""

    def __init__(self, initial_session_id: str | None) -> None:
        """Инициализирует начальное состояние неподключённой сессии.

        Args:
            initial_session_id: Идентификатор сессии из URL (если pre-associated).
        """
        self.state: ClientState = "new"
        self.session_id: str | None = initial_session_id
        self.redaction_session_id: str | None = initial_session_id
        self.session_bound = False
        self.session_created = False
        self.last_session_new_error_code: str | None = None
        self.session_transition = False
        self.declared_capabilities: dict[str, object] = {}

    def mark_connected(self, *, pre_associated: bool) -> None:
        """Переводит состояние в ``connected`` или ``ready`` после установки транспорта.

        Args:
            pre_associated: ``True``, если URL уже содержит ``sessionId``.
        """
        self.session_bound = pre_associated
        self.state = "ready" if pre_associated else "connected"

    def mark_closed(self) -> None:
        """Переводит сессию в терминальное состояние ``closed`` и сбрасывает привязку."""
        self.session_id = None
        self.session_bound = False
        self.state = "closed"

    def begin_command(self, method: str, *, is_connected: bool) -> None:
        """Проверяет допустимость команды в текущем состоянии и фиксирует переход.

        Args:
            method: Имя команды WebDriver BiDi.
            is_connected: Флаг активности транспорта и listener-задачи.

        Raises:
            BiDiConnectionError: Если клиент не подключён.
            BiDiSessionError: Если команда нарушает правила привязки или
                конкурирует с активным переходом ``session.new`` / ``session.end``.
        """
        if not is_connected:
            raise BiDiConnectionError("BiDiClient не подключён или соединение уже закрыто")
        if method in _SESSION_TRANSITIONS:
            if self.session_transition:
                raise BiDiSessionError("Другая session-операция уже выполняется")
            if method == "session.new" and self.session_bound:
                raise BiDiSessionError("WebSocket уже привязан к сессии; session.new запрещён")
            if method == "session.end" and not self.session_bound:
                raise BiDiSessionError("session.end требует привязанной WebDriver BiDi сессии")
            self.session_transition = True
        elif method not in _STATIC_COMMANDS and not self.session_bound:
            raise BiDiSessionError(
                "WebSocket WebDriver BiDi не привязан к сессии. "
                "Используйте /session/{sessionId} или сначала выполните session.new"
            )

    def finish_command(self, method: str, error: BaseException | None = None) -> None:
        """Завершает учёт выполнения команды и фиксирует код ошибки ``session.new``.

        Args:
            method: Имя выполненной команды.
            error: Исключение, возникшее при выполнении (если было).
        """
        if method in _SESSION_TRANSITIONS:
            self.session_transition = False
        if method == "session.new" and isinstance(error, BiDiCommandError):
            self.last_session_new_error_code = error.error_code

    def apply_command_result(self, method: str, result: dict[str, object]) -> None:
        """Применяет побочные эффекты успешных команд жизненного цикла сессии.

        Args:
            method: Имя выполненной команды.
            result: Валидированный словарь ``result`` ответа.

        Raises:
            BiDiProtocolError: Если ответ ``session.new`` не содержит ``sessionId``.
        """
        if method == "session.new":
            session_id = result.get("sessionId")
            if not isinstance(session_id, str) or not session_id:
                raise BiDiProtocolError("session.new response не содержит sessionId")
            self.session_id = session_id
            self.redaction_session_id = session_id
            self.session_bound = True
            self.session_created = True
            capabilities = result.get("capabilities")
            if isinstance(capabilities, dict):
                self.declared_capabilities = dict(capabilities)
            self.state = "ready"
        elif method == "session.end":
            self.session_id = None
            self.session_bound = False
            self.state = "closing"

    def redaction_identifiers(self, endpoint_session_id: str | None) -> frozenset[str]:
        """Возвращает набор непустых идентификаторов сессии для маскирования логов.

        Args:
            endpoint_session_id: Идентификатор сессии из исходного URL.

        Returns:
            Множество строк для редактирования.
        """
        return frozenset(
            identifier
            for identifier in (endpoint_session_id, self.session_id, self.redaction_session_id)
            if isinstance(identifier, str) and identifier
        )
