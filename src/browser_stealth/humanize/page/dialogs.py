"""Автоматическая обработка нативных браузерных JS-диалогов.

Предотвращает зависание автоматизации при появлении диалогов ``beforeunload``,
``alert``, ``confirm`` и ``prompt``, которые находятся вне DOM страницы и
блокируют дальнейшие команды CDP/Playwright.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

from browser_stealth.logging import get_logger

logger = get_logger(__name__)

_INSTALLED_ATTR = "_bs_auto_dialog_handler_installed"
_PAGE_ENABLED_ATTR = "_bs_auto_dialog_page_enabled"
_ENABLE_TASK_ATTR = "_bs_auto_dialog_enable_task"
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


def _is_mock_like(target: Any) -> bool:
    """Определяет тестовый мок без импорта ``unittest.mock`` в прод-код."""
    return type(target).__module__.startswith("unittest.mock")


def _is_nodriver_target(target: Any) -> bool:
    """Определяет, является ли объект вкладкой nodriver с CDP-обработчиками."""
    if _is_mock_like(target):
        own_attrs = vars(target)
        if getattr(target, "_is_nodriver", False) is True:
            return True
        if "add_handler" in own_attrs or "send" in own_attrs:
            return True
        if "on" in own_attrs:
            return False
    return callable(getattr(target, "add_handler", None)) and callable(
        getattr(target, "send", None)
    )


def _is_playwright_target(target: Any) -> bool:
    """Определяет, является ли объект страницей Playwright."""
    if _is_mock_like(target):
        own_attrs = vars(target)
        if "on" in own_attrs:
            return True
        if "add_handler" in own_attrs or "send" in own_attrs:
            return False
    return callable(getattr(target, "on", None))


def _resolve_enabled_types(
    *,
    handle_beforeunload: bool,
    handle_alert: bool,
    handle_confirm: bool,
    handle_prompt: bool,
) -> frozenset[str]:
    """Собирает множество типов диалогов, подлежащих автообработке."""
    enabled: set[str] = set()
    if handle_beforeunload:
        enabled.add("beforeunload")
    if handle_alert:
        enabled.add("alert")
    if handle_confirm:
        enabled.add("confirm")
    if handle_prompt:
        enabled.add("prompt")
    return frozenset(enabled)


def _attach_nodriver_handler(
    tab: Any,
    *,
    accept: bool,
    prompt_text: str,
    enabled_types: frozenset[str],
    browser: Any = None,
) -> bool:
    """Подписывается на CDP-событие JavascriptDialogOpening для вкладки nodriver."""
    try:
        from nodriver.cdp import page as cdp_page
    except ImportError as exc:
        logger.debug(
            "Не удалось импортировать nodriver.cdp.page для автообработки диалогов: %s", exc
        )
        return False

    event_cls = getattr(cdp_page, "JavascriptDialogOpening", None)
    handle_cmd = getattr(cdp_page, "handle_java_script_dialog", None)
    if event_cls is None or not callable(handle_cmd):
        logger.debug("CDP API JavascriptDialogOpening недоступно в nodriver.cdp.page")
        return False

    async def _on_nodriver_dialog(event: Any, conn: Any = None) -> None:
        raw_type = getattr(event, "type_", None)
        dialog_type = str(getattr(raw_type, "value", raw_type) or "").lower()
        if dialog_type and dialog_type not in enabled_types:
            return

        kwargs: dict[str, Any] = {"accept": accept}
        if dialog_type == "prompt" and accept:
            kwargs["prompt_text"] = prompt_text

        sender = conn if conn is not None and callable(getattr(conn, "send", None)) else tab
        try:
            await sender.send(handle_cmd(**kwargs))
            return
        except Exception as exc:
            owner = browser or getattr(sender, "browser", None) or getattr(tab, "browser", None)
            if owner is not None:
                seen: set[int] = {id(sender)}
                candidates = list(getattr(owner, "tabs", ()) or ())
                for candidate in candidates:
                    if candidate is None or id(candidate) in seen:
                        continue
                    seen.add(id(candidate))
                    if not callable(getattr(candidate, "send", None)):
                        continue
                    try:
                        await asyncio.wait_for(candidate.send(handle_cmd(**kwargs)), timeout=1.5)
                        return
                    except Exception as candidate_exc:
                        logger.debug(
                            "Попытка обработать диалог на другой вкладке завершилась ошибкой: %s",
                            candidate_exc,
                        )
                        continue
            logger.debug(
                "Не удалось обработать нативный диалог %s на вкладке nodriver: %s",
                dialog_type or "unknown",
                exc,
            )

    tab.add_handler(event_cls, _on_nodriver_dialog)
    try:
        setattr(tab, _INSTALLED_ATTR, True)
    except Exception:
        pass

    page_enable_cmd = getattr(cdp_page, "enable", None)
    if (
        inspect.isgeneratorfunction(page_enable_cmd)
        and getattr(tab, _PAGE_ENABLED_ATTR, False) is not True
    ):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:

            async def _enable_page_domain() -> None:
                try:
                    await tab.send(page_enable_cmd())
                    try:
                        setattr(tab, _PAGE_ENABLED_ATTR, True)
                    except Exception:
                        pass
                except Exception as exc:
                    logger.debug("Не удалось выполнить Page.enable на вкладке nodriver: %s", exc)

            task = loop.create_task(_enable_page_domain())
            _BACKGROUND_TASKS.add(task)
            task.add_done_callback(_BACKGROUND_TASKS.discard)
            try:
                setattr(tab, _ENABLE_TASK_ATTR, task)
            except Exception:
                pass

    return True


def _attach_playwright_handler(
    page: Any,
    *,
    accept: bool,
    prompt_text: str,
    enabled_types: frozenset[str],
) -> bool:
    """Регистрирует обработчик события dialog на странице Playwright."""

    async def _on_playwright_dialog(dialog: Any) -> None:
        dialog_type = str(getattr(dialog, "type", "") or "").lower()
        if dialog_type and dialog_type not in enabled_types:
            return

        try:
            if accept:
                if dialog_type == "prompt" and prompt_text:
                    await dialog.accept(prompt_text)
                else:
                    await dialog.accept()
            else:
                await dialog.dismiss()
        except Exception as exc:
            logger.debug(
                "Не удалось обработать нативный диалог %s на странице Playwright: %s",
                dialog_type or "unknown",
                exc,
            )

    page.on("dialog", _on_playwright_dialog)
    try:
        setattr(page, _INSTALLED_ATTR, True)
    except Exception:
        pass
    return True


def enable_auto_dialog_handler(
    target: Any,
    *,
    accept: bool = True,
    prompt_text: str = "",
    handle_beforeunload: bool = True,
    handle_alert: bool = True,
    handle_confirm: bool = True,
    handle_prompt: bool = True,
    browser: Any = None,
) -> bool:
    """Подключает идемпотентный автообработчик нативных JS-диалогов к вкладке или странице.

    Поддерживает вкладки ``nodriver.Tab`` (через CDP ``Page.javascriptDialogOpening``)
    и страницы Playwright ``Page`` (через ``page.on("dialog", ...)``). Повторный
    вызов для уже настроенного объекта не дублирует обработчики.

    Args:
        target: Вкладка ``nodriver.Tab`` или страница Playwright ``Page``.
        accept: Подтверждать ли диалог (``True`` — принять/выйти, ``False`` — отклонить).
        prompt_text: Текст ответа для ``prompt`` при ``accept=True``.
        handle_beforeunload: Обрабатывать ли диалог закрытия/ухода со страницы.
        handle_alert: Обрабатывать ли ``window.alert``.
        handle_confirm: Обрабатывать ли ``window.confirm``.
        handle_prompt: Обрабатывать ли ``window.prompt``.

    Returns:
        ``True``, если обработчик был установлен при этом вызове, иначе ``False``.
    """
    if target is None:
        return False
    if getattr(target, _INSTALLED_ATTR, False) is True:
        return False

    enabled_types = _resolve_enabled_types(
        handle_beforeunload=handle_beforeunload,
        handle_alert=handle_alert,
        handle_confirm=handle_confirm,
        handle_prompt=handle_prompt,
    )
    if not enabled_types:
        return False

    if _is_nodriver_target(target):
        return _attach_nodriver_handler(
            target,
            accept=accept,
            prompt_text=prompt_text,
            enabled_types=enabled_types,
            browser=browser,
        )

    if _is_playwright_target(target):
        return _attach_playwright_handler(
            target,
            accept=accept,
            prompt_text=prompt_text,
            enabled_types=enabled_types,
        )

    return False


async def async_enable_auto_dialog_handler(
    target: Any,
    *,
    accept: bool = True,
    prompt_text: str = "",
    handle_beforeunload: bool = True,
    handle_alert: bool = True,
    handle_confirm: bool = True,
    handle_prompt: bool = True,
    browser: Any = None,
) -> bool:
    """Асинхронно подключает автообработчик диалогов и гарантирует ``Page.enable()`` в nodriver.

    Args:
        target: Вкладка nodriver или страница Playwright.
        accept: Принимать диалог (``True``) или отклонять (``False``).
        prompt_text: Текст, который вводится в ``prompt`` перед принятием.
        handle_beforeunload: Обрабатывать ли ``beforeunload``.
        handle_alert: Обрабатывать ли ``alert``.
        handle_confirm: Обрабатывать ли ``confirm``.
        handle_prompt: Обрабатывать ли ``prompt``.
        browser: Экземпляр браузера nodriver для установки общего обработчика.

    Returns:
        ``True``, если обработчик был установлен при этом вызове, иначе ``False``.
    """
    installed = enable_auto_dialog_handler(
        target,
        accept=accept,
        prompt_text=prompt_text,
        handle_beforeunload=handle_beforeunload,
        handle_alert=handle_alert,
        handle_confirm=handle_confirm,
        handle_prompt=handle_prompt,
        browser=browser,
    )
    if target is not None and _is_nodriver_target(target):
        try:
            from nodriver.cdp import page as cdp_page

            page_enable_cmd = getattr(cdp_page, "enable", None)
            if inspect.isgeneratorfunction(page_enable_cmd):
                await target.send(page_enable_cmd())
                try:
                    setattr(target, _PAGE_ENABLED_ATTR, True)
                except Exception:
                    pass
        except Exception as exc:
            logger.debug("Не удалось выполнить Page.enable на вкладке nodriver: %s", exc)
    return installed


__all__ = ["async_enable_auto_dialog_handler", "enable_auto_dialog_handler"]
