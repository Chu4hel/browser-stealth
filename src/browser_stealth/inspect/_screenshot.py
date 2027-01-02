"""Снимки экрана: обрезка по элементу, заморозка анимаций и серия кадров.

Модуль даёт единый API для nodriver-вкладок и Playwright-страниц: снимок
области по CSS-селектору или прямоугольнику документа, заморозка анимаций на
время съёмки, масштаб пикселей для мелкого текста и серия кадров ``burst`` для
canvas-капч и анимированных виджетов.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import inspect
import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from browser_stealth.exceptions import InspectionError
from browser_stealth.fs import atomic_write, ensure_dir
from browser_stealth.logging import get_logger

logger = get_logger(__name__)

Clip = tuple[float, float, float, float]

_DEFAULT_BURST_FRAMES = 5
_DEFAULT_BURST_INTERVAL = 0.2

_FORMATS = frozenset({"png", "jpeg"})

_ELEMENT_CLIP_SCRIPT = """(selector) => {
  const element = document.querySelector(selector);
  if (!element) { return null; }
  const rect = element.getBoundingClientRect();
  if (rect.width < 1 || rect.height < 1) { return null; }
  const pad = 2;
  const root = document.documentElement;
  const x = Math.max(0, rect.left + window.scrollX - pad);
  const y = Math.max(0, rect.top + window.scrollY - pad);
  const right = Math.min(root.scrollWidth, rect.right + window.scrollX + pad);
  const bottom = Math.min(root.scrollHeight, rect.bottom + window.scrollY + pad);
  return JSON.stringify({
    x: x,
    y: y,
    width: Math.max(1, right - x),
    height: Math.max(1, bottom - y),
  });
}"""

_DOCUMENT_CLIP_SCRIPT = """(() => {
  const root = document.documentElement;
  return JSON.stringify({
    x: 0,
    y: 0,
    width: Math.max(root.scrollWidth, window.innerWidth),
    height: Math.max(root.scrollHeight, window.innerHeight),
  });
})()"""

_VIEWPORT_CLIP_SCRIPT = """(() => JSON.stringify({
  x: 0,
  y: 0,
  width: window.innerWidth,
  height: window.innerHeight,
}))()"""

_FREEZE_SCRIPT = """(function(token) {
  const id = token === undefined || token === null ? 'default' : String(token);
  let state = window.__browserStealthShotFreeze;
  if (state && typeof state === 'object' && state.tokens) {
    state.tokens[id] = true;
    return true;
  }
  const paused = [];
  if (document.getAnimations) {
    for (const animation of document.getAnimations()) {
      try {
        if (animation.playState === "running") {
          animation.pause();
          paused.push(animation);
        }
      } catch (error) {}
    }
  }
  const queue = [];
  const nativeRaf = window.requestAnimationFrame.bind(window);
  const nativeCancel = window.cancelAnimationFrame.bind(window);
  state = {
    raf: nativeRaf,
    cancel: nativeCancel,
    paused: paused,
    queue: queue,
    tokens: {},
  };
  state.tokens[id] = true;
  window.__browserStealthShotFreeze = state;
  window.requestAnimationFrame = (callback) => {
    queue.push(callback);
    return 0;
  };
  window.cancelAnimationFrame = () => {};
  return true;
})"""

_THAW_SCRIPT = """(function(token) {
  const id = token === undefined || token === null ? 'default' : String(token);
  const saved = window.__browserStealthShotFreeze;
  if (!saved) { return false; }
  if (saved.tokens && Object.prototype.hasOwnProperty.call(saved.tokens, id)) {
    delete saved.tokens[id];
  }
  if (saved.tokens && Object.keys(saved.tokens).length > 0) { return true; }
  window.requestAnimationFrame = saved.raf;
  window.cancelAnimationFrame = saved.cancel;
  for (const animation of saved.paused) {
    try { animation.play(); } catch (error) {}
  }
  const pending = saved.queue.splice(0, saved.queue.length);
  delete window.__browserStealthShotFreeze;
  for (const callback of pending) { saved.raf(callback); }
  return true;
})"""


def _uses_save_screenshot(tab: Any) -> bool:
    """Проверяет, что перед нами nodriver-вкладка со штатным снимком."""
    return callable(getattr(tab, "save_screenshot", None))


def _validate_image_format(image_format: str) -> None:
    if image_format not in _FORMATS:
        raise ValueError(f"Формат снимка должен быть 'png' или 'jpeg', получено: {image_format!r}.")


def _validate_scale(scale: float) -> None:
    valid = isinstance(scale, int | float) and not isinstance(scale, bool) and 0 < float(scale) <= 8
    if not valid:
        raise ValueError(
            f"Масштаб снимка должен быть числом в диапазоне (0, 8], получено: {scale!r}."
        )


def _normalize_clip(clip: Sequence[float]) -> Clip:
    """Приводит прямоугольник к кортежу `(x, y, width, height)` и проверяет границы."""
    try:
        x, y, width, height = (float(value) for value in clip)
    except (TypeError, ValueError) as exc:
        raise ValueError("clip должен содержать четыре числа: x, y, width, height.") from exc
    if x < 0 or y < 0:
        raise ValueError("clip не может начинаться левее или выше левого верхнего угла документа.")
    if width < 1 or height < 1:
        raise ValueError("Ширина и высота clip должны быть не меньше 1 пикселя.")
    return (x, y, width, height)


def _parse_rect(raw: Any) -> dict[str, Any] | None:
    """Разбирает ответ JS: JSON-строку, dict Playwright или None."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _clip_from_rect(raw: Any, label: str) -> Clip:
    rect = _parse_rect(raw)
    if rect is None:
        raise InspectionError(f"Не удалось определить границы: {label}.")
    try:
        return _normalize_clip((rect["x"], rect["y"], rect["width"], rect["height"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise InspectionError(f"Не удалось определить границы: {label}.") from exc


async def _evaluate(tab: Any, expression: str, arg: str | None = None, *, timeout: float) -> Any:
    """Выполняет JavaScript на вкладке nodriver или Playwright-странице."""
    evaluate = getattr(tab, "evaluate", None)
    if not callable(evaluate):
        raise InspectionError("Вкладка не поддерживает evaluate: нужен nodriver или Playwright.")
    try:
        if arg is None:
            call = evaluate(expression)
        elif _uses_save_screenshot(tab):
            call = evaluate(f"({expression})({json.dumps(arg, ensure_ascii=False)})")
        else:
            call = evaluate(expression, arg)
        if inspect.isawaitable(call):
            return await asyncio.wait_for(call, timeout=timeout)
    except TimeoutError as exc:
        raise InspectionError(f"Таймаут выполнения JavaScript за {timeout} с.") from exc
    except InspectionError:
        raise
    except Exception as exc:
        raise InspectionError(f"JavaScript завершился ошибкой: {exc}") from exc
    return call


async def _resolve_clip(
    tab: Any,
    selector: str | None,
    clip: Sequence[float] | None,
    *,
    full_page: bool,
    scale: float,
    timeout: float,
) -> Clip | None:
    """Вычисляет прямоугольник съёмки в координатах документа."""
    if selector is not None and clip is not None:
        raise ValueError("Укажите либо selector, либо clip, но не оба сразу.")
    if selector is not None:
        raw = await _evaluate(tab, _ELEMENT_CLIP_SCRIPT, selector, timeout=timeout)
        if _parse_rect(raw) is None:
            raise InspectionError(f"Элемент «{selector}» не найден или не имеет размеров.")
        return _clip_from_rect(raw, f"элемент «{selector}»")
    if clip is not None:
        return _normalize_clip(clip)
    if not full_page and scale == 1.0:
        return None
    expression = _DOCUMENT_CLIP_SCRIPT if full_page else _VIEWPORT_CLIP_SCRIPT
    raw = await _evaluate(tab, expression, timeout=timeout)
    return _clip_from_rect(raw, "страница" if full_page else "видимая область")


async def _freeze(tab: Any, *, timeout: float, token: str) -> bool:
    result = await _evaluate(tab, _FREEZE_SCRIPT, token, timeout=timeout)
    return bool(result)


async def _thaw(tab: Any, *, timeout: float, token: str) -> None:
    try:
        await _evaluate(tab, _THAW_SCRIPT, token, timeout=timeout)
    except Exception as exc:
        logger.debug("Не удалось снять заморозку анимаций: %s", exc)


def _decode_image(payload: Any, *, source: str) -> bytes:
    """Декодирует base64-ответ CDP или готовые байты Playwright."""
    data: Any = payload
    if isinstance(payload, dict):
        data = payload.get("data")
    elif not isinstance(payload, str | bytes):
        data = getattr(payload, "data", None)
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        try:
            return base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise InspectionError(f"{source} вернул не base64-данные.") from exc
    raise InspectionError(f"Неожиданный ответ {source}: {type(payload).__name__}.")


async def _capture_nodriver(
    tab: Any,
    *,
    full_page: bool,
    image_format: str,
    clip: Clip | None,
    scale: float,
    timeout: float,
) -> bytes:
    try:
        from nodriver.cdp import page as cdp_page
    except ImportError as exc:
        raise InspectionError("Для снимка экрана требуется установленный nodriver.") from exc

    viewport = None
    if clip is not None:
        x, y, width, height = clip
        viewport = cdp_page.Viewport(x=x, y=y, width=width, height=height, scale=scale)
    command = cdp_page.capture_screenshot(
        format_=image_format,
        clip=viewport,
        capture_beyond_viewport=full_page or clip is not None,
    )
    send = getattr(tab, "send", None)
    if not callable(send):
        raise InspectionError("Вкладка не поддерживает CDP-метод send.")
    try:
        result = send(command)
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, timeout=timeout)
    except TimeoutError as exc:
        raise InspectionError(f"Таймаут снимка экрана за {timeout} с.") from exc
    except InspectionError:
        raise
    except Exception as exc:
        raise InspectionError(f"Не удалось сделать снимок экрана: {exc}") from exc
    return _decode_image(result, source="CDP Page.captureScreenshot")


async def _capture_playwright_cdp(
    tab: Any,
    *,
    image_format: str,
    clip: Clip | None,
    scale: float,
    timeout: float,
) -> bytes:
    """Снимает Playwright-страницу через CDP ради произвольного масштаба."""
    context = getattr(tab, "context", None)
    new_session = getattr(context, "new_cdp_session", None)
    if not callable(new_session):
        raise InspectionError(
            "Масштабирование снимка (scale) требует Chromium/CDP: "
            "у Playwright-страницы нет new_cdp_session."
        )
    session = new_session(tab)
    if inspect.isawaitable(session):
        session = await asyncio.wait_for(session, timeout=timeout)
    try:
        params: dict[str, Any] = {"format": image_format, "captureBeyondViewport": True}
        if clip is not None:
            x, y, width, height = clip
            params["clip"] = {
                "x": x,
                "y": y,
                "width": width,
                "height": height,
                "scale": scale,
            }
        result = session.send("Page.captureScreenshot", params)
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, timeout=timeout)
        return _decode_image(result, source="CDP Page.captureScreenshot")
    finally:
        detach = getattr(session, "detach", None)
        if callable(detach):
            try:
                detached = detach()
                if inspect.isawaitable(detached):
                    await detached
            except Exception as exc:
                logger.debug("Не удалось закрыть CDP-сессию снимка: %s", exc)


async def _capture_playwright(
    tab: Any,
    *,
    full_page: bool,
    image_format: str,
    clip: Clip | None,
    scale: float,
    timeout: float,
) -> bytes:
    if scale != 1.0:
        return await _capture_playwright_cdp(
            tab,
            image_format=image_format,
            clip=clip,
            scale=scale,
            timeout=timeout,
        )
    options: dict[str, Any] = {
        "type": image_format,
        "full_page": full_page,
        "caret": "hide",
        "timeout": timeout * 1000,
    }
    if clip is not None:
        x, y, width, height = clip
        options["clip"] = {"x": x, "y": y, "width": width, "height": height}
        options["full_page"] = False
    try:
        result = tab.screenshot(**options)
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, timeout=timeout)
    except TimeoutError as exc:
        raise InspectionError(f"Таймаут снимка экрана за {timeout} с.") from exc
    except InspectionError:
        raise
    except Exception as exc:
        raise InspectionError(f"Не удалось сделать снимок экрана: {exc}") from exc
    if isinstance(result, bytes):
        return result
    raise InspectionError(f"Неожиданный ответ screenshot: {type(result).__name__}.")


