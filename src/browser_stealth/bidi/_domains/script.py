"""Домен ``script`` протокола WebDriver BiDi."""

from __future__ import annotations

from browser_stealth.bidi._protocol import CommandSender
from browser_stealth.bidi.exceptions import BiDiProtocolError


class ScriptDomain:
    """Команды выполнения JavaScript и управления preload-скриптами."""

    def __init__(self, sender: CommandSender) -> None:
        """Инициализирует доменный фасад ``script``.

        Args:
            sender: Объект, отправляющий команды BiDi.
        """
        self._sender = sender

    async def evaluate(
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
        """
        params: dict[str, object] = {
            "expression": expression,
            "target": target,
            "awaitPromise": await_promise,
            "resultOwnership": result_ownership,
        }
        return await self._sender.send_command("script.evaluate", params, timeout=timeout)

    async def call_function(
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
            arguments: Аргументы функции в формате BiDi Value; при ``None`` не передаётся.
            await_promise: Ожидать ли Promise, возвращённый функцией.
            result_ownership: Режим владения результатом по протоколу BiDi.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Результат ``script.callFunction`` с удалённым значением и метаданными.
        """
        params: dict[str, object] = {
            "functionDeclaration": function_declaration,
            "target": target,
            "awaitPromise": await_promise,
            "resultOwnership": result_ownership,
        }
        if arguments is not None:
            params["arguments"] = arguments
        return await self._sender.send_command("script.callFunction", params, timeout=timeout)

    async def add_preload_script(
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
            arguments: Аргументы функции в формате BiDi Value; при ``None`` не передаётся.
            contexts: Идентификаторы контекстов; при ``None`` параметр не передаётся.
            sandbox: Идентификатор песочницы; при ``None`` параметр не передаётся.
            timeout: Общий таймаут отправки и ожидания ответа в секундах.

        Returns:
            Идентификатор добавленного preload script из поля ``script``.

        Raises:
            BiDiProtocolError: Если ответ не содержит непустой идентификатор ``script``.
        """
        params: dict[str, object] = {"functionDeclaration": function_declaration}
        if arguments is not None:
            params["arguments"] = arguments
        if contexts is not None:
            params["contexts"] = contexts
        if sandbox is not None:
            params["sandbox"] = sandbox
        result = await self._sender.send_command("script.addPreloadScript", params, timeout=timeout)
        script_id = result.get("script")
        if not isinstance(script_id, str) or not script_id:
            raise BiDiProtocolError("script.addPreloadScript response не содержит script")
        return script_id

    async def remove_preload_script(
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
        """
        return await self._sender.send_command(
            "script.removePreloadScript", {"script": script}, timeout=timeout
        )
