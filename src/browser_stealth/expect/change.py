"""Действие с наблюдением результата: ``expect.change``.

Примитив отвечает на вопрос «сработало ли действие и что именно произошло».
Порядок работы: снимок отпечатка страницы → действие → быстрое слежение
(``MutationObserver`` плюс покадровая выборка) → типизированный результат
``{changed, what, transient, duration_ms}``.

Ключевой сценарий — короткий отклик, который поллинг пропускает: класс
``verify-button-wrong`` живёт 250–300 мс и исчезает. Наблюдатель фиксирует и
появление, и откат, поэтому результат получает ``transient=True`` и реальную
длительность отклика.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from browser_stealth.exceptions import ChangeObservationError
from browser_stealth.logging import get_logger
from browser_stealth.redaction import safe_message

from ._scripts_change import (
    _JS_CHANGE_PROBE,
    _JS_CHANGE_SNAPSHOT,
    _JS_CHANGE_STATE,
    _JS_CHANGE_STOP,
    _JS_CHANGE_WATCH,
)

logger = get_logger(__name__)

__all__ = ["ChangeEvent", "ChangeResult", "change"]

_ACTION_ERROR_LIMIT = 500
"""Сколько символов текста отклика хранить в описании ошибки действия."""

_SNAPSHOT_ATTEMPTS = 3
"""Сколько раз пытаться снять финальный отпечаток при сбоях ``evaluate``."""

_MAX_CONSECUTIVE_EVAL_FAILURES = 3
"""Сколько подряд сбоев чтения журнала считать потерей доступности вкладки."""


class ChangeEvent(BaseModel):
    """Одно событие журнала наблюдения за страницей.

    Attributes:
        at_ms: Метка ``performance.now`` в момент события, мс.
        kind: Тип события: ``attr``, ``text``, ``childList`` или ``frame``.
        target: Компактный путь до узла (``button#verify.btn``).
        name: Имя атрибута, ``#text`` или список изменившихся ключей кадра.
        from_value: Предыдущее значение атрибута или текста.
        to_value: Новое значение атрибута или текста.
        added: Сколько узлов добавлено (для ``childList``).
        removed: Сколько узлов удалено (для ``childList``).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    at_ms: float = 0.0
    kind: str = ""
    target: str = ""
    name: str = ""
    from_value: str = ""
    to_value: str = ""
    added: int = 0
    removed: int = 0


class ChangeResult(BaseModel):
    """Типизированный результат действия с наблюдением.

    Attributes:
        changed: Было ли хоть одно наблюдаемое изменение (включая откатившееся).
        what: Машинно-читаемые метки изменений (``class:verify-button-wrong``,
            ``text``, ``dom``, ``url``, ``scroll``, ``navigation``, ...).
        transient: Отклик был и полностью откатился к исходному состоянию;
            при навигации всегда ``False``.
        duration_ms: Длительность отклика от первого до последнего события, мс.
        elapsed_ms: Полное время наблюдения, мс.
        settled: Наблюдение остановлено по тишине, а не по таймауту.
        timed_out: За время ожидания ничего не произошло. Это не «не дождались
            тишины»: непрерывно меняющаяся страница даёт ``changed=True``,
            ``settled=False`` и ``timed_out=False``.
        final_changed: Конечное состояние отличается от исходного снимка.
        final_snapshot_available: Удалось ли снять финальный отпечаток.
            ``False`` означает, что откат не подтверждён: состояние страницы
            после действия неизвестно, и ``transient`` не выставляется.
        events: Журнал событий в порядке поступления.
        frames: Сколько кадров успел снять наблюдатель.
        dropped_events: Сколько событий отброшено из-за лимита ``max_events``.
        action_error: Описание ошибки действия, если оно упало; наблюдение при
            этом всё равно собрано.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    changed: bool = False
    what: tuple[str, ...] = ()
    transient: bool = False
    duration_ms: float = 0.0
    elapsed_ms: float = 0.0
    settled: bool = False
    timed_out: bool = False
    final_changed: bool = False
    final_snapshot_available: bool = True
    events: tuple[ChangeEvent, ...] = ()
    frames: int = 0
    dropped_events: int = 0
    action_error: str | None = None

    def __bool__(self) -> bool:
        """Позволяет писать ``if result:`` вместо ``if result.changed:``."""
        return self.changed


def _normalise_selectors(selectors: Sequence[str] | str | None) -> tuple[str, ...]:
    """Приводит селекторы к кортежу непустых строк."""
    if selectors is None:
        return ()
    if isinstance(selectors, str):
        stripped = selectors.strip()
        return (stripped,) if stripped else ()
    return tuple(item.strip() for item in selectors if isinstance(item, str) and item.strip())


def _as_float(value: Any, default: float = 0.0) -> float:
    """Безопасно приводит значение к ``float``."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_strings(value: Any) -> list[str]:
    """Приводит список классов (или строку) к списку непустых строк."""
    if isinstance(value, str):
        return [item for item in value.split() if item]
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if str(item)]
    return []