async def _capture(
    tab: Any,
    *,
    full_page: bool,
    image_format: str,
    clip: Clip | None,
    scale: float,
    timeout: float,
) -> bytes:
    if _uses_save_screenshot(tab):
        return await _capture_nodriver(
            tab,
            full_page=full_page,
            image_format=image_format,
            clip=clip,
            scale=scale,
            timeout=timeout,
        )
    if callable(getattr(tab, "screenshot", None)):
        return await _capture_playwright(
            tab,
            full_page=full_page,
            image_format=image_format,
            clip=clip,
            scale=scale,
            timeout=timeout,
        )
    raise InspectionError("Вкладка не поддерживает снимки: нужен nodriver или Playwright.")


def _deliver(data: bytes, path: Path | str | None, as_base64: bool) -> str:
    """Сохраняет кадр в файл или возвращает base64-строку."""
    if as_base64 or path is None:
        return base64.b64encode(data).decode("ascii")
    target = Path(path)
    if str(target.parent) not in ("", "."):
        ensure_dir(target.parent)
    atomic_write(target, data, mode="wb")
    return str(target)


def _frame_paths(path: Path | str | None, frames: int, image_format: str) -> list[Path | None]:
    if path is None:
        return [None] * frames
    base = Path(path)
    if frames == 1:
        return [base]
    suffix = base.suffix or f".{image_format}"
    return [base.with_name(f"{base.stem}-{index:02d}{suffix}") for index in range(1, frames + 1)]


