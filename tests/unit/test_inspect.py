"""Тесты read-only инспекции страницы (browser_stealth.inspect)."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
import subprocess
import sys
import traceback
from types import SimpleNamespace

import pytest

from browser_stealth.exceptions import InspectionError
from browser_stealth.inspect import (
    async_find_cascade,
    audit_selectors,
    burst,
    capture_page_snapshot_mhtml,
    collect_page_failure_context,
    find,
    frames,
    save_mhtml,
    screenshot,
    snapshot,
)
from browser_stealth.inspect._collect import _JS_COLLECT, coerce_payload
from browser_stealth.inspect._nodes import normalize_attrs, normalize_box, normalize_node
from browser_stealth.redaction import RedactionPolicy

RAW_PAYLOAD = {
    "url": "https://example.com/login",
    "title": "Вход",
    "viewport": {"width": 1280, "height": 720, "scrollX": 0, "scrollY": 15},
    "total": 3,
    "truncated": False,
    "nodes": [
        {
            "tag": "BUTTON",
            "role": "button",
            "name": "Войти",
            "text": "Войти",
            "selector": "#login",
            "attrs": {"id": "login", "type": "submit", "data-track": "1"},
            "box": [10, 20, 100, 30],
            "visible": True,
            "enabled": True,
        },
        {
            "tag": "input",
            "role": "textbox",
            "name": "Почта",
            "text": "",
            "selector": "form > input:nth-child(2)",
            "attrs": {"placeholder": "Почта", "name": "email"},
            "box": None,
            "visible": True,
            "enabled": True,
        },
        {
            "tag": "a",
            "role": "link",
            "name": "Забыли пароль?",
            "text": "Забыли пароль?",
            "selector": "a:nth-child(3)",
            "attrs": {"href": "/reset"},
            "box": [10, 60, 120, 20],
            "visible": True,
            "enabled": False,
        },
    ],
}

SECRET_PAYLOAD = {
    "url": "https://user:url-secret@example.com/login?token=query-secret&safe=ok#fragment-secret",
    "title": "Login token=title-secret",
    "viewport": {"width": 1280, "height": 720},
    "total": 9,
    "truncated": False,
    "nodes": [
        {
            "tag": "input",
            "role": "textbox",
            "name": "Пароль",
            "text": "password-secret",
            "selector": "#password",
            "attrs": {
                "id": "password",
                "name": "password",
                "type": "password",
                "value": "password-secret",
                "autocomplete": "current-password",
            },
        },
        {
            "tag": "input",
            "role": "textbox",
            "name": "API key",
            "text": "api-secret",
            "selector": "#apiKey",
            "attrs": {"id": "apiKey", "name": "apiKey", "value": "api-secret"},
        },
        {
            "tag": "input",
            "role": "searchbox",
            "name": "Поиск",
            "text": "ordinary-value",
            "selector": "#query",
            "attrs": {"name": "query", "value": "ordinary-value", "placeholder": "Поиск"},
        },
        {
            "tag": "textarea",
            "role": "textbox",
            "name": "Заметки",
            "text": "textarea-secret",
            "selector": "#notes",
            "attrs": {"name": "notes", "value": "textarea-secret"},
        },
        {
            "tag": "select",
            "role": "combobox",
            "name": "ordinary-option",
            "text": "ordinary-option",
            "selector": "#environment",
            "attrs": {"name": "environment", "value": "staging"},
        },
        {
            "tag": "div",
            "role": "div",
            "name": "editable-secret",
            "text": "editable-secret",
            "selector": "div:nth-child(6)",
            "attrs": {"contenteditable": "true"},
        },
        {
            "tag": "input",
            "role": "button",
            "name": "Отправить",
            "text": "Отправить",
            "selector": "#submit",
            "attrs": {"type": "submit", "value": "Отправить"},
        },
        {
            "tag": "iframe",
            "role": "iframe",
            "name": "https://frame-user:frame-secret@example.com/embed?token=frame-query#frame-fragment",
            "selector": "#widget",
            "attrs": {
                "src": "https://frame-user:frame-secret@example.com/embed?token=frame-query#frame-fragment"
            },
        },
        {
            "tag": "a",
            "role": "link",
            "name": "Ссылка token=link-secret",
            "text": "Ссылка token=link-secret",
            "selector": "a:nth-child(9)",
            "attrs": {"href": "/go?api_key=href-secret&safe=1#fragment-secret"},
        },
    ],
}


class FakeTab:
    """Вкладка, возвращающая заранее заданный ответ и запоминающая скрипты."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.scripts: list[str] = []
        self.kwargs: list[dict[str, object]] = []

    async def evaluate(self, script: str, **kwargs: object) -> object:
        """Запоминает и возвращает подготовленный результат."""
        self.scripts.append(script)
        self.kwargs.append(kwargs)
        return self.result


def test_coerce_payload_accepts_dict_json_and_pairs() -> None:
    """Проверяет приведение разных форматов ответа evaluate к словарю."""
    assert coerce_payload({"nodes": []}) == {"nodes": []}
    assert coerce_payload(json.dumps({"nodes": []})) == {"nodes": []}
    assert coerce_payload([["url", "https://example.com"], ["total", 1]]) == {
        "url": "https://example.com",
        "total": 1,
    }
    assert coerce_payload(None) is None
    assert coerce_payload("не json") is None
    assert coerce_payload(42) is None


def test_coerce_payload_unwraps_nested_cdp_remote_objects() -> None:
    """Проверяет разворачивание вложенных CDP-обёрток в ответе evaluate."""
    wrapped = {
        "type": "object",
        "value": [
            ["url", {"type": "string", "value": "https://example.com"}],
            [
                "nodes",
                {
                    "type": "array",
                    "value": [
                        {
                            "type": "object",
                            "value": [
                                ["tag", {"type": "string", "value": "button"}],
                                [
                                    "box",
                                    {
                                        "type": "array",
                                        "value": [
                                            {"type": "number", "value": 1},
                                            {"type": "number", "value": 2},
                                        ],
                                    },
                                ],
                            ],
                        }
                    ],
                },
            ],
        ],
    }

    payload = coerce_payload(wrapped)

    assert payload is not None
    assert payload["url"] == "https://example.com"
    assert payload["nodes"][0]["tag"] == "button"
    assert payload["nodes"][0]["box"] == [1, 2]
    assert coerce_payload({"type": "string", "value": "просто строка"}) is None