def _class_labels(before: Any, after: Any) -> list[str]:
    """Возвращает метки ``class:<имя>`` для добавленных и убранных классов."""
    old = set(_as_strings(before))
    new = set(_as_strings(after))
    return [f"class:{name}" for name in sorted(old.symmetric_difference(new))]


def _control_labels(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """Сравнивает состояние отслеживаемых селекторов."""
    labels: list[str] = []
    for selector in sorted(set(before) | set(after)):
        old = before.get(selector)
        new = after.get(selector)
        if not isinstance(old, Mapping) or not isinstance(new, Mapping):
            if old != new:
                labels.append(f"visible:{selector}")
            continue
        if old.get("visible") != new.get("visible"):
            labels.append(f"visible:{selector}")
        if old.get("disabled") != new.get("disabled"):
            labels.append(f"disabled:{selector}")
        if old.get("value") != new.get("value"):
            labels.append(f"value:{selector}")
        if old.get("text") != new.get("text"):
            labels.append(f"text:{selector}")
        labels.extend(_class_labels(old.get("classes"), new.get("classes")))
    return labels


def _diff_labels(initial: Mapping[str, Any], final: Mapping[str, Any]) -> list[str]:
    """Сравнивает два полных отпечатка страницы и возвращает метки различий."""
    labels: list[str] = []
    if initial.get("url") != final.get("url"):
        labels.append("url")
    if initial.get("title") != final.get("title"):
        labels.append("title")
    if initial.get("text") != final.get("text"):
        labels.append("text")
    if initial.get("nodes") != final.get("nodes"):
        labels.append("dom")
    if initial.get("scroll") != final.get("scroll"):
        labels.append("scroll")
    labels.extend(_class_labels(initial.get("bodyClasses"), final.get("bodyClasses")))
    controls_before = initial.get("controls")
    controls_after = final.get("controls")
    if isinstance(controls_before, Mapping) and isinstance(controls_after, Mapping):
        labels.extend(_control_labels(controls_before, controls_after))
    return labels


def _diff_probe_labels(initial: Mapping[str, Any], probe: Mapping[str, Any]) -> list[str]:
    """Сравнивает отпечаток с дешёвой пробой документа после навигации."""
    labels: list[str] = []
    if initial.get("url") != probe.get("url"):
        labels.append("url")
    if initial.get("title") != probe.get("title"):
        labels.append("title")
    return labels


def _merge_labels(
    primary: Sequence[str],
    secondary: Sequence[str],
) -> tuple[str, ...]:
    """Объединяет метки, сохраняя порядок первого появления."""
    merged: list[str] = []
    seen: set[str] = set()
    for label in (*primary, *secondary):
        if not label or label in seen:
            continue
        seen.add(label)
        merged.append(label)
    return tuple(merged)


def _labels_from_events(events: Sequence[ChangeEvent]) -> list[str]:
    """Выводит метки изменений из журнала событий в порядке поступления."""
    labels: list[str] = []
    for event in events:
        if event.kind == "attr":
            if event.name == "class":
                labels.extend(_class_labels(event.from_value, event.to_value))
            elif event.name:
                labels.append(f"attr:{event.name}")
        elif event.kind == "text":
            labels.append("text")
        elif event.kind == "childList":
            labels.append("dom")
        elif event.kind == "frame":
            for key in (part.strip() for part in event.name.split(",")):
                if key in {"url", "title", "scroll", "controls"}:
                    labels.append(key)
                elif key == "readyState":
                    labels.append("ready")
        elif event.kind:
            labels.append(event.kind)
    return labels


def _to_event(payload: Mapping[str, Any]) -> ChangeEvent:
    """Преобразует запись журнала из JS в модель :class:`ChangeEvent`."""
    return ChangeEvent(
        at_ms=_as_float(payload.get("at")),
        kind=str(payload.get("kind") or ""),
        target=str(payload.get("target") or ""),
        name=str(payload.get("name") or ""),
        from_value=str(payload.get("from") or ""),
        to_value=str(payload.get("to") or ""),
        added=int(_as_float(payload.get("added"))),
        removed=int(_as_float(payload.get("removed"))),
    )


def _accepts_positional_argument(action: Callable[..., Any]) -> bool:
    """Определяет, ждёт ли действие обязательный позиционный аргумент."""
    try:
        signature = inspect.signature(action)
    except (TypeError, ValueError):
        return False
    for parameter in signature.parameters.values():
        if parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            return True
        if (
            parameter.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
            and parameter.default is inspect.Parameter.empty
        ):
            return True
    return False


async def _invoke_action(tab: Any, action: Any) -> None:
    """Вызывает действие, передавая ему вкладку, если это требуется.

    Args:
        tab: Вкладка (Playwright ``Page``, nodriver ``Tab`` и т.п.).
        action: Вызываемый объект, awaitable или ``None``.

    Raises:
        TypeError: Если ``action`` не вызываемый объект и не awaitable.
    """
    if action is None:
        return
    if not callable(action):
        if inspect.isawaitable(action):
            await action
            return
        raise TypeError("action должен быть вызываемым объектом или awaitable.")
    result = action(tab) if _accepts_positional_argument(action) else action()
    if inspect.isawaitable(result):
        await result


_EVAL_FAILED = object()
"""Маркер сбоя ``evaluate`` при ``strict=False``.

Отличает ошибку вызова от ``None``: ``None`` из JS значит «наблюдателя на
странице нет» (документ заменён навигацией), а сбой связи с вкладкой —
другой случай, на котором опрос нужно повторить.
"""

_CDP_TYPES = frozenset(
    {"array", "bigint", "boolean", "function", "number", "object", "string", "symbol", "undefined"}
)


def _is_pair_list(value: Sequence[Any]) -> bool:
    """Проверяет, что список является ответом nodriver в виде пар ``[key, value]``."""
    return bool(value) and all(
        isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[0], str)
        for item in value
    )