async def _legacy_nodriver_screenshot(
    tab: Any,
    path: Path | str | None,
    *,
    full_page: bool,
    image_format: str,
    as_base64: bool,
    timeout: float,
) -> str:
    """Прежний быстрый путь: штатный save_screenshot вкладки nodriver."""
    save_screenshot = tab.save_screenshot
    target: str = "auto"
    if path is not None:
        target_path = Path(path)
        if target_path.parent and str(target_path.parent) not in ("", "."):
            ensure_dir(target_path.parent)
        target = str(target_path)

    try:
        result = save_screenshot(
            target,
            format=image_format,
            full_page=full_page,
            as_base64=as_base64,
        )
        if asyncio.iscoroutine(result):
            result = await asyncio.wait_for(result, timeout=timeout)
    except TimeoutError as exc:
        raise InspectionError(f"Таймаут снимка экрана за {timeout} с.") from exc
    except Exception as exc:
        raise InspectionError(f"Не удалось сделать снимок экрана: {exc}") from exc

    if not isinstance(result, str):
        raise InspectionError(f"Неожиданный ответ save_screenshot: {type(result).__name__}.")
    return result


async def screenshot(
    tab: Any,
    path: Path | str | None = None,
    *,
    full_page: bool = False,
    image_format: str = "png",
    as_base64: bool = False,
    selector: str | None = None,
    clip: Sequence[float] | None = None,
    freeze: bool = False,
    scale: float = 1.0,
    timeout: float = 15.0,
) -> str:
    """Делает снимок экрана вкладки и возвращает путь к файлу или base64.

    Поддерживает nodriver-вкладки и Playwright-страницы. Для canvas-капч,
    мелкого текста и сложной вёрстки доступны обрезка по элементу или
    прямоугольнику, заморозка анимаций и масштаб пикселей.

    Args:
        tab: Вкладка nodriver или страница Playwright.
        path: Путь к файлу; None — base64-строка (для nodriver без
            дополнительных опций браузер сам выбирает имя файла).
        full_page: Захватывать ли страницу целиком, а не только видимую область.
            Игнорируется, если заданы ``selector`` или ``clip``.
        image_format: Формат изображения (``png`` или ``jpeg``).
        as_base64: Вернуть base64-строку вместо пути к файлу.
        selector: CSS-селектор элемента, по границам которого обрезается снимок.
        clip: Прямоугольник ``(x, y, width, height)`` в координатах документа.
        freeze: Приостановить CSS-анимации, переходы и ``requestAnimationFrame``
            на время снимка.
        scale: Масштаб пикселей снимка; ``2.0`` удваивает разрешение и помогает
            читать мелкий текст. Для Playwright требуется Chromium/CDP.
        timeout: Таймаут снимка в секундах.

    Returns:
        Путь к сохранённому файлу или base64-строка.

    Raises:
        InspectionError: Если вкладка не поддерживает снимки, элемент не найден,
            запись завершилась ошибкой или превышен таймаут.
        ValueError: Если формат, масштаб, ``clip`` или сочетание ``selector``
            и ``clip`` некорректны.

    Example:
        >>> from browser_stealth import inspect
        >>> png_path = await inspect.screenshot(tab, "page.png")
        >>> captcha = await inspect.screenshot(
        ...     tab, "captcha.png", selector="#captcha", scale=2, freeze=True
        ... )
    """
    _validate_image_format(image_format)
    _validate_scale(scale)

    if (
        selector is None
        and clip is None
        and not freeze
        and scale == 1.0
        and _uses_save_screenshot(tab)
    ):
        return await _legacy_nodriver_screenshot(
            tab,
            path,
            full_page=full_page,
            image_format=image_format,
            as_base64=as_base64,
            timeout=timeout,
        )

    resolved_clip = await _resolve_clip(
        tab,
        selector,
        clip,
        full_page=full_page,
        scale=scale,
        timeout=timeout,
    )
    freeze_token = uuid4().hex
    frozen = await _freeze(tab, timeout=timeout, token=freeze_token) if freeze else False
    try:
        data = await _capture(
            tab,
            full_page=full_page and resolved_clip is None,
            image_format=image_format,
            clip=resolved_clip,
            scale=scale,
            timeout=timeout,
        )
    finally:
        if frozen:
            await _thaw(tab, timeout=timeout, token=freeze_token)
    return _deliver(data, path, as_base64)


