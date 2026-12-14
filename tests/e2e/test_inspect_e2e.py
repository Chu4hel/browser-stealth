"""E2E-тест инспекции реальной страницы в антидетект-браузере.

Проверяет, что snapshot/find/frames/screenshot работают не только на моках:
браузер открывает локальную страницу, модуль inspect описывает её элементы,
находит кнопку, видит вложенный фрейм и сохраняет скриншот.
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
from pathlib import Path
from urllib.parse import urlsplit

import pytest

# Локальный тестовый сервер не должен уходить в системный прокси
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

from browser_stealth import RedactionPolicy, inspect
from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.launchers.nodriver import nodriver_session, safe_get_or_open_tab
from browser_stealth.testing.server import LocalTestServer

_PAGE_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Inspect E2E</title></head>
<body>
  <h1>Проверка инспекции</h1>
  <form id="login">
    <label for="email">Почта</label>
    <input id="email" name="email" type="email" placeholder="you@example.com">
    <button id="submit" type="submit">Войти</button>
  </form>
  <a href="/catalog">Каталог</a>
  <button id="hidden" style="display:none">Скрытая кнопка</button>
  <iframe id="widget" title="Виджет" src="{frame_url}"></iframe>
</body>
</html>
"""

_FRAME_HTML = """
<!doctype html>
<html><head><meta charset="utf-8"><title>Frame</title></head>
<body><button id="frame-button">Оплатить</button></body></html>
"""


def _node_by_name(page: dict[str, object], name: str) -> dict[str, object]:
    """Возвращает первый узел снимка с заданным доступным именем."""
    nodes = page.get("nodes", [])
    assert isinstance(nodes, list)
    for node in nodes:
        if isinstance(node, dict) and node.get("name") == name:
            return node
    raise AssertionError(f"В снимке нет узла с именем {name!r}: {nodes}")


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_inspect_snapshot_find_frames_screenshot_e2e(
    tmp_path: Path,
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
) -> None:
    """Проверяет инспекцию локальной страницы в реальном браузере."""
    with LocalTestServer() as server:
        frame_url = server.serve_html("/frame", _FRAME_HTML)
        page_url = server.serve_html("/page", _PAGE_HTML.format(frame_url=frame_url))

        config = AntidetectConfig.preset_stealth_nodriver()
        async with nodriver_session(
            config=config,
            headless=True,
            proxy=e2e_proxy,
            browser_args=e2e_browser_args,
        ) as browser:
            tab = await safe_get_or_open_tab(browser, page_url, timeout=10.0)
            await config.apply_to_nodriver(tab)

            # Ждём появления кнопки после загрузки документа
            for _ in range(20):
                if await inspect.find(tab, role="button", text="Войти", limit=1):
                    break
                await asyncio.sleep(0.25)

            page = await inspect.snapshot(tab, max_nodes=100)
            assert page["title"] == "Inspect E2E"
            assert page["url"].startswith(server.url_for("/page"))
            assert page["nodes"]

            submit = _node_by_name(page, "Войти")
            assert submit["role"] == "button"
            assert submit["selector"]
            assert submit["box"][2] > 0 and submit["box"][3] > 0

            email = _node_by_name(page, "you@example.com")
            assert email["role"] == "textbox"
            assert email.get("attrs", {}).get("type") == "email"

            iframe = next(node for node in page["nodes"] if node["role"] == "iframe")
            assert "Виджет" == iframe["name"]

            assert not await inspect.find(tab, text="Скрытая кнопка")

            found = await inspect.find(tab, role="button", text="Войти")
            assert len(found) == 1
            assert found[0]["selector"] == submit["selector"]

            tree = await inspect.frames(tab)
            assert tree[0]["depth"] == 0
            assert tree[0]["url"].startswith(server.url_for("/page"))
            assert any(frame.get("depth", 0) > 0 for frame in tree)

            shot = await inspect.screenshot(tab, tmp_path / "page.png")
            shot_path = Path(shot)
            if not shot_path.is_absolute():
                shot_path = Path.cwd() / shot_path
            assert shot_path.exists()
            assert shot_path.stat().st_size > 0

            archive = await inspect.save_mhtml(tab, tmp_path / "page.mhtml")
            archive_path = Path(archive)
            if not archive_path.is_absolute():
                archive_path = Path.cwd() / archive_path
            assert archive_path.exists()
            assert archive_path.stat().st_size > 0
            assert "multipart/related" in archive_path.read_text(encoding="utf-8")


_LOGIN_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Login redaction E2E</title></head>
<body>
  <label for="password">Пароль</label>
  <input id="password" name="password" type="password" value="e2e-password-secret">
  <label for="token">Токен</label>
  <input id="token" name="token" value="e2e-token-secret">
  <label for="query">Поиск</label>
  <input id="query" name="query" value="ordinary-value">
