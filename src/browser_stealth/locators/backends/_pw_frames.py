"""Работа с фреймами, документами, поколениями и hit-test для Playwright."""

from __future__ import annotations

import hashlib
import weakref
from typing import Any

from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators.backends._js import build_hit_test_at_point_script
from browser_stealth.locators.backends.protocol import (
    DocumentIdentity,
    FrameLocalPoint,
    HitTestOutcome,
    TopLevelPoint,
)
from browser_stealth.locators.models import FrameSpec

_FRAME_GENERATIONS: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()
_ATTACHED_LISTENERS: weakref.WeakSet[Any] = weakref.WeakSet()
_PAGE_DOC_STATES: weakref.WeakKeyDictionary[Any, dict[tuple[str, ...], tuple[Any, str, str]]] = (
    weakref.WeakKeyDictionary()
)


def attach_navigation_listener(page_or_frame: Any) -> int:
    """Регистрирует weak-слушатель навигации на Page/Frame и возвращает поколение.

    Args:
        page_or_frame: Объект ``Page`` или ``Frame`` Playwright.

    Returns:
        Текущий счётчик поколений навигации страницы.
    """
    page = getattr(page_or_frame, "page", page_or_frame)
    if page not in _FRAME_GENERATIONS:
        _FRAME_GENERATIONS[page] = 1
    if page not in _ATTACHED_LISTENERS:
        page_ref = weakref.ref(page)

        def _bump(*_args: Any) -> None:
            target = page_ref()
            if target is not None:
                _FRAME_GENERATIONS[target] = _FRAME_GENERATIONS.get(target, 1) + 1

        on_fn = getattr(page, "on", None)
        if callable(on_fn):
            on_fn("framenavigated", _bump)
            _ATTACHED_LISTENERS.add(page)
    return _FRAME_GENERATIONS.get(page, 1)


def get_page_doc_states(page: Any) -> dict[tuple[str, ...], tuple[Any, str, str]]:
    """Возвращает словарь сохранённых ``DocumentHandle`` по пути фреймов для страницы.

    Args:
        page: Объект ``Page`` Playwright.

    Returns:
        Словарь ``frame_path -> (doc_handle, url, token)``.
    """
    if page not in _PAGE_DOC_STATES:
        _PAGE_DOC_STATES[page] = {}
    return _PAGE_DOC_STATES[page]


def get_pw_frame_path(page: Any, frame: Any) -> tuple[tuple[str, ...], str]:
    """Вычисляет стабильный путь и идентификатор frame относительно main frame страницы.

    Args:
        page: Объект ``Page`` Playwright.
        frame: Целевой ``Frame`` (может быть ``main_frame``).

    Returns:
        Кортеж ``(frame_path, frame_id)``; для main frame — ``((), "main")``.
    """
    main_frame = getattr(page, "main_frame", page)
    if frame is None or frame is main_frame or frame is page:
        return (), "main"
    chain: list[Any] = []
    cur = frame
    while cur is not None and cur is not main_frame:
        chain.append(cur)
        cur = getattr(cur, "parent_frame", None)
    chain.reverse()
    path: list[str] = []
    for idx, fr in enumerate(chain):
        name = str(getattr(fr, "name", "") or "")
        frame_id = hashlib.sha256(f"{idx}:{name}:{id(fr)}".encode()).hexdigest()[:12]
        path.append(frame_id)
    return tuple(path), path[-1]


async def resolve_pw_frame_path(
    target: Any,
    steps: tuple[FrameSpec, ...],
) -> tuple[Any, tuple[str, ...], str]:
    """Строго разрешает путь ``FrameSpec`` от текущего target.

    Args:
        target: Исходный ``Page`` или ``Frame``.
        steps: Последовательность шагов ``FrameSpec`` до целевого фрейма.

    Returns:
        Кортеж ``(frame_ctx, frame_path, frame_id)``.

    Raises:
        ElementNotFoundError: Если целевой фрейм не найден.
        AmbiguousElementError: Если по шагу найдено несколько фреймов.
    """
    current = getattr(target, "main_frame", target)
    path: list[str] = []
    for idx, step in enumerate(steps):
        child_frames = getattr(current, "child_frames", ())
        matched: list[Any] = []
        if step.selector is not None:
            probe = await current.evaluate_handle(
                """(sel) => Array.from(document.querySelectorAll(sel))""",
                step.selector,
            )
            count = int(await probe.evaluate("(arr) => arr.length"))
            if count == 0:
                await probe.dispose()
                raise ElementNotFoundError(
                    "Целевой iframe по селектору не найден", operation="resolve"
                )
            if count > 1:
                await probe.dispose()
                raise AmbiguousElementError(
                    candidate_count=count,
                    safe_message="Найдено несколько iframe по селектору",
                    operation="resolve",
                )
            el = await probe.evaluate_handle("(arr) => arr[0]")
            await probe.dispose()
            content_frame = await el.content_frame()
            await el.dispose()
            if content_frame is None:
                raise ElementNotFoundError("Элемент не является iframe", operation="resolve")
            matched = [content_frame]
        elif step.name is not None:
            matched = [f for f in child_frames if getattr(f, "name", None) == step.name]
        elif step.url is not None:
            matched = [f for f in child_frames if getattr(f, "url", None) == step.url]

        if len(matched) == 0:
            raise ElementNotFoundError("Целевой frame не найден", operation="resolve")
        if len(matched) > 1:
            raise AmbiguousElementError(
                candidate_count=len(matched),
                safe_message="Найдено несколько подходящих frame",
                operation="resolve",
            )
        current = matched[0]
        frame_id = hashlib.sha256(
            f"{idx}:{getattr(current, 'name', '')}:{id(current)}".encode()
        ).hexdigest()[:12]
        path.append(frame_id)

    final_id = path[-1] if path else "main"
    return current, tuple(path), final_id