async def burst(
    tab: Any,
    frames: int = _DEFAULT_BURST_FRAMES,
    interval: float = _DEFAULT_BURST_INTERVAL,
    *,
    path: Path | str | None = None,
    image_format: str = "png",
    as_base64: bool = False,
    selector: str | None = None,
    clip: Sequence[float] | None = None,
    freeze: bool = False,
    scale: float = 1.0,
    timeout: float = 15.0,
) -> list[str]:
    """Снимает серию кадров одной области через равные интервалы.

    Нужна для canvas-капч и анимированных виджетов: несколько кадров позволяют
    собрать полное изображение или выбрать читаемый. Прямоугольник съёмки
    вычисляется один раз, поэтому кадры совпадают по геометрии.

    Args:
        tab: Вкладка nodriver или страница Playwright.
        frames: Количество кадров (от 1 до 100).
        interval: Пауза между кадрами в секундах.
        path: Базовый путь файла; кадры получают суффикс ``-01``, ``-02`` и т. д.
            None — base64-строки.
        image_format: Формат изображения (``png`` или ``jpeg``).
        as_base64: Вернуть base64-строки вместо путей к файлам.
        selector: CSS-селектор области съёмки.
        clip: Прямоугольник ``(x, y, width, height)`` в координатах документа.
        freeze: Заморозить анимации на всю серию кадров. Для анимированной капчи
            оставляйте ``False``, иначе кадры совпадут.
        scale: Масштаб пикселей каждого кадра.
        timeout: Таймаут одного кадра в секундах.

    Returns:
        Список путей к файлам или base64-строк в порядке съёмки.

    Raises:
        InspectionError: Если вкладка не поддерживает снимки, элемент не найден,
            запись завершилась ошибкой или превышен таймаут.
        ValueError: Если формат, масштаб, количество кадров, интервал, ``clip``
            или сочетание ``selector`` и ``clip`` некорректны.
    """
    _validate_image_format(image_format)
    _validate_scale(scale)
    if isinstance(frames, bool) or not isinstance(frames, int) or not 1 <= frames <= 100:
        raise ValueError(f"Количество кадров должно быть от 1 до 100, получено: {frames}.")
    if (
        isinstance(interval, bool)
        or not isinstance(interval, int | float)
        or not math.isfinite(interval)
        or interval < 0
    ):
        raise ValueError(f"Интервал между кадрами не может быть отрицательным: {interval}.")

    resolved_clip = await _resolve_clip(
        tab,
        selector,
        clip,
        full_page=False,
        scale=scale,
        timeout=timeout,
    )
    targets = _frame_paths(path, frames, image_format)
    freeze_token = uuid4().hex
    frozen = await _freeze(tab, timeout=timeout, token=freeze_token) if freeze else False
    results: list[str] = []
    try:
        for index in range(frames):
            if index:
                await asyncio.sleep(interval)
            data = await _capture(
                tab,
                full_page=False,
                image_format=image_format,
                clip=resolved_clip,
                scale=scale,
                timeout=timeout,
            )
            results.append(_deliver(data, targets[index], as_base64))
    finally:
        if frozen:
            await _thaw(tab, timeout=timeout, token=freeze_token)
    return results


__all__ = ["Clip", "burst", "screenshot"]
