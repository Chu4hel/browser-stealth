"""Публичные функции человекоподобного ввода текста для Playwright, nodriver и Selenium."""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any, cast

from browser_stealth._click_types import ActionResult
from browser_stealth.exceptions import BrowserStealthError
from browser_stealth.logging import get_logger as setup_logger

from .._actions_helpers import (
    _async_type_nodriver,
    _async_type_playwright,
    _build_selenium_key_map,
    _ensure_nodriver,
    _ensure_playwright,
    _ensure_selenium,
    _is_nodriver,
    _is_playwright,
    _run_with_timeout,
)
from ..math_utils import JitterDelayGenerator, KeyboardTypoGenerator
from .typing_engine import _dom_verify_value, safe_dom_clear_text, safe_dom_insert_text

logger = setup_logger(__name__)

__all__ = ["async_type_text", "estimate_typing_duration", "type_text"]


async def async_type_text(
    page: Any,
    selector: str,
    text: str,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    key_hold_time: tuple[float, float] = (0.04, 0.09),
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
    post_typing_delay: tuple[float, float] = (0.25, 0.8),
    jitter_mouse: bool = True,
    timeout: float | None = None,
    react_fallback: bool = True,
    clear_before: bool = False,
    verify_value: bool = False,
) -> ActionResult:
    """Имитирует ввод текста с опечатками Playwright или nodriver.

    Поддерживает адаптивный ввод: если длина текста превышает paste_threshold,
    текст вставляется целиком через нативный CDP-ввод (Input.insertText или Ctrl+V через клипборд)
    с естественными паузами обдумывания до и после вставки.

    Args:
        page: Объект страницы Playwright Page или вкладки nodriver Tab.
        selector: Селектор поля ввода.
        text: Текст для ввода.
        error_rate: Вероятность совершения опечатки (0.0 - 1.0).
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        key_hold_time: Диапазон задержки удержания клавиши (keyDown -> keyUp) в секундах.
        layout_error_rate: Вероятность ошибки переключения раскладки в начале ввода (0.0 - 1.0).
        delayed_fix_rate: Вероятность отложенного исправления опечатки навигацией стрелками (0.0 - 1.0).
        paste_threshold: Порог длины текста для вставки через буфер обмена. Если None, ввод всегда посимвольный.
        paste_delay_before: Диапазон паузы обдумывания перед вставкой из буфера (в секундах).
        paste_delay_after: Диапазон паузы проверки после вставки из буфера (в секундах).
        paste_mode: Режим быстрой вставки ('cdp_insert', 'cdp_paste', 'dom').
        post_typing_delay: Диапазон паузы восприятия после набора текста в секундах.
        jitter_mouse: Выполнять ли микросмещение курсора мыши (2-6 px) после набора текста.
        timeout: Таймаут выполнения операции в секундах.
        react_fallback: Выполнять ли DOM-сверку и вставку через нативный setter
            после посимвольного ввода для React/Vue/Angular controlled inputs.
        clear_before: Очищать ли поле ввода перед набором текста.
        verify_value: Проверять ли итоговое значение поля после завершения ввода.

    Returns:
        Результат выполнения действия ``ActionResult``.

    Raises:
        ValueError: Если ``speed_wpm`` меньше или равен нулю.
    """
    if speed_wpm <= 0:
        raise ValueError("speed_wpm должен быть больше нуля.")

    if paste_threshold is None:
        estimated_time = estimate_typing_duration(
            text,
            speed_wpm=speed_wpm,
            error_rate=error_rate,
            paste_threshold=paste_threshold,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
        )
        if estimated_time > 60:
            logger.info(
                "Посимвольный набор текста длиной %d символов займет ориентировочно %.1f с. "
                "Для ускорения укажите 'paste_threshold'.",
                len(text),
                estimated_time,
            )

    started_at = time.monotonic()

    async def _type() -> ActionResult:
        if clear_before:
            await safe_dom_clear_text(page, selector, timeout=timeout)

        delay_gen = JitterDelayGenerator(strategy="lognormal", jitter=0.25)
        typo_gen = KeyboardTypoGenerator()

        if _is_nodriver(page):
            await _async_type_nodriver(
                page,
                selector,
                text,
                error_rate=error_rate,
                speed_wpm=speed_wpm,
                key_hold_time=key_hold_time,
                layout_error_rate=layout_error_rate,
                delayed_fix_rate=delayed_fix_rate,
                paste_threshold=paste_threshold,
                paste_delay_before=paste_delay_before,
                paste_delay_after=paste_delay_after,
                delay_gen=delay_gen,
                typo_gen=typo_gen,
                paste_mode=paste_mode,
                react_fallback=react_fallback,
            )
        elif _is_playwright(page):
            await _async_type_playwright(
                page,
                selector,
                text,
                error_rate=error_rate,
                speed_wpm=speed_wpm,
                key_hold_time=key_hold_time,
                layout_error_rate=layout_error_rate,
                delayed_fix_rate=delayed_fix_rate,
                paste_threshold=paste_threshold,
                paste_delay_before=paste_delay_before,
                paste_delay_after=paste_delay_after,
                delay_gen=delay_gen,
                typo_gen=typo_gen,
                paste_mode=paste_mode,
                react_fallback=react_fallback,
            )
        else:
            raise ValueError(
                f"Не удалось определить тип переданного объекта: {type(page)}. "
                "Убедитесь, что передан объект Playwright (Page) или nodriver (Tab/Element)."
            )

        # Пауза восприятия после окончания ввода
        if post_typing_delay and post_typing_delay[1] > 0:
            await asyncio.sleep(random.uniform(*post_typing_delay))

        if verify_value:
            verified = await _dom_verify_value(page, selector, text)
            if not verified and react_fallback:
                await safe_dom_insert_text(page, selector, text, timeout=timeout)
                verified = await _dom_verify_value(page, selector, text)
            if not verified:
                raise BrowserStealthError(
                    "Введённый текст не закрепился в поле ввода после верификации.",
                    code="input_verification_failed",
                )

        # Микроджиттер мыши после набора текста (смещение руки на 2-6 px от текущей позиции курсора)
        if jitter_mouse:
            mouse_pos = getattr(page, "_stealth_mouse_pos", None)
            if (
                isinstance(mouse_pos, tuple)
                and len(mouse_pos) == 2
                and isinstance(mouse_pos[0], (int, float))
                and isinstance(mouse_pos[1], (int, float))
            ):
                cx, cy = int(mouse_pos[0]), int(mouse_pos[1])
                jx = max(0, cx + random.choice([-1, 1]) * random.randint(2, 6))
                jy = max(0, cy + random.choice([-1, 1]) * random.randint(2, 6))
                try:
                    setattr(page, "_stealth_mouse_pos", (jx, jy))
                except Exception:
                    pass

                try:
                    if _is_nodriver(page):
                        _ensure_nodriver()
                        from nodriver.cdp import input_ as cdp_input

                        await page.send(
                            cdp_input.dispatch_mouse_event(
                                type_="mouseMoved",
                                x=jx,
                                y=jy,
                            )
                        )
                    elif _is_playwright(page):
                        _ensure_playwright()
                        await page.mouse.move(jx, jy)
                except Exception:
                    pass

        return ActionResult(
            action="type",
            status="typed",
            elapsed_ms=(time.monotonic() - started_at) * 1000.0,
        )

    result = await _run_with_timeout(_type(), timeout)
    if result is None:
        raise BrowserStealthError("Ввод текста не вернул результат.", code="type_no_result")
    return cast(ActionResult, result)


