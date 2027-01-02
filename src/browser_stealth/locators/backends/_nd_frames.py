"""CDP-фреймы, трекинг поколений навигации и идентичность документов для nodriver."""

from __future__ import annotations

import json
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
    StaleTargetError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators.backends.protocol import DocumentIdentity
from browser_stealth.locators.models import FrameSpec

_TAB_NAV_GENERATIONS: dict[int, int] = {}
_TAB_LISTENERS: set[int] = set()


def require_nodriver_cdp() -> tuple[Any, Any, Any]:
    """Лениво импортирует CDP модули nodriver или поднимает ``UnsupportedCapabilityError``.

    Returns:
        Кортеж модулей ``(cdp_page, cdp_dom, cdp_input)``.

    Raises:
        UnsupportedCapabilityError: Если модули или требуемые CDP-методы недоступны.
    """
    try:
        import nodriver.cdp.dom as cdp_dom
        import nodriver.cdp.input_ as cdp_input
        import nodriver.cdp.page as cdp_page
    except Exception as exc:
        raise UnsupportedCapabilityError(
            "nodriver>=0.38 CDP модули недоступны", operation="resolve"
        ) from exc
    for attr in ("get_frame_tree", "capture_screenshot"):
        if not hasattr(cdp_page, attr):
            raise UnsupportedCapabilityError(
                f"nodriver.cdp.page.{attr} не поддерживается этой версией",
                operation="resolve",
            )
    if not hasattr(cdp_input, "dispatch_mouse_event"):
        raise UnsupportedCapabilityError(
            "nodriver.cdp.input_.dispatch_mouse_event не поддерживается",
            operation="action",
        )
    return cdp_page, cdp_dom, cdp_input


def ensure_nd_nav_listener(tab: Any) -> None:
    """Регистрирует слушатель ``NavigatedWithinDocument`` для вкладки nodriver.

    Args:
        tab: Вкладка nodriver (``Tab``).
    """
    tab_id = id(tab)
    if tab_id not in _TAB_NAV_GENERATIONS:
        _TAB_NAV_GENERATIONS[tab_id] = 1

        def _cleanup_tab(tid: int = tab_id) -> None:
            _TAB_NAV_GENERATIONS.pop(tid, None)
            _TAB_LISTENERS.discard(tid)

        weakref.finalize(tab, _cleanup_tab)
    if tab_id in _TAB_LISTENERS:
        return
    try:
        cdp_page, _, _ = require_nodriver_cdp()
    except UnsupportedCapabilityError:
        return
    nav_event = getattr(cdp_page, "NavigatedWithinDocument", None)
    add_handler = getattr(tab, "add_handler", None)
    if nav_event is not None and callable(add_handler):

        def _on_same_doc(_event: Any) -> None:
            if tab_id in _TAB_NAV_GENERATIONS:
                _TAB_NAV_GENERATIONS[tab_id] = _TAB_NAV_GENERATIONS.get(tab_id, 1) + 1

        try:
            add_handler(nav_event, _on_same_doc)
            _TAB_LISTENERS.add(tab_id)
        except Exception:
            pass


def get_nd_nav_generation(tab: Any, session_generation: int | None) -> int:
    """Возвращает текущее поколение навигации с учётом поколения сессии.

    Args:
        tab: Вкладка nodriver.
        session_generation: Счётчик поколений управляемой сессии или ``None``.

    Returns:
        Числовой идентификатор поколения.
    """
    nav_gen = _TAB_NAV_GENERATIONS.get(id(tab), 1)
    if session_generation is not None:
        nav_gen += session_generation * 100000
    return nav_gen


async def nd_frame_tree_info(tab: Any, frame_path: tuple[str, ...]) -> tuple[str, str]:
    """Возвращает ``(loader_id, url)`` через CDP ``Page.getFrameTree``.

    Args:
        tab: Вкладка nodriver.
        frame_path: Путь идентификаторов фреймов от корня.

    Returns:
        Кортеж ``(loader_id, url)``.

    Raises:
        StaleTargetError: Если целевой фрейм исчез из дерева фреймов.
    """
    cdp_page, _, _ = require_nodriver_cdp()
    tree = await tab.send(cdp_page.get_frame_tree())
    node = tree
    for step_id in frame_path:
        children = getattr(node, "child_frames", None) or []
        found = None
        for ch in children:
            ch_frame = getattr(ch, "frame", ch)
            if str(getattr(ch_frame, "id_", "")) == step_id:
                found = ch
                break
        if found is None:
            raise StaleTargetError("Целевой frame исчез из дерева фреймов", operation="resolve")
        node = found
    frame_obj = getattr(node, "frame", node)
    loader_id = str(getattr(frame_obj, "loader_id", "") or "")
    url = str(getattr(frame_obj, "url", "") or "")
    return loader_id, url