def _coerce_evaluate_result(raw: Any) -> Any:
    """Разворачивает ответ ``evaluate`` nodriver и JSON-строки.

    ``Tab.evaluate`` в nodriver возвращает список пар ``[key, RemoteObject]``
    либо CDP-обёртку ``{type, value}``. Без разворачивания словари состояния
    и снимка не распознаются как ``Mapping``.

    Args:
        raw: Сырой результат ``evaluate``.

    Returns:
        Значение с обычными dict/list/str/bool/числами.
    """
    if isinstance(raw, dict):
        if raw.get("type") in _CDP_TYPES and "value" in raw:
            return _coerce_evaluate_result(raw["value"])
        if (
            raw.get("type") in _CDP_TYPES
            and len(raw) <= 3
            and "value" not in raw
            and raw.get("type") in ("undefined", "object", "function", "symbol")
        ):
            return None
        return {str(key): _coerce_evaluate_result(item) for key, item in raw.items()}
    if isinstance(raw, (list, tuple)):
        if _is_pair_list(raw):
            mapped = {str(item[0]): _coerce_evaluate_result(item[1]) for item in raw}
            return _coerce_evaluate_result(mapped)
        return [_coerce_evaluate_result(item) for item in raw]
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped[:1] in ("{", "["):
            try:
                return _coerce_evaluate_result(json.loads(stripped))
            except (TypeError, ValueError):
                return raw
    return raw


