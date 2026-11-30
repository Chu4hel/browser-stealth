"""Управление процессом ОС и безопасным закрытием браузера nodriver."""

from __future__ import annotations

import asyncio
import inspect
import os
import signal
import subprocess
from collections.abc import Awaitable, Callable
from typing import Any

from browser_stealth.connection import BROWSER_DETACHED_ATTR
from browser_stealth.logging import get_logger as setup_logger

logger = setup_logger(__name__)

_REATTACHED_ATTR = "_browser_stealth_reattached"


def extract_browser_process(browser: Any) -> tuple[Any | None, int | None]:
    """Извлекает реальный процесс и PID из экземпляра ``nodriver.Browser``.

    Args:
        browser: Экземпляр ``nodriver.Browser``.

    Returns:
        Кортеж ``(process_obj, pid)``.
    """
    proc = getattr(browser, "_process", None)
    raw_pid = getattr(proc, "pid", None)
    pid = raw_pid if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else None
    if pid is None:
        fallback_pid = getattr(browser, "_process_pid", None)
        if isinstance(fallback_pid, int) and not isinstance(fallback_pid, bool):
            pid = fallback_pid
    if not isinstance(proc, (subprocess.Popen, asyncio.subprocess.Process)):
        proc = None
    return proc, pid


def is_process_running(proc: Any | None) -> bool:
    """Проверяет, работает ли ещё процесс Chromium.

    Args:
        proc: Объект процесса ``Popen`` или ``asyncio.subprocess.Process``.

    Returns:
        ``True``, если процесс активен.
    """
    if isinstance(proc, asyncio.subprocess.Process):
        return proc.returncode is None
    if isinstance(proc, subprocess.Popen):
        return proc.poll() is None
    return False


async def wait_process_exit(proc: Any | None, timeout: float) -> None:
    """Ожидает завершения процесса в пределах заданного таймаута.

    Args:
        proc: Объект процесса.
        timeout: Максимальное время ожидания в секундах.
    """
    if not is_process_running(proc):
        return
    wait_timeout = max(0.1, min(timeout, 2.0))
    if isinstance(proc, asyncio.subprocess.Process):
        await asyncio.wait_for(proc.wait(), timeout=wait_timeout)
    elif isinstance(proc, subprocess.Popen):
        await asyncio.to_thread(proc.wait, wait_timeout)


async def force_kill_process(proc: Any | None, pid: int | None) -> None:
    """Принудительно завершает процесс браузера и его дочерние процессы.

    Args:
        proc: Объект процесса ОС.
        pid: Идентификатор процесса.
    """
    if pid is not None and os.name == "nt":
        await asyncio.to_thread(
            subprocess.run,
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            check=False,
            capture_output=True,
        )
        return
    if is_process_running(proc):
        try:
            proc.kill()  # type: ignore[union-attr]
        except OSError:
            pass
    if pid is not None and os.name != "nt":
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


async def close_nodriver_browser(
    browser: Any,
    *,
    timeout: float,
    strict: bool = False,
    force_kill_fn: Callable[[Any | None, int | None], Awaitable[None]] | None = None,
) -> None:
    """Закрывает соединение с браузером, не останавливая чужой процесс.

    Args:
        browser: Экземпляр ``nodriver.Browser``.
        timeout: Максимальное время ожидания закрытия в секундах.
        strict: Пробрасывать ли ошибки и таймаут управляющей сессии.
        force_kill_fn: Опциональная функция принудительного завершения процесса.

    Raises:
        TimeoutError: Если закрытие превысило ``timeout`` в строгом режиме.
    """
    if getattr(browser, BROWSER_DETACHED_ATTR, False) is True:
        return
    if getattr(browser, _REATTACHED_ATTR, False) is True:
        close_method = getattr(browser, "aclose", None)
        if callable(close_method):
            res = close_method()
            if inspect.isawaitable(res):
                try:
                    await asyncio.wait_for(res, timeout=timeout)
                except TimeoutError:
                    if strict:
                        raise
                    logger.debug(
                        "Таймаут (%.1fс) при закрытии CDP-соединения, принудительное завершение.",
                        timeout,
                    )
                except Exception as exc:
                    if strict:
                        raise
                    logger.debug(f"Ошибка при закрытии CDP-соединения: {exc}")
        return

    kill_fn = force_kill_fn or force_kill_process
    proc, pid = extract_browser_process(browser)
    stop_error: BaseException | None = None
    stop_method = getattr(browser, "stop", None)
    if callable(stop_method):
        try:
            res = stop_method()
            if inspect.isawaitable(res):
                await asyncio.wait_for(res, timeout=timeout)
        except TimeoutError as exc:
            stop_error = exc
            logger.debug(
                "Таймаут (%.1fс) при остановке браузера nodriver, принудительное завершение.",
                timeout,
            )
        except Exception as exc:
            stop_error = exc
            logger.debug(f"Ошибка при остановке браузера nodriver: {exc}")

    if stop_error is not None:
        await kill_fn(proc, pid)
        if strict:
            raise stop_error
        return

    if is_process_running(proc):
        try:
            await wait_process_exit(proc, timeout)
        except (TimeoutError, subprocess.TimeoutExpired):
            logger.debug("Процесс nodriver не завершился после stop(), принудительное завершение.")
            await kill_fn(proc, pid)


__all__ = [
    "_REATTACHED_ATTR",
    "close_nodriver_browser",
    "extract_browser_process",
    "force_kill_process",
    "is_process_running",
    "wait_process_exit",
]