async def resolve_nd_frame_path(
    tab: Any,
    steps: tuple[FrameSpec, ...],
    eval_json: Callable[[str], Awaitable[Any]],
) -> tuple[Any, tuple[str, ...], str]:
    """Разрешает путь ``FrameSpec`` строго; при отсутствии шагов возвращает main tab.

    Args:
        tab: Вкладка nodriver.
        steps: Последовательность шагов ``FrameSpec`` до целевого фрейма.
        eval_json: Асинхронный вычислитель JS-выражений с возвратом JSON.

    Returns:
        Кортеж ``(frame_ctx, frame_path, frame_id)``.

    Raises:
        ElementNotFoundError: Если целевой фрейм не найден.
        AmbiguousElementError: Если по шагу найдено несколько фреймов.
    """
    cdp_page, _, _ = require_nodriver_cdp()
    tree = await tab.send(cdp_page.get_frame_tree())
    if not steps:
        frame_obj = getattr(tree, "frame", tree)
        return tab, (), str(getattr(frame_obj, "id_", "main"))

    current_node = tree
    path: list[str] = []
    for step in steps:
        children = getattr(current_node, "child_frames", None) or []
        matched: list[Any] = []
        if step.selector is not None:
            iframe_infos = await eval_json(
                "Array.from(document.querySelectorAll("
                f"{json.dumps(step.selector)})).filter("
                "(el) => el.tagName === 'IFRAME' || el.tagName === 'FRAME').map("
                "(el) => ({ name: el.getAttribute('name') || el.name || '', "
                "src: el.src || el.getAttribute('src') || '' }))"
            )
            if not isinstance(iframe_infos, list):
                iframe_infos = []
            if len(iframe_infos) == 0:
                raise ElementNotFoundError(
                    "Целевой iframe по селектору не найден", operation="resolve"
                )
            if len(iframe_infos) > 1:
                raise AmbiguousElementError(
                    candidate_count=len(iframe_infos),
                    safe_message="Найдено несколько iframe по селектору",
                    operation="resolve",
                )
            info = iframe_infos[0] if isinstance(iframe_infos[0], dict) else {}
            iframe_name = str(info.get("name") or "")
            iframe_src = str(info.get("src") or "")
            # Сопоставляем iframe из DOM с дочерним frame по name/src.
            for ch in children:
                fr = getattr(ch, "frame", ch)
                frame_name = str(getattr(fr, "name", "") or "")
                frame_url = str(getattr(fr, "url", "") or "")
                if (iframe_name and frame_name == iframe_name) or (
                    iframe_src and frame_url == iframe_src
                ):
                    matched.append(ch)
            if not matched and len(children) == 1:
                only_frame = getattr(children[0], "frame", children[0])
                only_name = str(getattr(only_frame, "name", "") or "")
                only_url = str(getattr(only_frame, "url", "") or "")
                if not iframe_name and not iframe_src or not only_name and not only_url:
                    matched.append(children[0])
        else:
            for ch in children:
                fr = getattr(ch, "frame", ch)
                if (step.name is not None and getattr(fr, "name", None) == step.name) or (
                    step.url is not None and getattr(fr, "url", None) == step.url
                ):
                    matched.append(ch)

        if len(matched) == 0:
            raise ElementNotFoundError("Целевой frame не найден", operation="resolve")
        if len(matched) > 1:
            raise AmbiguousElementError(
                candidate_count=len(matched),
                safe_message="Найдено несколько подходящих frame",
                operation="resolve",
            )
        current_node = matched[0]
        fr = getattr(current_node, "frame", current_node)
        path.append(str(getattr(fr, "id_", "child")))

    return tab, tuple(path), path[-1]


async def get_nd_document_identity(
    *,
    tab: Any,
    target_key: str,
    frame_path: tuple[str, ...],
    frame_id: str,
    session_generation: int | None,
) -> DocumentIdentity:
    """Возвращает идентичность документа на основе CDP ``loaderId`` и поколения.

    Args:
        tab: Вкладка nodriver.
        target_key: Уникальный ключ цели.
        frame_path: Путь фреймов от корня.
        frame_id: Идентификатор фрейма.
        session_generation: Счётчик поколений управляемой сессии.

    Returns:
        Снимок идентичности документа ``DocumentIdentity``.
    """
    loader_id, url = await nd_frame_tree_info(tab, frame_path)
    return DocumentIdentity(
        target_key=target_key,
        frame_path=frame_path,
        frame_id=frame_id,
        generation=get_nd_nav_generation(tab, session_generation),
        url=url,
        document_token=loader_id,
    )


__all__ = [
    "ensure_nd_nav_listener",
    "get_nd_document_identity",
    "get_nd_nav_generation",
    "nd_frame_tree_info",
    "require_nodriver_cdp",
    "resolve_nd_frame_path",
]
