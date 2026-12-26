"""Регрессионные тесты на исправленные дефекты код-ревью модуля humanize."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.exceptions import BrowserStealthError
from browser_stealth.humanize import _actions_helpers as helpers
from browser_stealth.humanize.behavior import BehavioralProfile
from browser_stealth.humanize.input import _playwright_typing as pw
from browser_stealth.humanize.input._dom_scripts import _build_set_value_body
from browser_stealth.humanize.input.typing_actions import (
    async_type_text,
    estimate_typing_duration,
    type_text,
)
from browser_stealth.humanize.math_utils import BezierCurveGenerator
from browser_stealth.humanize.page.dialogs import enable_auto_dialog_handler
from browser_stealth.humanize.page.turnstile import TURNSTILE_INSPECT_JS
from browser_stealth.humanize.pointer._backends import NodriverMouse
from browser_stealth.humanize.pointer.drag import human_drag_offset
from browser_stealth.humanize.touch.actions import async_touch_tap


@pytest.mark.asyncio
async def test_run_with_timeout_raises_on_closed_connection() -> None:
    """Закрытое WebSocket-соединение не превращается в None."""

    class ConnectionClosedOK(Exception):
        pass

    async def failing() -> None:
        raise ConnectionClosedOK("closed")

    with pytest.raises(BrowserStealthError) as exc_info:
        await helpers._run_with_timeout(failing(), timeout=1.0)

    assert exc_info.value.code == "connection_closed"


def test_scroll_points_handle_zero_steps() -> None:
    """steps=0 не вызывает деление на ноль и даёт финальную точку."""
    assert helpers._generate_scroll_points(0, 0, 100, 200, 0) == [(100, 200)]


@pytest.mark.asyncio
async def test_speed_wpm_must_be_positive() -> None:
    """Нулевая или отрицательная скорость печати отклоняется ValueError."""
    with pytest.raises(ValueError, match="speed_wpm"):
        await async_type_text(MagicMock(), "#input", "text", speed_wpm=0)
    with pytest.raises(ValueError, match="speed_wpm"):
        type_text(MagicMock(), "#input", "text", speed_wpm=-1)
    with pytest.raises(ValueError, match="speed_wpm"):
        estimate_typing_duration("text", speed_wpm=0)


def test_dom_script_handles_contenteditable_without_input_descriptor() -> None:
    """Для contenteditable используется textContent, а не дескриптор INPUT."""
    body = _build_set_value_body("val", "insertFromPaste", "val")
    assert "isContentEditable" in body
    assert "el.textContent = val" in body
    assert "HTMLInputElement.prototype" in body
    assert "HTMLTextAreaElement.prototype" in body


@pytest.mark.asyncio
async def test_drag_releases_button_when_move_fails() -> None:
    """Исключение во время движения всё равно отпускает кнопку мыши."""
    page = MagicMock()
    page.mouse = MagicMock()
    page.mouse.down = AsyncMock()
    page.mouse.up = AsyncMock()
    move = AsyncMock(side_effect=[None, RuntimeError("boom")])

    with (
        patch("browser_stealth.humanize.pointer.drag.async_move_mouse", new=move),
        patch("browser_stealth.humanize.pointer.drag.asyncio.sleep", new=AsyncMock()),
        patch("browser_stealth.humanize.pointer.drag.random.uniform", return_value=0.1),
        pytest.raises(RuntimeError, match="boom"),
    ):
        await human_drag_offset(page, 10, 20, 50, 0, settle_ms=10)

    page.mouse.down.assert_awaited_once()
    page.mouse.up.assert_awaited_once()


@pytest.mark.asyncio
async def test_playwright_typing_uses_key_hold_time() -> None:
    """Playwright-движок удерживает клавишу через down/up с задержкой."""
    page = MagicMock()
    page.keyboard = MagicMock()
    page.keyboard.down = AsyncMock()
    page.keyboard.up = AsyncMock()
    action = SimpleNamespace(action="type", char="a")

    class FakeTypoGen:
        def generate_sequence(self, text: str, **kwargs: Any) -> list[Any]:
            return [action]

    class FakeDelayGen:
        def generate(self, base: float) -> float:
            return 0.0

    sleep_mock = AsyncMock()
    with patch.object(pw.asyncio, "sleep", sleep_mock):
        await pw._playwright_type_sequence(
            page,
            "a",
            error_rate=0.0,
            speed_wpm=300.0,
            layout_error_rate=0.0,
            delayed_fix_rate=0.0,
            delay_gen=FakeDelayGen(),
            typo_gen=FakeTypoGen(),
            key_hold_time=(0.05, 0.08),
        )

    page.keyboard.down.assert_awaited_once_with("a")
    page.keyboard.up.assert_awaited_once_with("a")
    sleep_values = [c.args[0] for c in sleep_mock.await_args_list if c.args]
    assert any(0.049 <= value <= 0.081 for value in sleep_values)


@pytest.mark.asyncio
async def test_profile_forwards_mouse_physics_parameters() -> None:
    """Профиль передаёт gravity/wind/max_step/target_area в sync click."""
    profile = BehavioralProfile(gravity=11.0, wind=4.0, max_step=17.0, target_area=9.0)
    driver = MagicMock()
    with patch("browser_stealth.humanize.behavior.click") as mock_click:
        profile.click(driver, x=10, y=20, algorithm="bezier")

    mock_click.assert_called_once()
    kwargs = mock_click.call_args.kwargs
    assert kwargs["gravity"] == 11.0
    assert kwargs["wind"] == 4.0
    assert kwargs["max_step"] == 17.0
    assert kwargs["target_area"] == 9.0
    assert kwargs["algorithm"] == "bezier"


def test_bezier_short_move_generates_intermediate_points() -> None:
    """Короткое смещение и steps<2 не телепортируют курсор."""
    short = BezierCurveGenerator().generate((0, 0), (5, 0), steps=10)
    assert len(short) > 2
    assert short[0] == (0, 0)
    assert short[-1] == (5, 0)

    one_step = BezierCurveGenerator().generate((0, 0), (100, 0), steps=1)
    assert len(one_step) > 2

    zero = BezierCurveGenerator().generate((7, 8), (7, 8), steps=30)
    assert zero == [(7, 8)]


def test_turnstile_prefers_visible_candidate() -> None:
    """JS инспекции Turnstile пропускает скрытых кандидатов в пользу видимых."""
    assert "firstHidden" in TURNSTILE_INSPECT_JS
    assert "if (isVisible)" in TURNSTILE_INSPECT_JS


@pytest.mark.asyncio
async def test_touch_tap_nodriver_sends_touch_move_and_holds() -> None:
    """Tap отправляет touchStart, touchMove и полный hold_time."""
    tab = MagicMock()
    tab._is_nodriver = True
    tab.send = AsyncMock()

    events: list[str] = []

    class FakeInput:
        @staticmethod
        def TouchPoint(**kwargs: Any) -> dict[str, Any]:
            return kwargs

        @staticmethod
        def dispatch_touch_event(**kwargs: Any) -> Any:
            events.append(kwargs["type_"])
            return ("dispatch_touch_event", kwargs)

    fake_cdp = MagicMock()
    fake_cdp.input_ = FakeInput
    sleep_mock = AsyncMock()

    with (
        patch.dict(
            sys.modules,
            {"nodriver": MagicMock(), "nodriver.cdp": fake_cdp, "nodriver.cdp.input_": FakeInput},
        ),
        patch("browser_stealth.humanize.touch.actions._ensure_nodriver", lambda: None),
        patch("browser_stealth.humanize.touch.actions.asyncio.sleep", sleep_mock),
    ):
        await async_touch_tap(tab, 200.0, 300.0, hold_time=0.2)

    assert events == ["touchStart", "touchMove", "touchEnd"]
    total_delay = sum(c.args[0] for c in sleep_mock.await_args_list if c.args)
    assert total_delay == pytest.approx(0.2)


@pytest.mark.asyncio
async def test_touch_tap_playwright_fallback_dispatches_touch_events() -> None:
    """Fallback без touchscreen отправляет touch-события, а не mouse.click."""

    class FakePage:
        def __init__(self) -> None:
            self.mouse = MagicMock()
            self.mouse.click = AsyncMock()
            self.evaluate = AsyncMock(return_value=True)

    page = FakePage()
    sleep_mock = AsyncMock()
    with patch("browser_stealth.humanize.touch.actions.asyncio.sleep", sleep_mock):
        await async_touch_tap(page, 50.0, 60.0, hold_time=0.05)

    page.mouse.click.assert_not_awaited()
    scripts = [c.args[0] for c in page.evaluate.await_args_list if c.args]
    assert any("touchstart" in script for script in scripts)
    assert any("touchend" in script for script in scripts)


@pytest.mark.asyncio
async def test_nodriver_mouse_sends_buttons_mask_while_dragging() -> None:
    """NodriverMouse передаёт buttons=1 в mouseMoved при зажатой кнопке."""
    dispatched: list[dict[str, Any]] = []

    class FakeInput:
        @staticmethod
        def dispatch_mouse_event(**kwargs: Any) -> Any:
            dispatched.append(kwargs)
            return ("dispatch_mouse_event", kwargs)

        @staticmethod
        def MouseButton(value: str) -> str:
            return value

    fake_cdp = MagicMock()
    fake_cdp.input_ = FakeInput
    page = MagicMock()
    page.send = AsyncMock()

    backend = NodriverMouse()
    with (
        patch.dict(
            sys.modules,
            {"nodriver": MagicMock(), "nodriver.cdp": fake_cdp, "nodriver.cdp.input_": FakeInput},
        ),
        patch("browser_stealth.humanize.pointer._backends._ensure_nodriver", lambda: None),
    ):
        await backend.press(page, 10, 20)
        await backend.move(page, [(15, 25, 0.0)])
        await backend.release(page, 15, 25)

    moves = [event for event in dispatched if event.get("type_") == "mouseMoved"]
    assert moves and moves[0].get("buttons") == 1
    assert dispatched[0].get("buttons") == 1
    assert dispatched[-1].get("buttons") == 0
    assert backend._buttons == 0


def test_wind_is_symmetric() -> None:
    """Случайный ветер симметричен относительно нуля."""
    import inspect

    from browser_stealth.humanize.math_utils import WindMouseGenerator

    source = inspect.getsource(WindMouseGenerator.generate)
    assert "random.uniform(-cur_wind, cur_wind)" in source
    assert "random.random() * (cur_wind * 2.0 + 1.0)" not in source


def test_sync_selenium_rejects_cdp_paste_mode() -> None:
    """Синхронный Selenium не молчит про неподдерживаемый cdp_paste."""
    with pytest.raises(ValueError, match="cdp_paste"):
        type_text(MagicMock(), "#input", "text", paste_mode="cdp_paste")


def test_sync_selenium_supports_clear_and_verify() -> None:
    """Синхронный ввод поддерживает clear_before и verify_value."""
    driver = MagicMock()
    element = MagicMock()
    driver.find_element.return_value = element
    element.get_attribute.return_value = "text"

    with (
        patch("browser_stealth.humanize.input.typing_actions._ensure_selenium"),
        patch("browser_stealth.humanize.input.typing_actions.time.sleep"),
    ):
        type_text(
            driver,
            "#input",
            "text",
            error_rate=0.0,
            speed_wpm=1000.0,
            post_typing_delay=(0.0, 0.0),
            jitter_mouse=False,
            clear_before=True,
            verify_value=True,
        )

    element.clear.assert_called_once()
    element.get_attribute.assert_called_with("value")


def test_dialogs_module_has_no_mock_import() -> None:
    """Прод-модуль диалогов не импортирует unittest.mock."""
    import browser_stealth.humanize.page.dialogs as dialogs_module

    assert not hasattr(dialogs_module, "NonCallableMock")


@pytest.mark.asyncio
async def test_dialog_handler_holds_task_reference() -> None:
    """Задача Page.enable удерживается модулем и вкладкой."""
    import browser_stealth.humanize.page.dialogs as dialogs_module

    def fake_enable() -> Any:
        yield None

    fake_cdp_page = MagicMock()
    fake_cdp_page.JavascriptDialogOpening = object
    fake_cdp_page.handle_java_script_dialog = MagicMock()
    fake_cdp_page.enable = fake_enable

    fake_cdp = MagicMock()
    fake_cdp.page = fake_cdp_page

    tab = MagicMock()
    tab._is_nodriver = True
    tab.send = AsyncMock()
    tab.add_handler = MagicMock()

    with patch.dict(
        sys.modules,
        {
            "nodriver": MagicMock(),
            "nodriver.cdp": fake_cdp,
            "nodriver.cdp.page": fake_cdp_page,
        },
    ):
        assert enable_auto_dialog_handler(tab) is True

    assert dialogs_module._BACKGROUND_TASKS
    assert getattr(tab, dialogs_module._ENABLE_TASK_ATTR, None) is not None
    for task in list(dialogs_module._BACKGROUND_TASKS):
        task.cancel()