def test_normalize_node_filters_attributes_and_skips_empty() -> None:
    """Проверяет отбрасывание неизвестных атрибутов и пустых полей."""
    node = normalize_node(
        {
            "tag": "A",
            "role": "LINK",
            "name": "  Каталог ",
            "text": "",
            "selector": "a",
            "attrs": {"href": "/catalog", "onclick": "steal()", "title": " "},
            "box": [0, 0, 10, 10],
            "visible": True,
            "enabled": True,
        }
    )

    assert node is not None
    assert node["tag"] == "a"
    assert node["role"] == "link"
    assert node["name"] == "Каталог"
    assert "text" not in node
    assert node["attrs"] == {"href": "/catalog"}
    assert node["box"] == [0, 0, 10, 10]


def test_normalize_helpers_reject_bad_values() -> None:
    """Проверяет устойчивость нормализаторов к мусорным значениям."""
    assert normalize_attrs("нет") == {}
    assert normalize_attrs({"id": None, "href": " "}) == {}
    assert normalize_box("1,2,3,4") is None
    assert normalize_box([1, 2, 3]) is None
    assert normalize_box(["1.4", 2, "3", 4.6]) == [1, 2, 3, 5]
    assert normalize_node({"tag": ""}) is None
    assert normalize_node("button") is None


@pytest.mark.asyncio
async def test_snapshot_returns_normalized_page() -> None:
    """Проверяет публичный формат снимка и фильтрацию узлов."""
    tab = FakeTab(json.dumps(RAW_PAYLOAD))

    page = await snapshot(tab, max_nodes=10)

    assert page["url"] == "https://example.com/login"
    assert page["title"] == "Вход"
    assert page["viewport"] == {"width": 1280, "height": 720, "scrollX": 0, "scrollY": 15}
    assert page["total"] == 3
    assert page["truncated"] is False
    assert [node["role"] for node in page["nodes"]] == ["button", "textbox", "link"]
    assert page["nodes"][0]["attrs"] == {"id": "login", "type": "submit"}
    assert "box" not in page["nodes"][1]  # некорректная рамка отбрасывается
    assert page["nodes"][1]["attrs"] == {"placeholder": "Почта", "name": "email"}


@pytest.mark.asyncio
async def test_snapshot_passes_options_to_javascript() -> None:
    """Проверяет, что параметры снимка попадают в вызов evaluate."""
    tab = FakeTab(RAW_PAYLOAD)

    await snapshot(tab, max_nodes=7, include_hidden=True, text_limit=40)

    script = tab.scripts[0]
    assert '"maxNodes": 7' in script
    assert '"includeHidden": true' in script
    assert '"textLimit": 40' in script


@pytest.mark.asyncio
async def test_snapshot_rejects_unusable_tab_and_bad_payload() -> None:
    """Проверяет исключения при отсутствии evaluate и некорректном ответе."""
    with pytest.raises(InspectionError):
        await snapshot(object())

    with pytest.raises(InspectionError):
        await snapshot(FakeTab(None))

    with pytest.raises(InspectionError):
        await snapshot(FakeTab("не json"))


@pytest.mark.asyncio
async def test_snapshot_wraps_evaluate_failure_and_timeout() -> None:
    """Проверяет превращение ошибок браузера в InspectionError."""

    class BrokenTab:
        async def evaluate(self, script: str) -> object:
            raise RuntimeError("CDP отвалился")

    with pytest.raises(InspectionError, match="CDP отвалился"):
        await snapshot(BrokenTab())

    class SlowTab:
        async def evaluate(self, script: str) -> object:
            await asyncio.sleep(1)
            return {}

    with pytest.raises(InspectionError, match="Таймаут"):
        await snapshot(SlowTab(), timeout=0.01)


@pytest.mark.asyncio
async def test_snapshot_hides_field_values_and_sanitizes_urls_by_default() -> None:
    """Проверяет, что secret sentinel не попадает в JSON и repr снимка."""
    page = await snapshot(FakeTab(SECRET_PAYLOAD))

    serialized = json.dumps(page, ensure_ascii=False)
    for sentinel in (
        "password-secret",
        "api-secret",
        "ordinary-value",
        "textarea-secret",
        "ordinary-option",
        "editable-secret",
        "url-secret",
        "query-secret",
        "fragment-secret",
        "title-secret",
        "frame-secret",
        "frame-query",
        "frame-fragment",
        "link-secret",
        "href-secret",
    ):
        assert sentinel not in serialized
        assert sentinel not in repr(page)

    nodes = page["nodes"]
    assert nodes[0]["name"] == "Пароль"
    assert nodes[0]["text"] == "[HIDDEN]"
    assert nodes[0]["attrs"]["value"] == "[HIDDEN]"
    assert nodes[2]["name"] == "Поиск"
    assert nodes[2]["text"] == "[HIDDEN]"
    assert nodes[2]["attrs"]["value"] == "[HIDDEN]"
    assert nodes[4]["name"] == "[HIDDEN]"
    assert nodes[4]["text"] == "[HIDDEN]"
    assert nodes[5]["name"] == "[HIDDEN]"
    assert nodes[5]["text"] == "[HIDDEN]"
    assert nodes[6]["name"] == "Отправить"
    assert nodes[6]["attrs"]["value"] == "Отправить"
    assert page["url"] == "https://example.com/login?token=%5BREDACTED%5D&safe=ok"
    assert nodes[7]["name"] == "https://example.com/embed?token=%5BREDACTED%5D"
    assert nodes[7]["attrs"]["src"] == nodes[7]["name"]
    assert nodes[8]["attrs"]["href"] == "/go?api_key=%5BREDACTED%5D&safe=1"