</body>
</html>
"""


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_inspect_field_redaction_modes_e2e(
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
) -> None:
    """Проверяет скрытие, opt-in режимы и поиск живых значений в браузере."""
    password_secret = "e2e-password-secret"
    token_secret = "e2e-token-secret"
    query_secret = "e2e-query-secret"
    with LocalTestServer() as server:
        login_url = server.serve_html("/login", _LOGIN_HTML)
        page_url = f"{login_url}?token={query_secret}&safe=1"
        config = AntidetectConfig.preset_stealth_nodriver()
        async with nodriver_session(
            config=config,
            headless=True,
            proxy=e2e_proxy,
            browser_args=e2e_browser_args,
        ) as browser:
            tab = await safe_get_or_open_tab(browser, page_url, timeout=10.0)
            await config.apply_to_nodriver(tab)

            for _ in range(20):
                if await inspect.find(tab, selector="#password"):
                    break
                await asyncio.sleep(0.25)
            else:
                pytest.fail("Login-страница не загрузилась")

            hidden = await inspect.snapshot(tab)
            hidden_json = json.dumps(hidden)
            assert hidden["url"].startswith(login_url)
            assert query_secret not in hidden["url"]
            for secret in (password_secret, token_secret, query_secret, "ordinary-value"):
                assert secret not in hidden_json
            hidden_password = next(
                node for node in hidden["nodes"] if node["selector"] == "#password"
            )
            assert hidden_password["text"] == "[HIDDEN]"
            assert hidden_password["attrs"]["value"] == "[HIDDEN]"

            redacted = await inspect.snapshot(
                tab, redaction_policy=RedactionPolicy(field_mode="redacted")
            )
            redacted_json = json.dumps(redacted)
            assert password_secret not in redacted_json
            assert token_secret not in redacted_json
            assert query_secret not in redacted_json
            assert "ordinary-value" in redacted_json

            exposed = await inspect.snapshot(
                tab, redaction_policy=RedactionPolicy(field_mode="all")
            )
            exposed_json = json.dumps(exposed)
            assert password_secret in exposed_json
            assert token_secret in exposed_json
            assert query_secret not in exposed_json

            found = await inspect.find(tab, text=password_secret)
            assert len(found) == 1
            assert found[0]["selector"] == "#password"
            assert found[0]["text"] == "[HIDDEN]"
            assert password_secret not in json.dumps(found)

            parsed = urlsplit(hidden["url"])
            assert "token=" in parsed.query
            assert query_secret not in parsed.query


_SHOT_HTML = """
<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><title>Shot E2E</title>
<style>
  body { margin: 0; }
  #badge { position: absolute; left: 30px; top: 40px; width: 100px; height: 50px;
           background: linear-gradient(90deg, #000, #fff); }
  #canvas { position: absolute; left: 200px; top: 40px; width: 60px; height: 60px; }
</style></head>
<body>
  <div id="badge">1234</div>
  <canvas id="canvas" width="60" height="60"></canvas>
  <script>
    const ctx = document.getElementById('canvas').getContext('2d');
    let offset = 0;
    function draw() {
      ctx.fillStyle = '#fff';
      ctx.fillRect(0, 0, 60, 60);
      ctx.fillStyle = '#000';
      ctx.fillRect(offset % 60, 10, 10, 40);
      offset += 4;
      requestAnimationFrame(draw);
    }
    draw();
  </script>
</body>
</html>
"""


def _png_size(path: Path) -> tuple[int, int]:
    """Читает ширину и высоту PNG из заголовка IHDR."""
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_inspect_screenshot_selector_scale_burst_e2e(
    tmp_path: Path,
    e2e_proxy: str | None,
    e2e_browser_args: list[str],
) -> None:
    """Проверяет обрезку, масштаб, заморозку и серию кадров в браузере."""
    with LocalTestServer() as server:
        page_url = server.serve_html("/shot", _SHOT_HTML)
        config = AntidetectConfig.preset_stealth_nodriver()
        async with nodriver_session(
            config=config,
            headless=True,
            proxy=e2e_proxy,
            browser_args=e2e_browser_args,
        ) as browser:
            tab = await safe_get_or_open_tab(browser, page_url, timeout=10.0)
            await config.apply_to_nodriver(tab)
            for _ in range(20):
                if await inspect.find(tab, selector="#badge"):
                    break
                await asyncio.sleep(0.25)

            badge = await inspect.screenshot(tab, tmp_path / "badge.png", selector="#badge")
            assert _png_size(Path(badge)) == (104, 54)

            doubled = await inspect.screenshot(
                tab, tmp_path / "badge-2x.png", selector="#badge", scale=2
            )
            assert _png_size(Path(doubled)) == (208, 108)

            await inspect.screenshot(
                tab, tmp_path / "badge-frozen.png", selector="#badge", freeze=True
            )
            assert await tab.evaluate("typeof window.__browserStealthShotFreeze") == "undefined"

            frames = await inspect.burst(
                tab,
                frames=3,
                interval=0.1,
                path=tmp_path / "canvas.png",
                selector="#canvas",
            )
            assert [_png_size(Path(frame)) for frame in frames] == [(64, 64)] * 3
            assert len({Path(frame).read_bytes() for frame in frames}) > 1
