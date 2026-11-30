"""Домен ``browsingContext`` протокола WebDriver BiDi."""

from __future__ import annotations

from browser_stealth.bidi._protocol import CommandSender
from browser_stealth.bidi.exceptions import BiDiProtocolError


class BrowsingContextDomain:
    """Команды управления вкладками, окнами и навигацией WebDriver BiDi."""

    def __init__(self, sender: CommandSender) -> None:
        """Инициализирует доменный фасад ``browsingContext``.

        Args:
            sender: Объект, отправляющий команды BiDi.
        """
        self._sender = sender

    async def get_tree(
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
            Список контекстов из поля ``contexts``; при отсутствии возвращается ``[]``.

        Raises:
            BiDiProtocolError: Если поле ``contexts`` не является списком.
        """
        params: dict[str, object] = {}
        if max_depth is not None:
            params["maxDepth"] = max_depth
        if root is not None:
            params["root"] = root
        result = await self._sender.send_command("browsingContext.getTree", params, timeout=timeout)
        contexts = result.get("contexts")
        if contexts is None:
            return []
        if not isinstance(contexts, list):
            raise BiDiProtocolError(
                "browsingContext.getTree response содержит некорректный contexts"
            )
        return [context for context in contexts if isinstance(context, dict)]

    async def navigate(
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
            wait: Режим ожидания навигации (например, ``complete`` или ``interactive``).
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``browsingContext.navigate``.
        """
        params: dict[str, object] = {"context": context, "url": url, "wait": wait}
        return await self._sender.send_command("browsingContext.navigate", params, timeout=timeout)

    async def create(
        self,
        type: str = "tab",
        reference_context: str | None = None,
        timeout: float = 30.0,
    ) -> dict[str, object]:
        """Создаёт контекст вкладки или окна.

        Args:
            type: Тип контекста: ``tab`` или ``window``.
            reference_context: Идентификатор базового контекста; при ``None`` не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``browsingContext.create``, включая идентификатор ``context``.
        """
        params: dict[str, object] = {"type": type}
        if reference_context is not None:
            params["referenceContext"] = reference_context
        return await self._sender.send_command("browsingContext.create", params, timeout=timeout)

    async def close(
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
        """
        return await self._sender.send_command(
            "browsingContext.close", {"context": context}, timeout=timeout
        )