async def get_pw_document_identity(
    *,
    frame_ctx: Any,
    frame_path: tuple[str, ...],
    frame_id: str,
    target_key: str,
    generation: int,
    doc_handles: dict[tuple[str, ...], tuple[Any, str, str]],
) -> DocumentIdentity:
    """Фиксирует ``JSHandle`` на ``document`` и baseline URL для проверки живости.

    Args:
        frame_ctx: Контекст фрейма Playwright.
        frame_path: Путь фреймов от корня.
        frame_id: Идентификатор фрейма.
        target_key: Ключ цели.
        generation: Текущее поколение навигации.
        doc_handles: Кэш ``DocumentHandle`` для страницы.

    Returns:
        Снимок идентичности документа ``DocumentIdentity``.
    """
    url = str(getattr(frame_ctx, "url", "") or "")
    old = doc_handles.get(frame_path)
    if old is not None:
        old_handle, old_url, old_token = old
        if old_url == url:
            try:
                same = await frame_ctx.evaluate("(saved) => saved === document", old_handle)
                if same:
                    return DocumentIdentity(
                        target_key=target_key,
                        frame_path=frame_path,
                        frame_id=frame_id,
                        generation=generation,
                        url=url,
                        document_token=old_token,
                    )
            except Exception:
                pass
        try:
            await old_handle.dispose()
        except Exception:
            pass
    doc_handle = await frame_ctx.evaluate_handle("() => document")
    token = f"pwdoc-{id(doc_handle)}"
    doc_handles[frame_path] = (doc_handle, url, token)
    return DocumentIdentity(
        target_key=target_key,
        frame_path=frame_path,
        frame_id=frame_id,
        generation=generation,
        url=url,
        document_token=token,
    )


async def pw_frame_content_origin(page: Any, frame_ctx: Any) -> FrameLocalPoint:
    """Вычисляет content origin дочернего frame относительно top-level viewport.

    Args:
        page: Объект ``Page`` Playwright.
        frame_ctx: Целевой ``Frame`` или ``Page``.

    Returns:
        Смещение левого верхнего угла контента фрейма.

    Raises:
        UnsupportedCapabilityError: Если не удалось получить ``frame_element``.
    """
    if frame_ctx is page or frame_ctx == getattr(page, "main_frame", None):
        return FrameLocalPoint(0.0, 0.0)
    chain: list[Any] = []
    cur = frame_ctx
    while cur is not None and cur != getattr(page, "main_frame", None):
        chain.append(cur)
        cur = getattr(cur, "parent_frame", None)
    ox, oy = 0.0, 0.0
    for fr in reversed(chain):
        frame_el = await fr.frame_element()
        if frame_el is None:
            raise UnsupportedCapabilityError(
                "Невозможно определить геометрию frame", operation="action"
            )
        origin = await frame_el.evaluate(
            """(el) => {
              const r = el.getBoundingClientRect();
              return { x: r.left + (el.clientLeft || 0), y: r.top + (el.clientTop || 0) };
            }"""
        )
        await frame_el.dispose()
        ox += float(origin["x"])
        oy += float(origin["y"])
    return FrameLocalPoint(ox, oy)


async def pw_hit_test_top_level(
    page: Any,
    frame_ctx: Any,
    handle: Any | None,
    point: TopLevelPoint,
) -> HitTestOutcome:
    """Проверяет перекрытие от top-level документа до целевого frame.

    Args:
        page: Объект ``Page`` Playwright.
        frame_ctx: Контекст целевого фрейма.
        handle: Ожидаемый ``ElementHandle`` или ``None``.
        point: Точка в координатах top-level viewport.

    Returns:
        Результат проверки перекрытия ``HitTestOutcome``.
    """
    main_frame = getattr(page, "main_frame", page)
    if frame_ctx is not main_frame and frame_ctx is not page:
        frame_el = await frame_ctx.frame_element()
        parent_frame = getattr(frame_ctx, "parent_frame", main_frame)
        if frame_el is not None and parent_frame is not None:
            parent_origin = await pw_frame_content_origin(page, parent_frame)
            local_x = point.x - parent_origin.x
            local_y = point.y - parent_origin.y
            parent_res = await parent_frame.evaluate(
                build_hit_test_at_point_script(),
                {"x": local_x, "y": local_y, "target": frame_el},
            )
            await frame_el.dispose()
            if parent_res.get("status") not in {"target", "descendant"}:
                return HitTestOutcome(
                    status=parent_res.get("status", "overlay"),
                    top_element=parent_res.get("top_element"),
                )

    origin = await pw_frame_content_origin(page, frame_ctx)
    local_pt = {"x": point.x - origin.x, "y": point.y - origin.y, "target": handle}
    res = await frame_ctx.evaluate(build_hit_test_at_point_script(), local_pt)
    return HitTestOutcome(status=res.get("status", "no_hit"), top_element=res.get("top_element"))


__all__ = [
    "attach_navigation_listener",
    "get_page_doc_states",
    "get_pw_document_identity",
    "get_pw_frame_path",
    "pw_frame_content_origin",
    "pw_hit_test_top_level",
    "resolve_pw_frame_path",
]
