"""Домен ``session`` протокола WebDriver BiDi."""

from __future__ import annotations

from browser_stealth.bidi._protocol import CommandSender


class SessionDomain:
    """Команды управления жизненным циклом и подписками BiDi-сессии."""

    def __init__(self, sender: CommandSender) -> None:
        """Инициализирует доменный фасад ``session``.

        Args:
            sender: Объект, отправляющий команды BiDi.
        """
        self._sender = sender

    async def status(self, timeout: float = 30.0) -> dict[str, object]:
        """Возвращает статус готовности удалённой стороны к созданию сессий.

        Args:
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.status``, включая признак готовности ``ready``.
        """
        return await self._sender.send_command("session.status", timeout=timeout)

    async def new(
        self,
        capabilities: dict[str, object] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Создаёт BiDi-only сессию и привязывает транспорт к ней.

        Args:
            capabilities: Запрошенные capabilities; ``None`` или пустой словарь
                означают ``{"alwaysMatch": {}}``.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.new``, содержащий ``sessionId``.
        """
        params: dict[str, object] = {"capabilities": capabilities or {"alwaysMatch": {}}}
        return await self._sender.send_command("session.new", params, timeout=timeout)

    async def end(self, timeout: float = 5.0) -> dict[str, object]:
        """Завершает текущую BiDi-сессию и снимает привязку транспорта.

        Args:
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.end``; обычно возвращается ``{}``.
        """
        return await self._sender.send_command("session.end", timeout=timeout)

    async def subscribe(
        self,
        events: list[str],
        contexts: list[str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Подписывает транспорт на события текущей сессии.

        Args:
            events: Имена событий, на которые нужно подписаться.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.subscribe``; обычно возвращается ``{}``.
        """
        params: dict[str, object] = {"events": events}
        if contexts is not None:
            params["contexts"] = contexts
        return await self._sender.send_command("session.subscribe", params, timeout=timeout)

    async def unsubscribe(
        self,
        events: list[str],
        contexts: list[str] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Отписывает транспорт от событий текущей сессии.

        Args:
            events: Имена событий, от которых нужно отписаться.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``session.unsubscribe``; обычно возвращается ``{}``.
        """
        params: dict[str, object] = {"events": events}
        if contexts is not None:
            params["contexts"] = contexts
        return await self._sender.send_command("session.unsubscribe", params, timeout=timeout)