@pytest.mark.asyncio
async def test_snapshot_redacted_mode_preserves_unrecognized_values() -> None:
    """Проверяет opt-in режим с маскировкой только распознанных секретов."""
    page = await snapshot(
        FakeTab(SECRET_PAYLOAD),
        redaction_policy=RedactionPolicy(field_mode="redacted"),
    )

    nodes = page["nodes"]
    assert nodes[0]["text"] == "[REDACTED]"
    assert nodes[0]["attrs"]["value"] == "[REDACTED]"
    assert nodes[1]["text"] == "[REDACTED]"
    assert nodes[1]["attrs"]["value"] == "[REDACTED]"
    assert nodes[2]["text"] == "ordinary-value"
    assert nodes[2]["attrs"]["value"] == "ordinary-value"
    assert nodes[3]["text"] == "[REDACTED]"
    assert nodes[4]["text"] == "ordinary-option"
    assert nodes[4]["name"] == "ordinary-option"
    assert nodes[5]["text"] == "editable-secret"
    assert nodes[5]["name"] == "editable-secret"
    assert nodes[6]["name"] == "Отправить"
    assert "frame-secret" not in json.dumps(nodes[7])
    assert "href-secret" not in json.dumps(nodes[8])


@pytest.mark.asyncio
async def test_snapshot_all_mode_only_exposes_field_values() -> None:
    """Проверяет, что unsafe режим не отключает редактирование URL и текста."""
    page = await snapshot(
        FakeTab(SECRET_PAYLOAD),
        redaction_policy=RedactionPolicy(field_mode="all"),
    )

    nodes = page["nodes"]
    assert nodes[0]["text"] == "password-secret"
    assert nodes[0]["attrs"]["value"] == "password-secret"
    assert nodes[1]["text"] == "api-secret"
    assert nodes[3]["text"] == "textarea-secret"
    assert nodes[4]["name"] == "ordinary-option"
    assert nodes[5]["name"] == "editable-secret"
    assert "url-secret" not in page["url"]
    assert "query-secret" not in page["url"]
    assert "title-secret" not in page["title"]
    assert "link-secret" not in nodes[8]["text"]
    assert "href-secret" not in nodes[8]["attrs"]["href"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["token", "cookie", "authorization", "apiKey", "api-key", "api_key"]
)
async def test_snapshot_redacted_mode_masks_sensitive_field_names(name: str) -> None:
    """Проверяет распознавание чувствительных имён полей без учёта регистра."""
    secret = "field-secret"
    payload = {
        "url": "https://example.com",
        "nodes": [
            {
                "tag": "input",
                "name": name,
                "text": secret,
                "attrs": {"name": name, "value": secret},
            }
        ],
    }

    page = await snapshot(FakeTab(payload), redaction_policy=RedactionPolicy(field_mode="redacted"))

    assert page["nodes"][0]["text"] == "[REDACTED]"
    assert page["nodes"][0]["attrs"]["value"] == "[REDACTED]"


@pytest.mark.asyncio
async def test_snapshot_evaluate_error_does_not_chain_raw_secret() -> None:
    """Проверяет безопасное сообщение и отсутствие сырого контекста исключения."""
    secret = "cdp-secret"

    class BrokenTab:
        async def evaluate(self, script: str) -> object:
            raise RuntimeError(f"CDP token={secret}")

    with pytest.raises(InspectionError) as exc_info:
        await snapshot(BrokenTab())

    assert "CDP" in str(exc_info.value)
    assert "token=[REDACTED]" in str(exc_info.value)
    assert exc_info.value.__context__ is None
    rendered = "".join(traceback.format_exception(exc_info.value))
    assert secret not in rendered


@pytest.mark.asyncio
async def test_find_matches_raw_values_before_redaction() -> None:
    """Проверяет, что поиск использует исходное значение, а результат безопасен."""
    hidden = await find(FakeTab(SECRET_PAYLOAD), text="password-secret")
    assert len(hidden) == 1
    assert hidden[0]["text"] == "[HIDDEN]"
    assert hidden[0]["attrs"]["value"] == "[HIDDEN]"

    redacted = await find(
        FakeTab(SECRET_PAYLOAD),
        text="ordinary-value",
        redaction_policy=RedactionPolicy(field_mode="redacted"),
    )
    assert len(redacted) == 1
    assert redacted[0]["text"] == "ordinary-value"

    exposed = await find(
        FakeTab(SECRET_PAYLOAD),
        text="api-secret",
        redaction_policy=RedactionPolicy(field_mode="all"),
    )
    assert len(exposed) == 1
    assert exposed[0]["text"] == "api-secret"


@pytest.mark.asyncio
async def test_find_filters_by_text_role_and_limit() -> None:
    """Проверяет текстовый и ролевой фильтры, регистр и лимит."""
    tab = FakeTab(RAW_PAYLOAD)

    by_text = await find(tab, text="ВОЙТИ")
    assert [node["name"] for node in by_text] == ["Войти"]
    assert {node["role"] for node in by_text} == {"button"}

    by_role = await find(tab, role="LINK")
    assert [node["name"] for node in by_role] == ["Забыли пароль?"]

    exact = await find(tab, text="Войти", exact=True)
    assert len(exact) == 1

    limited = await find(tab, text="а", limit=1)
    assert len(limited) == 1


@pytest.mark.asyncio
async def test_find_uses_custom_selector_and_validates_args() -> None:
    """Проверяет передачу селектора и ошибки на пустой запрос."""
    tab = FakeTab(RAW_PAYLOAD)

    await find(tab, selector="#login-form", text="Войти")
    assert "#login-form" in tab.scripts[0]

    with pytest.raises(ValueError):
        await find(tab)

    with pytest.raises(ValueError):
        await find(tab, text="x", limit=-1)

    assert await find(tab, text="x", limit=0) == []


@pytest.mark.asyncio
async def test_find_returns_empty_list_without_matches() -> None:
    """Проверяет отсутствие совпадений без исключения."""
    tab = FakeTab(RAW_PAYLOAD)

    assert await find(tab, text="Купить") == []


class FakeScreenshotTab:
    """Вкладка с запоминанием аргументов save_screenshot."""

    def __init__(self, result: object = "auto") -> None:
        self.result = result
        self.calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def save_screenshot(self, *args: object, **kwargs: object) -> object:
        """Запоминает параметры снимка."""
        self.calls.append((args, kwargs))
        return self.result


@pytest.mark.asyncio
async def test_screenshot_delegates_options(tmp_path) -> None:
    """Проверяет параметры сохранения и создание директории."""
    tab = FakeScreenshotTab("/tmp/page.png")
    target = tmp_path / "shots" / "page.png"

    saved = await screenshot(tab, target, full_page=True, image_format="jpeg")

    assert saved == "/tmp/page.png"
    args, kwargs = tab.calls[0]
    assert args[0] == str(target)
    assert kwargs == {"format": "jpeg", "full_page": True, "as_base64": False}
    assert target.parent.is_dir()