def type_text(
    driver: Any,
    selector: str,
    text: str,
    error_rate: float = 0.05,
    speed_wpm: float = 40.0,
    layout_error_rate: float = 0.0,
    delayed_fix_rate: float = 0.0,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    paste_mode: str = "cdp_insert",
    post_typing_delay: tuple[float, float] = (0.25, 0.8),
    jitter_mouse: bool = True,
    clear_before: bool = False,
    verify_value: bool = False,
) -> None:
    """Имитирует ввод текста с опечатками Selenium.

    Поддерживает адаптивный ввод: если длина текста превышает paste_threshold,
    текст вставляется целиком (Ctrl+V / Paste) с естественными паузами обдумывания.

    Args:
        driver: Экземпляр Selenium WebDriver.
        selector: CSS-селектор поля ввода.
        text: Текст для ввода.
        error_rate: Вероятность совершения опечатки (0.0 - 1.0).
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        layout_error_rate: Вероятность ошибки переключения раскладки в начале ввода (0.0 - 1.0).
        delayed_fix_rate: Вероятность отложенного исправления опечатки навигацией стрелками (0.0 - 1.0).
        paste_threshold: Порог длины текста для вставки через буфер обмена. Если None, ввод всегда посимвольный.
        paste_delay_before: Диапазон паузы обдумывания перед вставкой из буфера (в секундах).
        paste_delay_after: Диапазон паузы проверки после вставки из буфера (в секундах).
        paste_mode: Режим быстрой вставки ('cdp_insert', 'dom').
        post_typing_delay: Диапазон паузы восприятия после набора текста в секундах.
        jitter_mouse: Выполнять ли микросмещение курсора мыши (2-6 px) после набора текста.
        clear_before: Очищать ли поле ввода перед набором текста.
        verify_value: Проверять ли итоговое значение поля после завершения ввода.

    Raises:
        ValueError: Если ``speed_wpm`` меньше или равен нулю либо передан
            неподдерживаемый ``paste_mode``.
        BrowserStealthError: Если ``verify_value=True`` и значение поля не
            совпало с ожидаемым текстом.
    """
    if speed_wpm <= 0:
        raise ValueError("speed_wpm должен быть больше нуля.")
    if paste_mode == "cdp_paste":
        raise ValueError(
            "paste_mode='cdp_paste' не поддерживается в синхронном Selenium-вводе; "
            "используйте 'cdp_insert' или 'dom'."
        )
    if paste_threshold is None:
        estimated_time = estimate_typing_duration(
            text,
            speed_wpm=speed_wpm,
            error_rate=error_rate,
            paste_threshold=paste_threshold,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
        )
        if estimated_time > 60:
            logger.info(
                "Посимвольный набор текста длиной %d символов займет ориентировочно %.1f с. "
                "Для ускорения укажите 'paste_threshold'.",
                len(text),
                estimated_time,
            )

    _ensure_selenium()
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys

    element = driver.find_element(By.CSS_SELECTOR, selector)
    element.click()
    if clear_before:
        element.clear()

    def _verify_selenium_value() -> None:
        if not verify_value:
            return
        try:
            current = element.get_attribute("value")
        except Exception:
            current = None
        if current is None:
            try:
                current = element.get_attribute("textContent")
            except Exception:
                current = None
        if current is None:
            current = getattr(element, "text", None)
        if current != text:
            raise BrowserStealthError(
                "Введённый текст не закрепился в поле ввода после верификации.",
                code="input_verification_failed",
            )

    # Адаптивная вставка длинного текста через буфер обмена
    if paste_threshold is not None and len(text) >= paste_threshold:
        delay_before = (
            random.uniform(*paste_delay_before)
            if paste_delay_before and paste_delay_before[1] > 0
            else 0.0
        )
        if delay_before > 0:
            time.sleep(delay_before)

        cdp_success = False
        if paste_mode == "cdp_insert" and hasattr(driver, "execute_cdp_cmd"):
            try:
                # После clear() поле может потерять фокус, а Input.insertText
                # вставляет текст только в сфокусированный элемент.
                if hasattr(driver, "execute_script") and callable(driver.execute_script):
                    driver.execute_script("arguments[0].focus();", element)
                driver.execute_cdp_cmd("Input.insertText", {"text": text})
                cdp_success = True
            except Exception:
                cdp_success = False

        if not cdp_success:
            driver.execute_script(
                "arguments[0].focus(); document.execCommand('insertText', false, arguments[1]);",
                element,
                text,
            )

        delay_after = (
            random.uniform(*paste_delay_after)
            if paste_delay_after and paste_delay_after[1] > 0
            else 0.0
        )
        if delay_after > 0:
            time.sleep(delay_after)

        if jitter_mouse:
            try:
                from selenium.webdriver.common.action_chains import ActionChains

                dx = random.choice([-1, 1]) * random.randint(2, 6)
                dy = random.choice([-1, 1]) * random.randint(2, 6)
                ActionChains(driver).move_by_offset(dx, dy).perform()
            except Exception:
                pass
        _verify_selenium_value()
        return

    char_delay = 60.0 / (speed_wpm * 5)
    delay_gen = JitterDelayGenerator(strategy="lognormal", jitter=0.25)
    typo_gen = KeyboardTypoGenerator()
    sequence = typo_gen.generate_sequence(
        text,
        error_rate=error_rate,
        layout_error_rate=layout_error_rate,
        delayed_fix_rate=delayed_fix_rate,
    )

    selenium_keys_map = _build_selenium_key_map(Keys)

    for action in sequence:
        if action.action == "type":
            element.send_keys(action.char)
        elif action.action == "backspace":
            element.send_keys(Keys.BACKSPACE)
        elif action.action == "key":
            element.send_keys(selenium_keys_map.get(action.char, action.char))

        delay = delay_gen.generate(char_delay)
        if delay > 0:
            time.sleep(delay)

    if post_typing_delay and post_typing_delay[1] > 0:
        time.sleep(random.uniform(*post_typing_delay))

    if jitter_mouse:
        try:
            from selenium.webdriver.common.action_chains import ActionChains

            dx = random.choice([-1, 1]) * random.randint(2, 6)
            dy = random.choice([-1, 1]) * random.randint(2, 6)
            ActionChains(driver).move_by_offset(dx, dy).perform()
        except Exception:
            pass

    _verify_selenium_value()