async def _evaluate(
    tab: Any,
    expression: str,
    payload: Any = None,
    *,
    timeout: float,
    strict: bool,
) -> Any:
    """Выполняет JS-выражение на вкладке с ожиданием awaitable-результата.

    Args:
        tab: Вкладка с методом ``evaluate``.
        expression: JS-функция в виде ``function(...) {...}``.
        payload: Аргумент, передаваемый в JS-функцию, или ``None``.
        timeout: Предельное время ожидания результата, с.
        strict: Поднимать ли :class:`ChangeObservationError` при сбое.

    Returns:
        Результат ``evaluate``; ``None``, если наблюдателя на странице нет,
        или :data:`_EVAL_FAILED` при ошибке и ``strict=False``.

    Raises:
        ChangeObservationError: При сбое ``evaluate`` и ``strict=True``.
    """
    evaluate = getattr(tab, "evaluate", None)
    if not callable(evaluate):
        if strict:
            raise ChangeObservationError(
                "Вкладка не поддерживает evaluate: наблюдение изменений невозможно."
            )
        return _EVAL_FAILED
    if payload is None:
        script = f"({expression})()"
    else:
        script = f"({expression})({json.dumps(payload, ensure_ascii=False)})"
    try:
        result = evaluate(script)
        if inspect.isawaitable(result):
            result = await asyncio.wait_for(result, timeout=timeout)
        return _coerce_evaluate_result(result)
    except Exception as exc:
        if strict:
            raise ChangeObservationError(
                f"Ошибка evaluate при наблюдении изменений: {type(exc).__name__}"
            ) from exc
        logger.debug("expect.change: evaluate завершился ошибкой: %s", type(exc).__name__)
        return _EVAL_FAILED