@pytest.mark.asyncio
async def test_screenshot_defaults_and_errors() -> None:
    """Проверяет путь auto и исключения для неподдерживаемой вкладки."""
    tab = FakeScreenshotTab("/tmp/auto.png")
    await screenshot(tab)
    assert tab.calls[0][0][0] == "auto"

    with pytest.raises(InspectionError):
        await screenshot(object())

    with pytest.raises(InspectionError):
        await screenshot(FakeScreenshotTab(None))


@pytest.mark.asyncio
async def test_screenshot_timeout_is_wrapped() -> None:
    """Проверяет таймаут асинхронного снимка."""

    class SlowTab:
        async def save_screenshot(self, *args: object, **kwargs: object) -> str:
            await asyncio.sleep(1)
            return "late.png"

    with pytest.raises(InspectionError, match="Таймаут"):
        await screenshot(SlowTab(), timeout=0.01)


PNG = b"\x89PNG\r\n\x1a\npicture"
PNG_B64 = base64.b64encode(PNG).decode("ascii")
RECT = {"x": 10.0, "y": 20.0, "width": 120.0, "height": 40.0}


def _fake_cdp_session() -> SimpleNamespace:
    """Создаёт CDP-сессию Playwright с записью команд."""
    sent: list[tuple[str, dict[str, object]]] = []
    state = SimpleNamespace(sent=sent, detached=False)

    async def send(method: str, params: dict[str, object]) -> dict[str, str]:
        sent.append((method, params))
        return {"data": PNG_B64}

    async def detach() -> None:
        state.detached = True

    state.send = send
    state.detach = detach
    return state


def _fake_context(session: SimpleNamespace) -> SimpleNamespace:
    """Создаёт контекст Playwright с фабрикой CDP-сессий."""
    pages: list[object] = []

    async def new_cdp_session(page: object) -> SimpleNamespace:
        pages.append(page)
        return session

    return SimpleNamespace(pages=pages, new_cdp_session=new_cdp_session)


class FakeNodriverTab:
    """nodriver-вкладка с подменой evaluate и записью CDP-команд."""

    def __init__(
        self,
        *,
        rect: dict[str, float] | None = None,
        payload: str = PNG_B64,
    ) -> None:
        self.rect = rect
        self.payload = payload
        self.events: list[tuple[str, object]] = []

    async def evaluate(self, expression: str) -> object:
        """Отдаёт заранее заданные ответы и запоминает порядок вызовов."""
        if "window.__browserStealthShotFreeze = " in expression:
            self.events.append(("freeze", None))
            return True
        if "delete window.__browserStealthShotFreeze" in expression:
            self.events.append(("thaw", None))
            return True
        if "document.querySelector" in expression:
            self.events.append(("selector", expression))
            return json.dumps(self.rect) if self.rect is not None else None
        if "scrollWidth" in expression:
            self.events.append(("document", None))
            return json.dumps({"x": 0.0, "y": 0.0, "width": 1200.0, "height": 2400.0})
        self.events.append(("viewport", None))
        return json.dumps({"x": 0.0, "y": 0.0, "width": 1024.0, "height": 768.0})

    async def send(self, command: object) -> str:
        """Запоминает параметры CDP-команды и возвращает base64-снимок."""
        payload = next(iter(command))
        self.events.append(("cdp", payload["params"]))
        return self.payload

    async def save_screenshot(self, *args: object, **kwargs: object) -> str:
        """Заглушка штатного снимка: тесты проверяют CDP-путь."""
        raise AssertionError("штатный save_screenshot не должен вызываться")


class FakePlaywrightPage:
    """Страница Playwright с подменой evaluate и screenshot."""

    def __init__(
        self,
        *,
        rect: dict[str, float] | None = None,
        image: bytes = PNG,
        session: SimpleNamespace | None = None,
        error: BaseException | None = None,
        delay: float = 0.0,
    ) -> None:
        self.rect = rect
        self.image = image
        self.error = error
        self.delay = delay
        self.context = _fake_context(session) if session is not None else None
        self.events: list[tuple[str, object]] = []

    async def evaluate(self, expression: str, arg: object = None) -> object:
        """Отдаёт заранее заданные ответы и запоминает порядок вызовов."""
        if "window.__browserStealthShotFreeze = " in expression:
            self.events.append(("freeze", None))
            return True
        if "delete window.__browserStealthShotFreeze" in expression:
            self.events.append(("thaw", None))
            return True
        if "document.querySelector" in expression:
            self.events.append(("selector", arg))
            return json.dumps(self.rect) if self.rect is not None else None
        if "scrollWidth" in expression:
            self.events.append(("document", None))
            return json.dumps({"x": 0.0, "y": 0.0, "width": 1200.0, "height": 2400.0})
        self.events.append(("viewport", None))
        return json.dumps({"x": 0.0, "y": 0.0, "width": 1024.0, "height": 768.0})

    async def screenshot(self, **kwargs: object) -> bytes:
        """Запоминает опции Playwright и отдаёт заранее заданные байты."""
        self.events.append(("screenshot", kwargs))
        if self.error is not None:
            raise self.error
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.image


@pytest.mark.asyncio
async def test_playwright_simple_screenshot_returns_base64() -> None:
    """Проверяет снимок Playwright без пути: base64 и штатные опции."""
    page = FakePlaywrightPage()

    result = await screenshot(page)

    assert result == PNG_B64
    _, options = page.events[0]
    assert options == {
        "type": "png",
        "full_page": False,
        "caret": "hide",
        "timeout": 15000.0,
    }


@pytest.mark.asyncio
async def test_playwright_full_page_uses_document_rect() -> None:
    """Проверяет полный кадр Playwright по границам документа."""
    page = FakePlaywrightPage()

    await screenshot(page, full_page=True)

    _, options = next(event for event in page.events if event[0] == "screenshot")
    assert options["clip"] == {"x": 0.0, "y": 0.0, "width": 1200.0, "height": 2400.0}
    assert options["full_page"] is False


