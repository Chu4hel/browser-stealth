"""Регрессионные тесты на дефекты, найденные код-ревью версии 0.8.0.

Каждый тест описывает ожидаемое (правильное) поведение и помечен
``xfail(strict=False)``, пока соответствующий дефект не исправлен: тесты не
ломают CI и автоматически превращаются в XPASS после исправления.

Ссылки в reason указывают на файл и строки, зафиксированные в отчёте ревью.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from browser_stealth.antidetect.core import get_client_hints
from browser_stealth.fingerprint.chromium_cpp import _safe_extract_zip
from browser_stealth.humanize import _actions_helpers as helpers
from browser_stealth.profiles.storage import _normalize_save_path
from browser_stealth.proxy.extension import ChromeProxyExtension
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.testing.assertions import assert_valid_price
from browser_stealth.testing.session import LiveBrowserSession
from browser_stealth.testing.snapshot import SnapshotRecorder


@pytest.mark.xfail(
    strict=False,
    reason="P1 antidetect/core.py:40-47 — iPhone UA матчится раньше как macOS",
)
def test_client_hints_detects_ios_platform() -> None:
    """iPhone User-Agent должен давать platform='iOS' и mobile=True."""
    ua = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    )

    hints = get_client_hints(ua)

    assert hints["platform"] == "iOS"
    assert hints["mobile"] is True


@pytest.mark.xfail(
    strict=False,
    reason="P1 fingerprint/chromium_cpp.py:249-252 — проверка префикса обходится соседним каталогом",
)
def test_safe_extract_zip_rejects_sibling_prefix_traversal(tmp_path: Path) -> None:
    """Архив с путём ../staging-evil/evil.txt выходит из dest и должен отклоняться."""
    archive = tmp_path / "payload.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../staging-evil/evil.txt", "evil")
    dest = tmp_path / "staging"
    dest.mkdir()

    with pytest.raises(RuntimeError):
        _safe_extract_zip(archive, dest)


@pytest.mark.xfail(
    strict=False,
    reason=(
        "P0 proxy/extension.py:131-140 — обратный слэш пароля не экранируется "
        "в JS-строке background.js"
    ),
)
def test_proxy_extension_escapes_password_backslash(tmp_path: Path) -> None:
    """Обратный слэш в пароле должен попадать в JS-строку как экранированная пара."""
    proxy = ProxyConfig(
        protocol="http",
        host="127.0.0.1",
        port=8080,
        username="user",
        password="a\\b",
    )
    extension = ChromeProxyExtension(
        proxy,
        output_dir=tmp_path / "ext",
        register_lifecycle_cleanup=False,
    )

    extension.generate()
    background = (tmp_path / "ext" / "background.js").read_text(encoding="utf-8")

    assert 'password: "a\\\\b"' in background


@pytest.mark.xfail(
    strict=False,
    reason="P1 profiles/storage.py:91-95 — with_suffix подменяет расширение чужого файла",
)
def test_normalize_save_path_does_not_replace_foreign_extension() -> None:
    """Суффикс .chprofile дописывается, а не подменяет чужое расширение."""
    normalized = _normalize_save_path(Path("backup/profile.old"))

    assert normalized == Path("backup/profile.old.chprofile")


@pytest.mark.xfail(
    strict=False,
    reason="P2 testing/assertions.py:120-127 — формат 1.499,50 разбирается как 1.499",
)
def test_assert_valid_price_parses_european_thousands() -> None:
    """Европейская запись 1.499,50 — это 1499.50 и проходит порог 1000."""
    assert_valid_price("1.499,50", min_value=1000.0)


@pytest.mark.xfail(
    strict=False,
    reason="P1 proxy/models.py:18 — пароль ProxyConfig попадает в repr/str",
)
def test_proxy_config_repr_hides_password() -> None:
    """repr и str ProxyConfig не должны раскрывать пароль."""
    proxy = ProxyConfig(host="127.0.0.1", port=8080, username="u", password="s3cr3t-value")

    assert "s3cr3t-value" not in repr(proxy)
    assert "s3cr3t-value" not in str(proxy)


@pytest.mark.xfail(
    strict=False,
    reason="P3 testing/snapshot.py:56-57 — имя снапшота с .. выходит из snapshot_dir",
)
def test_snapshot_recorder_rejects_path_traversal(tmp_path: Path) -> None:
    """Путь снапшота с '..' не должен разрешаться за пределами snapshot_dir."""
    recorder = SnapshotRecorder(tmp_path / "snaps")

    resolved = recorder._resolve_path("../../outside").resolve()

    assert resolved.is_relative_to(recorder.snapshot_dir)


def test_live_session_keeps_custom_user_data_dir(tmp_path: Path) -> None:
    """Каталог, переданный пользователем, не должен удаляться при cleanup."""
    profile_dir = tmp_path / "my-profile"
    profile_dir.mkdir()
    (profile_dir / "marker.txt").write_text("keep", encoding="utf-8")
    session = LiveBrowserSession(
        browser_name="chromium",
        user_data_dir=profile_dir,
        auto_cleanup_dir=True,
    )

    session.cleanup()

    assert profile_dir.exists()
    assert (profile_dir / "marker.txt").read_text(encoding="utf-8") == "keep"


def test_live_session_removes_own_temp_user_data_dir() -> None:
    """Временный каталог, созданный сессией, удаляется при cleanup."""
    session = LiveBrowserSession(browser_name="chromium")
    profile_dir = session.user_data_dir
    assert profile_dir.exists()

    session.cleanup()

    assert not profile_dir.exists()


class _MissingElementPage:
    """Мок Playwright-страницы без элемента и с признаком focus."""

    def focus(self) -> None:
        """Метод-маркер, чтобы страница классифицировалась как Playwright."""

    async def query_selector(self, selector: str) -> None:
        """Всегда сообщает, что элемент не найден."""


@pytest.mark.xfail(
    strict=False,
    reason="P0 humanize/_actions_helpers.py:277,290 — отсутствие элемента даёт клик по (100, 100)",
)
@pytest.mark.asyncio
async def test_missing_element_does_not_fallback_to_corner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отсутствующий элемент не должен превращаться в координаты (100, 100)."""
    monkeypatch.setattr(helpers, "_ensure_playwright", lambda: None)
    page = _MissingElementPage()

    coords, bounds = await helpers._resolve_async_element_box_and_coordinates(page, "#missing")

    assert coords != (100, 100)
    assert bounds is None


def _json_response(found: bool, **overrides: Any) -> str:
    """Создаёт JSON-ответ детектора капчи для мок-вкладки."""
    payload: dict[str, Any] = {"found": found, "loaded": False, "src": "", "data_url": ""}
    payload.update(overrides)
    return json.dumps(payload)