async def change(
    tab: Any,
    action: Callable[..., Any] | Awaitable[Any] | None = None,
    *,
    selectors: Sequence[str] | str | None = None,
    timeout: float = 3.0,
    settle: float = 0.4,
    poll_interval: float = 0.05,
    text_limit: int = 4000,
    max_events: int = 400,
    eval_timeout: float = 10.0,
    raise_on_action_error: bool = False,
) -> ChangeResult:
    """Выполняет действие и наблюдает, что изменилось на странице.

    Снимает отпечаток страницы, ставит наблюдатель (``MutationObserver`` плюс
    покадровую выборку), выполняет действие и следит за журналом до первой
    тишины длиной ``settle``. Отклик, который появился и откатился (например,
    класс ошибки на 250–300 мс), попадает в результат с ``transient=True``.

    Args:
        tab: Вкладка с методом ``evaluate`` (Playwright ``Page``, nodriver ``Tab``).
        action: Действие: вызываемый объект, awaitable или ``None`` для пассивного
            наблюдения. Если у действия есть обязательный позиционный аргумент,
            ему передаётся вкладка.
        selectors: Селекторы, состояние которых нужно отслеживать дополнительно
            (классы, видимость, ``disabled``, значение и текст).
        timeout: Сколько секунд ждать первого изменения после действия.
        settle: Сколько секунд тишины считать завершением отклика.
        poll_interval: Период чтения журнала из браузера, с.
        text_limit: Сколько символов текста ``document.body`` хранить в отпечатке.
        max_events: Предел числа событий в журнале.
        eval_timeout: Предельное время одного вызова ``evaluate``, с.
        raise_on_action_error: Пробрасывать ли ошибку действия вместо записи в
            ``action_error``.

    Returns:
        :class:`ChangeResult` с признаками изменения, отката и длительностью.

    Raises:
        ValueError: Если ``timeout`` или ``poll_interval`` не положительны, либо
            ``settle`` отрицателен.
        ChangeObservationError: Если не удалось поставить наблюдатель или вкладка
            стала недоступна во время наблюдения.
    """
    if timeout <= 0:
        raise ValueError("timeout должен быть больше 0")
    if settle < 0:
        raise ValueError("settle не может быть отрицательным")
    if poll_interval <= 0:
        raise ValueError("poll_interval должен быть больше 0")

    started = time.monotonic()
    selector_list = _normalise_selectors(selectors)
    watch_token = uuid4().hex
    installed = await _evaluate(
        tab,
        _JS_CHANGE_WATCH,
        {
            "selectors": list(selector_list),
            "textLimit": text_limit,
            "maxEvents": max_events,
            "token": watch_token,
        },
        timeout=eval_timeout,
        strict=True,
    )
    if not isinstance(installed, dict) or not installed.get("ok"):
        raise ChangeObservationError("Не удалось установить наблюдатель изменений на странице.")
    raw_initial = installed.get("initial")
    initial: Mapping[str, Any] = raw_initial if isinstance(raw_initial, Mapping) else {}

    action_error: str | None = None
    state: Mapping[str, Any] | None = None
    navigation = False
    settled = False
    probe: Mapping[str, Any] | None = None
    final: Mapping[str, Any] | None = None
    snapshot_available = True

    try:
        if action is not None:
            try:
                await _invoke_action(tab, action)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                action_error = safe_message(exc)[:_ACTION_ERROR_LIMIT]
                logger.debug("expect.change: действие завершилось ошибкой: %s", action_error)
                if raise_on_action_error:
                    raise

        deadline = time.monotonic() + timeout
        consecutive_failures = 0
        while True:
            current = await _evaluate(
                tab,
                _JS_CHANGE_STATE,
                {"token": watch_token},
                timeout=eval_timeout,
                strict=False,
            )
            if current is _EVAL_FAILED:
                consecutive_failures += 1
                if consecutive_failures >= _MAX_CONSECUTIVE_EVAL_FAILURES:
                    raise ChangeObservationError(
                        "Вкладка стала недоступна во время наблюдения изменений."
                    )
                logger.debug("expect.change: журнал не прочитан, повтор опроса")
            elif current is None:
                consecutive_failures = 0
                navigation = True
                break
            elif isinstance(current, Mapping):
                consecutive_failures = 0
                if current.get("ok") is False:
                    logger.debug(
                        "expect.change: наблюдатель остановлен (%s)", current.get("reason")
                    )
                    break
                state = current
                events = current.get("events") or []
                if events:
                    last_at = _as_float(events[-1].get("at"))
                    quiet = (_as_float(current.get("now")) - last_at) / 1000.0
                    if quiet >= settle:
                        settled = True
                        break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(poll_interval, remaining))

        if navigation:
            raw_probe = await _evaluate(
                tab,
                _JS_CHANGE_PROBE,
                timeout=eval_timeout,
                strict=True,
            )
            probe = raw_probe if isinstance(raw_probe, Mapping) else {}
        else:
            snapshot: Any = _EVAL_FAILED
            for attempt in range(_SNAPSHOT_ATTEMPTS):
                snapshot = await _evaluate(
                    tab,
                    _JS_CHANGE_SNAPSHOT,
                    {"token": watch_token},
                    timeout=eval_timeout,
                    strict=False,
                )
                if (
                    snapshot is not _EVAL_FAILED
                    and isinstance(snapshot, Mapping)
                    and snapshot.get("ok", True)
                ):
                    break
                if attempt + 1 < _SNAPSHOT_ATTEMPTS:
                    await asyncio.sleep(poll_interval)
            raw_final = snapshot.get("fingerprint") if isinstance(snapshot, Mapping) else None
            final = raw_final if isinstance(raw_final, Mapping) else None
            snapshot_available = final is not None
    finally:
        await _evaluate(
            tab,
            _JS_CHANGE_STOP,
            {"token": watch_token},
            timeout=eval_timeout,
            strict=False,
        )

    raw_events = state.get("events") if state else []
    events = tuple(_to_event(item) for item in (raw_events or []) if isinstance(item, Mapping))

    if navigation:
        final_labels = _diff_probe_labels(initial, probe or {})
    elif final is not None:
        final_labels = _diff_labels(initial, final)
    else:
        final_labels = []

    what = _merge_labels(
        ["navigation"] if navigation else [],
        _merge_labels(_labels_from_events(events), final_labels),
    )
    changed = bool(events) or bool(final_labels) or navigation
    # Если финальный снимок недоступен, откат не подтверждён: не выдаём
    # недоступность снимка за transient-отклик.
    transient = (
        changed and not navigation and snapshot_available and not final_labels and bool(events)
    )
    duration_ms = 0.0
    if events:
        marks = [event.at_ms for event in events]
        duration_ms = max(marks) - min(marks)

    return ChangeResult(
        changed=changed,
        what=what,
        transient=transient,
        duration_ms=round(duration_ms, 3),
        elapsed_ms=round((time.monotonic() - started) * 1000.0, 3),
        settled=settled,
        timed_out=not changed,
        final_changed=bool(final_labels),
        final_snapshot_available=snapshot_available,
        events=events,
        frames=int(_as_float(state.get("frames"))) if state else 0,
        dropped_events=int(_as_float(state.get("dropped"))) if state else 0,
        action_error=action_error,
    )
