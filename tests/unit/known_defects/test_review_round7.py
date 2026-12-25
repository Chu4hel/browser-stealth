"""Регрессионные тесты на замечания CodeRabbit раунда 7 (PR #7)."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.antidetect._clipboard_scripts import COPY_TO_SYSTEM_CLIPBOARD_JS
from browser_stealth.antidetect.clipboard import (
    apply_clipboard_isolation,
    copy_to_system_clipboard,
)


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