@pytest.mark.asyncio
async def test_playwright_selector_clip_writes_file(tmp_path) -> None:
    """Проверяет обрезку по селектору и запись файла для Playwright."""
    page = FakePlaywrightPage(rect=dict(RECT))
    target = tmp_path / "shots" / "captcha.png"

    saved = await screenshot(page, target, selector="#captcha", full_page=True)

    assert saved == str(target)
    assert target.read_bytes() == PNG
    selector_event = next(event for event in page.events if event[0] == "selector")
    assert selector_event[1] == "#captcha"
    _, options = next(event for event in page.events if event[0] == "screenshot")
    assert options["clip"] == RECT
    assert options["full_page"] is False


@pytest.mark.asyncio
async def test_playwright_clip_validation() -> None:
    """Проверяет отказ от некорректных прямоугольников и их сочетаний."""
    page = FakePlaywrightPage(rect=dict(RECT))

    with pytest.raises(ValueError, match="clip"):
        await screenshot(page, clip=(-1, 0, 10, 10))
    with pytest.raises(ValueError, match="Ширина и высота"):
        await screenshot(page, clip=(0, 0, 0, 10))
    with pytest.raises(ValueError, match="selector"):
        await screenshot(page, selector="#captcha", clip=(0, 0, 10, 10))
    with pytest.raises(ValueError, match="Формат"):
        await screenshot(page, image_format="gif")
    with pytest.raises(ValueError, match="Масштаб"):
        await screenshot(page, scale=0)


@pytest.mark.asyncio
async def test_selector_missing_raises() -> None:
    """Проверяет понятную ошибку, когда элемент не найден."""
    page = FakePlaywrightPage(rect=None)

    with pytest.raises(InspectionError, match="не найден"):
        await screenshot(page, selector="#missing")


@pytest.mark.asyncio
async def test_playwright_scale_uses_cdp() -> None:
    """Проверяет масштаб через CDP и закрытие сессии."""
    session = _fake_cdp_session()
    page = FakePlaywrightPage(session=session)

    result = await screenshot(page, clip=(1, 2, 30, 40), scale=2)

    assert result == PNG_B64
    method, params = session.sent[0]
    assert method == "Page.captureScreenshot"
    assert params["captureBeyondViewport"] is True
    assert params["clip"] == {"x": 1.0, "y": 2.0, "width": 30.0, "height": 40.0, "scale": 2.0}
    assert session.detached is True
    assert page.context.pages == [page]


@pytest.mark.asyncio
async def test_playwright_scale_without_cdp_raises() -> None:
    """Проверяет ошибку масштаба, когда у страницы нет CDP-сессии."""
    page = FakePlaywrightPage()

    with pytest.raises(InspectionError, match="Chromium"):
        await screenshot(page, clip=(0, 0, 10, 10), scale=2)


@pytest.mark.asyncio
async def test_nodriver_clip_uses_cdp() -> None:
    """Проверяет обрезку nodriver-вкладки через CDP без записи на диск."""
    tab = FakeNodriverTab(rect=dict(RECT))

    result = await screenshot(tab, selector="#captcha")

    assert result == PNG_B64
    _, params = next(event for event in tab.events if event[0] == "cdp")
    assert params["format"] == "png"
    assert params["captureBeyondViewport"] is True
    assert params["clip"] == {**RECT, "scale": 1.0}
    assert "#captcha" in str(next(event for event in tab.events if event[0] == "selector")[1])


@pytest.mark.asyncio
async def test_nodriver_full_page_scale_uses_document_rect() -> None:
    """Проверяет полный кадр с масштабом по размерам документа."""
    tab = FakeNodriverTab()

    result = await screenshot(tab, full_page=True, scale=2, as_base64=True)

    assert result == PNG_B64
    _, params = next(event for event in tab.events if event[0] == "cdp")
    assert params["clip"] == {"x": 0.0, "y": 0.0, "width": 1200.0, "height": 2400.0, "scale": 2.0}
    assert params["captureBeyondViewport"] is True


@pytest.mark.asyncio
async def test_freeze_runs_before_capture_and_thaws_after() -> None:
    """Проверяет порядок заморозки и восстановления анимаций."""
    page = FakePlaywrightPage()

    await screenshot(page, freeze=True)

    assert [event[0] for event in page.events] == ["freeze", "screenshot", "thaw"]


@pytest.mark.asyncio
async def test_freeze_thaws_when_capture_fails() -> None:
    """Проверяет восстановление анимаций даже при ошибке снимка."""
    page = FakePlaywrightPage(error=RuntimeError("boom"))

    with pytest.raises(InspectionError, match="Не удалось сделать снимок"):
        await screenshot(page, freeze=True)

    assert [event[0] for event in page.events] == ["freeze", "screenshot", "thaw"]


@pytest.mark.asyncio
async def test_burst_writes_numbered_frames(tmp_path) -> None:
    """Проверяет серию кадров с суффиксами и однократный расчёт границ."""
    page = FakePlaywrightPage(rect=dict(RECT))
    target = tmp_path / "captcha.png"

    frames = await burst(page, frames=3, interval=0, path=target, selector="#captcha")

    assert frames == [
        str(tmp_path / "captcha-01.png"),
        str(tmp_path / "captcha-02.png"),
        str(tmp_path / "captcha-03.png"),
    ]
    assert [frame.read_bytes() for frame in tmp_path.glob("captcha-*.png")] == [PNG, PNG, PNG]
    assert sum(1 for event in page.events if event[0] == "selector") == 1
    assert sum(1 for event in page.events if event[0] == "screenshot") == 3


@pytest.mark.asyncio
async def test_burst_base64_and_freeze_once() -> None:
    """Проверяет base64-кадры и однократную заморозку на всю серию."""
    page = FakePlaywrightPage()

    frames = await burst(page, frames=2, interval=0, clip=(0, 0, 10, 10), freeze=True)

    assert frames == [PNG_B64, PNG_B64]
    assert [event[0] for event in page.events] == [
        "freeze",
        "screenshot",
        "screenshot",
        "thaw",
    ]


@pytest.mark.asyncio
async def test_burst_validates_arguments() -> None:
    """Проверяет границы количества кадров, интервала и масштаба."""
    page = FakePlaywrightPage()

    with pytest.raises(ValueError, match="Количество кадров"):
        await burst(page, frames=0)
    with pytest.raises(ValueError, match="Количество кадров"):
        await burst(page, frames=101)
    with pytest.raises(ValueError, match="Интервал"):
        await burst(page, frames=2, interval=-1)
    with pytest.raises(ValueError, match="Формат"):
        await burst(page, frames=2, image_format="webp")


