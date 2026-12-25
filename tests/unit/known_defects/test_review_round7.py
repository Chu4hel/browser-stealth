"""Регрессионные тесты на замечания CodeRabbit раунда 7 (PR #7)."""

from __future__ import annotations

import json
import shutil
import subprocess
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect._clipboard_scripts import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
)
from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
    get_isolated_clipboard_text,
    set_isolated_clipboard_text,
)


def _run_hook_in_node(prelude: str = "") -> dict[str, bool]:
    """Выполняет установку JS-хука в Node дважды и возвращает результат."""
    hook_src = INSTALL_CLIPBOARD_HOOK_JS.replace("__BS_SYSTEM_COPY_GRANT__", "test-grant")
    script = (
        "global.window = {};\n"
        + prelude
        + "\nconst src = "
        + json.dumps(hook_src)
        + ";\n"
        + "const first = eval(src);\n"
        + "const second = eval(src);\n"
        + "console.log(JSON.stringify({"
        + "first: first === true, second: second === true, "
        + "installed: window.__clipboardHookInstalled === true, "
        + "ready: window.__clipboardHookReady === true"
        + "}));\n"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    parsed: dict[str, bool] = json.loads(proc.stdout)
    return parsed


def test_clipboard_hook_retry_after_partial_install_returns_false() -> None:
    """Повторный запуск хука после частичного сбоя не подтверждает готовность."""
    if shutil.which("node") is None:
        pytest.skip("Node.js недоступен")
    prelude = (
        "Object.defineProperty(window, '__bsEnableSystemCopyMenu', "
        "{ value: () => true, configurable: false, writable: false });"
    )
    result = _run_hook_in_node(prelude)
    assert result == {"first": False, "second": False, "installed": False, "ready": False}


def test_clipboard_hook_success_marks_ready_once() -> None:
    """Успешная установка хука выставляет готовность и подтверждается повторно."""
    if shutil.which("node") is None:
        pytest.skip("Node.js недоступен")
    result = _run_hook_in_node()
    assert result == {"first": True, "second": True, "installed": True, "ready": True}


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_refuses_unregistered_target() -> None:
    """Незарегистрированная страница не получает запись в системный буфер."""
    page = MagicMock()
    del page.send
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=True)

    assert await copy_to_system_clipboard(page, "секрет") is False
    page.evaluate.assert_not_called()


@pytest.mark.asyncio
async def test_copy_to_system_clipboard_refuses_after_failed_isolation() -> None:
    """После неудачной установки изоляции запись в системный буфер запрещена."""
    page = MagicMock()
    del page.send
    del page.execute_cdp_cmd
    del page.execute_script
    page.add_init_script = AsyncMock()
    page.evaluate = AsyncMock(return_value=False)

    assert await apply_clipboard_isolation(page) is False
    page.evaluate.reset_mock()
    assert await copy_to_system_clipboard(page, "секрет") is False
    page.evaluate.assert_not_called()


def test_copy_to_system_clipboard_js_requires_isolation_token() -> None:
    """JS-скрипт не вызывает непомеченный Clipboard API без токена изоляции."""
    assert "navigator.clipboard" not in COPY_TO_SYSTEM_CLIPBOARD_JS
    assert "__bsCopyToSystemClipboard" in COPY_TO_SYSTEM_CLIPBOARD_JS
    assert "return false;" in COPY_TO_SYSTEM_CLIPBOARD_JS


def _make_selenium_driver(execute_script_result: object) -> MagicMock:
    driver = MagicMock()
    del driver.send
    del driver.evaluate
    del driver.add_init_script
    driver.execute_cdp_cmd = MagicMock()
    driver.execute_script = MagicMock(return_value=execute_script_result)
    return driver


@pytest.mark.asyncio
async def test_selenium_hook_install_wraps_script_in_return() -> None:
    """Установка хука в Selenium возвращает hookReady через return."""
    driver = _make_selenium_driver(True)

    assert await apply_clipboard_isolation(driver) is True
    script = driver.execute_script.call_args.args[0]
    assert script.startswith("return ")
    assert script.rstrip().endswith(";")


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [False, None])
async def test_selenium_hook_install_failure_does_not_grant_token(result: object) -> None:
    """Без подтверждения hookReady в Selenium токен не выдаётся."""
    driver = _make_selenium_driver(result)

    assert await apply_clipboard_isolation(driver) is False
    assert await copy_to_system_clipboard(driver, "секрет") is False


@pytest.mark.asyncio
async def test_selenium_isolated_clipboard_scripts_wrap_in_return() -> None:
    """Изолированный буфер в Selenium возвращает значения скриптов."""
    driver = MagicMock()
    del driver.evaluate
    driver.execute_script = MagicMock(return_value=True)

    assert await set_isolated_clipboard_text(driver, "секрет") is True
    assert driver.execute_script.call_args.args[0].startswith("return ")

    driver.execute_script = MagicMock(return_value="секрет")
    assert await get_isolated_clipboard_text(driver) == "секрет"
    assert driver.execute_script.call_args.args[0].startswith("return ")