def estimate_typing_duration(
    text: str,
    speed_wpm: float = 40.0,
    error_rate: float = 0.05,
    paste_threshold: int | None = None,
    paste_delay_before: tuple[float, float] = (0.4, 1.0),
    paste_delay_after: tuple[float, float] = (0.3, 0.8),
    key_hold_time: tuple[float, float] = (0.04, 0.09),
) -> float:
    """Возвращает примерное время выполнения ввода в секундах.

    Позволяет потребителям библиотеки динамически настраивать
    внешние таймауты: timeout = estimate_typing_duration(text) * 1.5

    Args:
        text: Текст для ввода.
        speed_wpm: Скорость ввода в словах в минуту (WPM).
        error_rate: Вероятность совершения опечатки (0.0 - 1.0).
        paste_threshold: Порог длины текста для вставки через буфер обмена.
            Если None, ввод всегда посимвольный. Если длина текста не меньше
            порога, учитывается только время пауз вставки.
        paste_delay_before: Диапазон паузы обдумывания перед вставкой из буфера.
        paste_delay_after: Диапазон паузы проверки после вставки из буфера.
        key_hold_time: Диапазон удержания клавиши при посимвольном вводе (в секундах).

    Returns:
        Примерное время выполнения ввода в секундах.

    Raises:
        ValueError: Если ``speed_wpm`` меньше или равен нулю.
    """
    if speed_wpm <= 0:
        raise ValueError("speed_wpm должен быть больше нуля.")
    if not text:
        return 0.0

    if paste_threshold is not None and len(text) >= paste_threshold:
        delay_before = (paste_delay_before[0] + paste_delay_before[1]) / 2.0
        delay_after = (paste_delay_after[0] + paste_delay_after[1]) / 2.0
        return delay_before + delay_after

    char_delay = 60.0 / (speed_wpm * 5.0)
    # Среднее число нажатий с учётом опечаток: на каждую опечатку
    # приходится примерно два дополнительных нажатия (символ-ошибка,
    # Backspace и повторный ввод).
    expected_keystrokes = len(text) * (1.0 + 2.0 * error_rate)
    hold_delay = (key_hold_time[0] + key_hold_time[1]) / 2.0 if key_hold_time[1] > 0 else 0.0
    return expected_keystrokes * (char_delay + hold_delay)