@pytest.mark.asyncio
async def test_playwright_screenshot_timeout_is_wrapped() -> None:
    """Проверяет таймаут снимка Playwright."""
    page = FakePlaywrightPage(delay=1)

    with pytest.raises(InspectionError, match="Таймаут"):
        await screenshot(page, timeout=0.01)


class FakeMhtmlTab:
    """Вкладка с запоминанием CDP-команд и подменой результата."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[object] = []

    async def send(self, cdp_obj: object) -> object:
        """Запоминает CDP-команду и возвращает заданный результат."""
        self.calls.append(cdp_obj)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.mark.asyncio
async def test_save_mhtml_writes_archive(tmp_path, monkeypatch) -> None:
    """Проверяет отправку CDP-команды и запись архива с созданием директории."""
    monkeypatch.setattr(
        "browser_stealth.inspect._mhtml._capture_snapshot_command",
        lambda: ("capture_snapshot", {"format_": "mhtml"}),
    )
    tab = FakeMhtmlTab("From: <Saved by Blink>\r\nSubject: Тест")
    target = tmp_path / "archives" / "page.mhtml"

    saved = await save_mhtml(tab, target)

    assert saved == str(target)
    assert tab.calls == [("capture_snapshot", {"format_": "mhtml"})]
    raw = target.read_bytes()
    assert raw.startswith(b"From: <Saved by Blink>\r\n")
    assert b"\r\r\n" not in raw


@pytest.mark.asyncio
async def test_save_mhtml_accepts_cdp_object_and_dict(tmp_path, monkeypatch) -> None:
    """Проверяет извлечение данных из объекта и словаря CDP."""
    monkeypatch.setattr(
        "browser_stealth.inspect._mhtml._capture_snapshot_command",
        lambda: ("capture_snapshot", {"format_": "mhtml"}),
    )
    object_tab = FakeMhtmlTab(SimpleNamespace(data="From: object"))
    dict_tab = FakeMhtmlTab({"data": "From: dict"})
    object_path = tmp_path / "object.mhtml"
    dict_path = tmp_path / "dict.mhtml"

    await save_mhtml(object_tab, object_path)
    await save_mhtml(dict_tab, dict_path)

    assert object_path.read_text(encoding="utf-8") == "From: object"
    assert dict_path.read_text(encoding="utf-8") == "From: dict"


@pytest.mark.asyncio
async def test_save_mhtml_errors(tmp_path, monkeypatch) -> None:
    """Проверяет ошибки для неподдерживаемой вкладки, пустого ответа и сбоя CDP."""
    monkeypatch.setattr(
        "browser_stealth.inspect._mhtml._capture_snapshot_command",
        lambda: ("capture_snapshot", {"format_": "mhtml"}),
    )

    with pytest.raises(InspectionError, match="send"):
        await save_mhtml(object(), tmp_path / "no-send.mhtml")

    with pytest.raises(InspectionError, match="пустой"):
        await save_mhtml(FakeMhtmlTab(""), tmp_path / "empty.mhtml")

    with pytest.raises(InspectionError, match="CDP отвалился"):
        await save_mhtml(
            FakeMhtmlTab(RuntimeError("CDP отвалился")),
            tmp_path / "broken.mhtml",
        )


@pytest.mark.asyncio
async def test_save_mhtml_timeout_is_wrapped(tmp_path, monkeypatch) -> None:
    """Проверяет таймаут CDP-вызова."""
    monkeypatch.setattr(
        "browser_stealth.inspect._mhtml._capture_snapshot_command",
        lambda: ("capture_snapshot", {"format_": "mhtml"}),
    )

    class SlowTab:
        async def send(self, cdp_obj: object) -> str:
            await asyncio.sleep(1)
            return "late"

    with pytest.raises(InspectionError, match="Таймаут"):
        await save_mhtml(SlowTab(), tmp_path / "slow.mhtml", timeout=0.01)


class FakeCascadeTab:
    """Вкладка с атомарным JS-поиском и одним нативным Element."""

    def __init__(self, matched: str | None, element: object) -> None:
        self.matched = matched
        self.element = element
        self.evaluate_calls: list[str] = []
        self.select_calls: list[str] = []

    async def evaluate(self, script: str) -> object:
        self.evaluate_calls.append(script)
        return self.matched

    async def select(self, selector: str, timeout: float = 10.0) -> object:
        self.select_calls.append(selector)
        return self.element


@pytest.mark.asyncio
async def test_async_find_cascade_uses_one_atomic_query() -> None:
    """Каскад проверяет все селекторы одним evaluate и получает Element."""
    element = object()
    tab = FakeCascadeTab("button[type=submit]", element)

    found, matched = await async_find_cascade(
        tab,
        ["[data-qa=submit]", "button[type=submit]"],
    )

    assert found is element
    assert matched == "button[type=submit]"
    assert len(tab.evaluate_calls) == 1
    assert "querySelector" in tab.evaluate_calls[0]
    assert tab.select_calls == ["button[type=submit]"]


@pytest.mark.asyncio
async def test_async_find_cascade_accepts_sync_select_result() -> None:
    """Синхронный mock select возвращает Element без TypeError в wait_for."""
    element = object()

    class SyncSelectTab:
        async def evaluate(self, script: str) -> object:
            return "#sync"

        def select(self, selector: str, timeout: float = 10.0) -> object:
            return element

    found, matched = await async_find_cascade(SyncSelectTab(), ["#sync"])

    assert found is element
    assert matched == "#sync"


@pytest.mark.asyncio
async def test_async_find_cascade_returns_missing_without_match() -> None:
    """При отсутствии совпадений возвращается (None, None)."""
    tab = FakeCascadeTab(None, object())

    assert await async_find_cascade(tab, ["#missing"]) == (None, None)


@pytest.mark.asyncio
async def test_async_find_cascade_script_filters_invisible_elements() -> None:
    """Скрипт каскада проверяет querySelectorAll и видимость кандидатов."""
    tab = FakeCascadeTab("#visible", object())

    found, matched = await async_find_cascade(tab, ["#hidden", "#visible"])

    assert found is not None
    assert matched == "#visible"
    script = tab.evaluate_calls[0]
    assert "querySelectorAll" in script
    assert "getBoundingClientRect" in script
    assert "visibility" in script
    assert "opacity" in script


@pytest.mark.asyncio
async def test_audit_selectors_reports_ok_fallback_and_missing() -> None:
    """Selector Doctor различает primary, fallback и missing."""
    fallback_tab = FakeCascadeTab("#alt", object())
    fallback_report = await audit_selectors(
        fallback_tab,
        {"submit": ["#primary", "#alt"]},
    )
    assert fallback_report["submit"]["status"] == "fallback"
    assert fallback_report["submit"]["matched_by"] == "#alt"
    assert fallback_report["submit"]["latency_ms"] >= 0

    missing_report = await audit_selectors(FakeCascadeTab(None, object()), ["#missing"])
    assert missing_report["#missing"]["status"] == "missing"


@pytest.mark.asyncio
async def test_collect_page_failure_context_extracts_markers() -> None:
    """Контекст сбоя содержит URL, модалки, капчу и архивный маркер."""
    tab = FakeTab(
        {
            "page_url": "https://hh.ru/vacancy/1",
            "page_title": "Вакансия",
            "h1_text": "Python-разработчик",
            "has_login_form": False,
            "has_captcha": True,
            "has_archive_marker": True,
            "visible_modals": ["Подтвердите действие"],
            "body_snippet": "Текст страницы",
        }
    )

    context = await collect_page_failure_context(tab)

    assert context["page_url"] == "https://hh.ru/vacancy/1"
    assert context["has_captcha"] is True
    assert context["has_archive_marker"] is True
    assert context["visible_modals"] == ["Подтвердите действие"]


@pytest.mark.asyncio
async def test_collect_page_failure_context_redacts_secrets() -> None:
    """Диагностический контекст не возвращает сырые секреты из URL и текста."""
    tab = FakeTab(
        {
            "page_url": "https://user:url-secret@hh.ru/vacancy?token=query-secret",
            "page_title": "Вход token=title-secret",
            "h1_text": "Пароль secret=h1-secret",
            "has_login_form": True,
            "has_captcha": False,
            "has_archive_marker": False,
            "visible_modals": ["Подтвердите token=modal-secret"],
            "body_snippet": "Текст password=body-secret",
        }
    )

    context = await collect_page_failure_context(tab)

    rendered = json.dumps(context, ensure_ascii=False)
    for secret in (
        "url-secret",
        "query-secret",
        "title-secret",
        "h1-secret",
        "modal-secret",
        "body-secret",
    ):
        assert secret not in rendered
    assert context["page_url"] == "https://hh.ru/vacancy?token=%5BREDACTED%5D"


@pytest.mark.asyncio
async def test_collect_validates_max_nodes_and_text_limit() -> None:
    """Некорректные лимиты отвергаются, а max_nodes=0 не превращается в 200."""
    tab = FakeTab(RAW_PAYLOAD)

    with pytest.raises(ValueError, match="max_nodes"):
        await snapshot(tab, max_nodes=-1)
    with pytest.raises(ValueError, match="text_limit"):
        await snapshot(tab, text_limit=0)

    await snapshot(tab, max_nodes=0)
    assert '"maxNodes": 0' in tab.scripts[-1]


@pytest.mark.asyncio
async def test_screenshot_wraps_sync_type_error_from_evaluate() -> None:
    """Синхронный TypeError в evaluate оборачивается в InspectionError."""

    class BadEvalPage:
        async def evaluate(self, expression: str, arg: object = None) -> object:
            raise TypeError("evaluate сломан")

        async def screenshot(self, **kwargs: object) -> bytes:
            return PNG

    with pytest.raises(InspectionError, match="JavaScript завершился ошибкой"):
        await screenshot(BadEvalPage(), full_page=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        pytest.param({"frames": True}, "Количество кадров", id="bool-frames"),
        pytest.param({"frames": 1.5}, "Количество кадров", id="float-frames"),
        pytest.param({"frames": 2, "interval": float("nan")}, "Интервал", id="nan-interval"),
        pytest.param({"frames": 2, "interval": float("inf")}, "Интервал", id="inf-interval"),
    ],
)
async def test_burst_validates_frames_and_interval(kwargs: dict[str, object], message: str) -> None:
    """Количество кадров и интервал проверяются на целость и конечность."""
    page = FakePlaywrightPage()

    with pytest.raises(ValueError, match=message):
        await burst(page, **kwargs)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_capture_page_snapshot_mhtml_returns_bytes(monkeypatch) -> None:
    """Сырой MHTML-снимок возвращается без записи файла."""
    monkeypatch.setattr(
        "browser_stealth.inspect._mhtml._capture_snapshot_command",
        lambda: ("capture_snapshot", {"format_": "mhtml"}),
    )
    tab = FakeMhtmlTab("From: <Saved by Blink>")

    data = await capture_page_snapshot_mhtml(tab)

    assert data == b"From: <Saved by Blink>"


@pytest.mark.asyncio
async def test_save_mhtml_requires_nodriver(tmp_path, monkeypatch) -> None:
    """Проверяет понятную ошибку без установленного nodriver."""
    # Фейковые модули nodriver от других тестов сделали бы импорт успешным:
    # from nodriver.cdp import page не проверяет родителя, если подмодуль уже в sys.modules.
    for mod_name in [name for name in sys.modules if name.split(".")[0] == "nodriver"]:
        monkeypatch.delitem(sys.modules, mod_name)
    monkeypatch.setitem(sys.modules, "nodriver", None)

    with pytest.raises(InspectionError, match="nodriver"):
        await save_mhtml(FakeMhtmlTab("From: test"), tmp_path / "page.mhtml")


class FakeFrame:
    """Минимальный фрейм CDP."""

    def __init__(
        self,
        frame_id: str,
        url: str,
        *,
        name: str | None = None,
        parent_id: str | None = None,
        origin: str = "https://example.com",
    ) -> None:
        self.id_ = frame_id
        self.url = url
        self.name = name
        self.parent_id = parent_id
        self.security_origin = origin


class FakeTree:
    """Узел дерева фреймов CDP."""

    def __init__(self, frame: FakeFrame, children: list[FakeTree] | None = None) -> None:
        self.frame = frame
        self.child_frames = children


@pytest.mark.asyncio
async def test_frames_flattens_frame_tree() -> None:
    """Проверяет порядок, глубину и поля дерева фреймов."""
    tree = FakeTree(
        FakeFrame("main", "https://example.com"),
        [
            FakeTree(
                FakeFrame("pay", "https://pay.example.com", parent_id="main"),
                [FakeTree(FakeFrame("pay-inner", "https://pay.example.com/3ds", parent_id="pay"))],
            ),
            FakeTree(FakeFrame("help", "about:blank", name="helper", parent_id="main")),
        ],
    )

    class TreeTab:
        async def get_frame_tree(self) -> FakeTree:
            return tree

    result = await frames(TreeTab())

    assert [f["id"] for f in result] == ["main", "pay", "pay-inner", "help"]
    assert [f["depth"] for f in result] == [0, 1, 2, 1]
    assert "parent_id" not in result[0]
    assert result[1]["security_origin"] == "https://example.com"
    assert result[3]["name"] == "helper"


@pytest.mark.asyncio
async def test_frames_supports_dict_payload_and_errors() -> None:
    """Проверяет словарный формат CDP и обёртку ошибок."""

    class DictTab:
        async def get_frame_tree(self) -> dict[str, object]:
            return {
                "frame": {"id_": "root", "url": "https://example.com"},
                "childFrames": [{"frame": {"id_": "child", "url": "about:blank"}}],
            }

    result = await frames(DictTab())
    assert [f["id"] for f in result] == ["root", "child"]

    class RawCdpDictTab:
        async def get_frame_tree(self) -> dict[str, object]:
            return {
                "frame": {
                    "id": "root",
                    "url": "https://example.com",
                    "securityOrigin": "https://example.com",
                },
                "childFrames": [
                    {
                        "frame": {
                            "id": "child",
                            "parentId": "root",
                            "url": "https://widget.example.com",
                            "securityOrigin": "https://widget.example.com",
                        }
                    }
                ],
            }

    raw_result = await frames(RawCdpDictTab())
    assert [f["id"] for f in raw_result] == ["root", "child"]
    assert raw_result[0]["security_origin"] == "https://example.com"
    assert raw_result[1]["parent_id"] == "root"
    assert raw_result[1]["security_origin"] == "https://widget.example.com"

    with pytest.raises(InspectionError):
        await frames(object())


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js не установлен")
def test_collect_js_returns_semantic_snapshot() -> None:
    """Проверяет сборщик в runtime: роли, имена, видимость и отсутствие обхода iframe."""
    script = f"""
    const assert = require('assert');
    const collect = {_JS_COLLECT};

    function makeEl(tag, props) {{
      const attrs = props.attrs || {{}};
      return {{
        nodeType: 1,
        tagName: tag.toUpperCase(),
        id: attrs.id || '',
        textContent: props.text || '',
        value: props.value || '',
        disabled: !!props.disabled,
        offsetParent: props.hidden ? null : {{}},
        parentElement: null,
        children: [],
        getAttribute: (name) => (name in attrs ? attrs[name] : null),
        hasAttribute: (name) => name in attrs,
        getBoundingClientRect: () =>
          props.hidden
            ? {{ left: 0, top: 0, width: 0, height: 0 }}
            : {{ left: 10, top: 20, width: 100, height: 30 }}
      }};
    }}

    const nodes = [
      makeEl('button', {{ text: 'Войти', attrs: {{ id: 'login', type: 'submit' }} }}),
      makeEl('a', {{ text: 'Каталог', attrs: {{ href: '/catalog' }} }}),
      makeEl('input', {{ attrs: {{ placeholder: 'Почта', type: 'email' }} }}),
      makeEl('input', {{ attrs: {{ type: 'hidden', name: 'csrf' }} }}),
      makeEl('button', {{ text: 'Скрытая', hidden: true }}),
      makeEl('iframe', {{ attrs: {{ src: 'https://widget.example.com', title: 'Виджет' }} }}),
      makeEl('div', {{ text: 'Редактируемый', attrs: {{ contenteditable: 'true' }} }}),
      makeEl('svg', {{ attrs: {{ 'data-bs-overlay': 'virtual-cursor' }} }})
    ];

    global.window = {{
      innerWidth: 1280,
      innerHeight: 720,
      scrollX: 0,
      scrollY: 5,
      getComputedStyle: () => ({{ visibility: 'visible', display: 'block', opacity: '1', position: 'static' }})
    }};
    global.document = {{
      title: 'Страница',
      body: {{ querySelectorAll: () => nodes }}
    }};
    global.location = {{ href: 'https://example.com/' }};

    const page = collect({{ maxNodes: 10, textLimit: 50 }});
    assert.strictEqual(page.url, 'https://example.com/');
    assert.strictEqual(page.title, 'Страница');
    assert.deepStrictEqual(page.viewport, {{ width: 1280, height: 720, scrollX: 0, scrollY: 5 }});
    assert.deepStrictEqual(
      page.nodes.map((n) => n.role),
      ['button', 'link', 'textbox', 'iframe', 'div']
    );
    assert.strictEqual(page.nodes[0].name, 'Войти');
    assert.strictEqual(page.nodes[0].selector, '#login');
    assert.deepStrictEqual(page.nodes[0].box, [10, 20, 100, 30]);
    assert.strictEqual(page.nodes[2].name, 'Почта');
    assert.strictEqual(page.nodes[3].name, 'Виджет');
    assert.strictEqual(page.nodes[4].attrs.contenteditable, 'true');
    assert.strictEqual(page.truncated, false);
    assert.strictEqual(page.total, 5);

    const withHidden = collect({{ includeHidden: true, maxNodes: 10, textLimit: 50 }});
    assert(!withHidden.nodes.some((node) => node.tag === 'svg'));

    const limited = collect({{ maxNodes: 2 }});
    assert.strictEqual(limited.nodes.length, 2);
    assert.strictEqual(limited.total, 2);
    assert.strictEqual(limited.truncated, true);

    const zero = collect({{ maxNodes: 0 }});
    assert.strictEqual(zero.nodes.length, 0);
    assert.strictEqual(zero.truncated, true);
    console.log('INSPECT_JS_PASSED');
    """

    result = subprocess.run(
        ["node", "-e", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert "INSPECT_JS_PASSED" in result.stdout


def test_collect_js_does_not_traverse_frames() -> None:
    """Проверяет, что сборщик не обращается к содержимому iframe."""
    assert "contentWindow" not in _JS_COLLECT
    assert "contentDocument" not in _JS_COLLECT
    assert "iframe[src]" in _JS_COLLECT
