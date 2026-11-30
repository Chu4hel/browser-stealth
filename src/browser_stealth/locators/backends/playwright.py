"""Playwright-адаптер для LocatorBackend."""

from __future__ import annotations

import hashlib
import weakref
from typing import Any, cast

from browser_stealth.exceptions import (
    AmbiguousElementError,
    BrowserSessionDisconnectedError,
    ElementNotFoundError,
    LocatorError,
    StaleTargetError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.locators.backends._js import (
    build_element_state_script,
    build_hit_test_at_point_script,
    build_probe_script,
)
from browser_stealth.locators.backends.protocol import (
    DocumentIdentity,
    FrameLocalPoint,
    HitTestOutcome,
    ProbeMatch,
    ProbeResult,
    ScreenshotInfo,
    TopLevelPoint,
    ViewportRect,
)
from browser_stealth.locators.models import (
    CandidateDescription,
    CandidateKind,
    FrameSpec,
    LocatorSpec,
    LocatorState,
    StrategyKind,
)

_FRAME_GENERATIONS: weakref.WeakKeyDictionary[Any, int] = weakref.WeakKeyDictionary()
_ATTACHED_LISTENERS: weakref.WeakSet[Any] = weakref.WeakSet()
_PAGE_DOC_STATES: weakref.WeakKeyDictionary[Any, dict[tuple[str, ...], tuple[Any, str, str]]] = (
    weakref.WeakKeyDictionary()
)


def _attach_navigation_listener(page_or_frame: Any) -> int:
    """Регистрирует weak-слушатель навигации на Page/Frame и возвращает поколение."""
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


def _to_candidate_kind(raw: object) -> CandidateKind:
    allowed = {
        "button",
        "link",
        "input",
        "select",
        "textarea",
        "checkbox",
        "radio",
        "switch",
        "tab",
        "menuitem",
        "option",
        "combobox",
        "interactive",
        "element",
    }
    if isinstance(raw, str) and raw in allowed:
        return cast(CandidateKind, raw)
    return "element"


def _parse_probe_payload(payload: dict[str, Any], *, handle: Any | None = None) -> ProbeResult:
    error = payload.get("error")
    if error == "invalid_selector":
        raise LocatorError("Некорректный селектор", operation="resolve")
    if error == "scope_not_found":
        raise ElementNotFoundError("Корневой элемент scope не найден", operation="resolve")
    if error == "scope_ambiguous":
        raise AmbiguousElementError(
            candidate_count=int(payload.get("count", 0)),
            safe_message="Scope соответствует нескольким элементам",
            operation="resolve",
        )
    raw_candidates = payload.get("candidates") or []
    candidates = tuple(
        ProbeMatch(
            index=int(item["index"]),
            kind=_to_candidate_kind(item.get("kind")),
            attached=bool(item.get("attached", True)),
            visible=bool(item.get("visible", False)),
            enabled=bool(item.get("enabled", False)),
            editable=bool(item.get("editable", False)),
        )
        for item in raw_candidates
    )
    return ProbeResult(
        count=int(payload.get("count", len(candidates))), candidates=candidates, handle=handle
    )


class PlaywrightLocatorBackend:
    """Реализация LocatorBackend для Playwright Page и Frame."""

    def __init__(
        self,
        target: Any,
        *,
        session_id: str | None = None,
        target_key: str | None = None,
        session_generation: int | None = None,
        registry: SessionTargetRegistry | None = None,
    ) -> None:
        self.provider = "playwright"
        self._target = target
        self._page = getattr(target, "page", target)
        self.session_id = session_id
        self.target_key = target_key or f"pw-{id(target)}"
        self.session_generation = session_generation
        self.registry = registry
        if self._page not in _PAGE_DOC_STATES:
            _PAGE_DOC_STATES[self._page] = {}
        self._doc_handles = _PAGE_DOC_STATES[self._page]
        _attach_navigation_listener(self._page)

    async def is_target_alive(self) -> bool:
        """Проверяет, что Page/Frame не закрыты.

        Returns:
            ``True``, если страница и целевой фрейм активны.
        """
        is_closed = getattr(self._page, "is_closed", None)
        if callable(is_closed) and is_closed():
            return False
        is_detached = getattr(self._target, "is_detached", None)
        if callable(is_detached) and is_detached():
            return False
        return True

    def _generation(self) -> int:
        base = _attach_navigation_listener(self._page)
        if self.session_generation is not None:
            return base + self.session_generation * 100000
        return base

    async def resolve_frame_path(
        self,
        steps: tuple[FrameSpec, ...],
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str]:
        """Строго разрешает путь FrameSpec от текущего target.

        Args:
            steps: Последовательность шагов ``FrameSpec`` до целевого фрейма.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(frame_ctx, frame_path, frame_id)``.

        Raises:
            ElementNotFoundError: Если целевой фрейм не найден.
            AmbiguousElementError: Если по шагу найдено несколько фреймов.
        """
        current = getattr(self._target, "main_frame", self._target)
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

    async def get_document_identity(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        frame_id: str,
    ) -> DocumentIdentity:
        """Фиксирует JSHandle на document и baseline URL.

        Args:
            frame_ctx: Контекст фрейма Playwright.
            frame_path: Путь фреймов от корня.
            frame_id: Идентификатор фрейма.

        Returns:
            Снимок идентичности документа ``DocumentIdentity``.
        """
        gen = self._generation()
        url = str(getattr(frame_ctx, "url", "") or "")
        old = self._doc_handles.get(frame_path)
        if old is not None:
            old_handle, old_url, old_token = old
            if old_url == url:
                try:
                    same = await frame_ctx.evaluate("(saved) => saved === document", old_handle)
                    if same:
                        return DocumentIdentity(
                            target_key=self.target_key,
                            frame_path=frame_path,
                            frame_id=frame_id,
                            generation=gen,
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
        self._doc_handles[frame_path] = (doc_handle, url, token)
        return DocumentIdentity(
            target_key=self.target_key,
            frame_path=frame_path,
            frame_id=frame_id,
            generation=gen,
            url=url,
            document_token=token,
        )

    async def probe(
        self,
        frame_ctx: Any,
        kind: StrategyKind,
        spec: LocatorSpec,
        *,
        expected_state: LocatorState,
        select_index: int | None = None,
        deadline: Deadline,
    ) -> ProbeResult:
        """Выполняет JS-probe с полным подсчётом кандидатов.

        Args:
            frame_ctx: Контекст целевого фрейма.
            kind: Стратегия поиска элемента.
            spec: Спецификация локатора.
            expected_state: Ожидаемое состояние элемента.
            select_index: Индекс кандидата для извлечения handle или ``None``.
            deadline: Единый дедлайн операции.

        Returns:
            Результат прохода ``ProbeResult``.
        """
        script = build_probe_script(
            kind=kind,
            selector=spec.css_selector,
            xpath=spec.xpath,
            test_id=spec.test_id,
            role=spec.role,
            name=spec.name,
            text=spec.text,
            exact=spec.exact,
            scope=spec.scope,
            shadow=spec.shadow,
            expected_state=expected_state,
            return_element=select_index is not None,
            select_index=select_index,
        )
        res_handle = await frame_ctx.evaluate_handle(script)
        try:
            payload = await res_handle.evaluate(
                "(r) => ({ error: r.error, count: r.count, candidates: r.candidates })"
            )
            element_handle = None
            if select_index is not None and payload.get("error") is None:
                has_el = await res_handle.evaluate("(r) => Boolean(r.element)")
                if has_el:
                    element_handle = await res_handle.evaluate_handle("(r) => r.element")
            return _parse_probe_payload(payload, handle=element_handle)
        finally:
            await res_handle.dispose()

    async def probe_visible_candidates(
        self,
        frame_ctx: Any,
        *,
        scope: str | None,
        shadow: bool,
        expected_state: LocatorState,
        select_index: int | None = None,
    ) -> ProbeResult:
        """Ищет интерактивных кандидатов для финального этапа healing.

        Args:
            frame_ctx: Контекст целевого фрейма.
            scope: CSS-селектор ограничивающего контейнера или ``None``.
            shadow: Искать ли внутри открытого Shadow DOM.
            expected_state: Ожидаемое состояние элемента.
            select_index: Индекс кандидата для извлечения handle или ``None``.

        Returns:
            Результат прохода ``ProbeResult``.
        """
        script = build_probe_script(
            kind="visible_candidate",
            selector=None,
            xpath=None,
            test_id=None,
            role=None,
            name=None,
            text=None,
            exact=False,
            scope=scope,
            shadow=shadow,
            expected_state=expected_state,
            return_element=select_index is not None,
            select_index=select_index,
        )
        res_handle = await frame_ctx.evaluate_handle(script)
        try:
            payload = await res_handle.evaluate(
                "(r) => ({ error: r.error, count: r.count, candidates: r.candidates })"
            )
            element_handle = None
            if select_index is not None and payload.get("error") is None:
                has_el = await res_handle.evaluate("(r) => Boolean(r.element)")
                if has_el:
                    element_handle = await res_handle.evaluate_handle("(r) => r.element")
            return _parse_probe_payload(payload, handle=element_handle)
        finally:
            await res_handle.dispose()

    async def resolve_native_locator(
        self,
        locator: Any,
        *,
        expected_state: LocatorState,
        strict: bool,
        candidate_index: int | None,
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str, ProbeResult]:
        """Разрешает Playwright Locator без извлечения сырого селектора.

        Args:
            locator: Нативный Playwright ``Locator``.
            expected_state: Ожидаемое состояние элемента.
            strict: Требовать ли единственность совпадения.
            candidate_index: Явный индекс кандидата при нескольких совпадениях.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(frame_ctx, frame_path, frame_id, ProbeResult)``.
        """
        handles = await locator.element_handles()
        state_fn = build_element_state_script()
        qualified_handles: list[Any] = []
        candidates: list[ProbeMatch] = []
        for idx, h in enumerate(handles):
            st = await h.evaluate(state_fn)
            ok = (
                bool(st.get(expected_state, False))
                if expected_state != "attached"
                else bool(st.get("attached", False))
            )
            if ok:
                qualified_handles.append(h)
                candidates.append(
                    ProbeMatch(
                        index=len(candidates),
                        kind=_to_candidate_kind(st.get("kind")),
                        attached=bool(st.get("attached", True)),
                        visible=bool(st.get("visible", False)),
                        enabled=bool(st.get("enabled", False)),
                        editable=bool(st.get("editable", False)),
                    )
                )
            else:
                await h.dispose()

        count = len(qualified_handles)
        selected_handle = None
        if count > 0:
            pick = 0 if strict else (candidate_index or 0)
            if (strict and count == 1) or (not strict and pick < count):
                selected_handle = qualified_handles[pick]
            for i, h in enumerate(qualified_handles):
                if h is not selected_handle:
                    await h.dispose()

        frame_ctx = self._target
        if selected_handle is not None:
            owner_frame = await selected_handle.owner_frame()
            if owner_frame is not None:
                frame_ctx = owner_frame
        return (
            frame_ctx,
            (),
            "main",
            ProbeResult(count=count, candidates=tuple(candidates), handle=selected_handle),
        )

    async def check_element_alive(
        self,
        frame_ctx: Any,
        handle: Any,
        identity: DocumentIdentity,
    ) -> bool:
        """Проверяет generation, URL, savedDocument === document и isConnected.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный ``ElementHandle``.
            identity: Ожидаемая идентичность документа.

        Returns:
            ``True``, если элемент жив и относится к тому же документу.

        Raises:
            BrowserSessionDisconnectedError: При потере связи со страницей.
        """
        if not await self.is_target_alive():
            return False
        if self._generation() != identity.generation:
            return False
        current_url = str(getattr(frame_ctx, "url", "") or "")
        if current_url != identity.url:
            return False
        stored = self._doc_handles.get(identity.frame_path)
        if stored is not None:
            saved_doc, _, _ = stored
            try:
                same_doc = await frame_ctx.evaluate(
                    "([saved, el]) => Boolean(el && el.isConnected && el.ownerDocument === saved && saved === document)",
                    [saved_doc, handle],
                )
                return bool(same_doc)
            except Exception as exc:
                if (
                    "Target" in str(exc)
                    or "Execution context" in str(exc)
                    or "closed" in str(exc).lower()
                ):
                    return False
                raise BrowserSessionDisconnectedError(
                    "Потеряна связь со страницей при проверке элемента"
                ) from exc
        connected = await handle.evaluate("(el) => Boolean(el && el.isConnected)")
        return bool(connected)

    async def get_element_state(self, frame_ctx: Any, handle: Any) -> CandidateDescription:
        """Читает state-флаги живого ElementHandle.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный ``ElementHandle``.

        Returns:
            Описание состояния элемента ``CandidateDescription``.
        """
        st = await handle.evaluate(build_element_state_script())
        return CandidateDescription(
            index=0,
            kind=_to_candidate_kind(st.get("kind")),
            attached=bool(st.get("attached", True)),
            visible=bool(st.get("visible", False)),
            enabled=bool(st.get("enabled", False)),
            editable=bool(st.get("editable", False)),
        )

    async def get_top_level_bbox(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any,
    ) -> ViewportRect:
        """Playwright ElementHandle.bounding_box() возвращает top-level viewport координаты.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов до элемента.
            handle: Нативный ``ElementHandle``.

        Returns:
            Прямоугольник ``ViewportRect`` в координатах top-level viewport.

        Raises:
            StaleTargetError: Если элемент не имеет геометрии во viewport.
        """
        box = await handle.bounding_box()
        if box is None:
            raise StaleTargetError("Элемент не имеет геометрии в viewport", operation="action")
        return ViewportRect(
            x=float(box["x"]),
            y=float(box["y"]),
            width=float(box["width"]),
            height=float(box["height"]),
        )

    async def scroll_into_view(self, frame_ctx: Any, handle: Any, deadline: Deadline) -> None:
        """Прокручивает ElementHandle в видимую область.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный ``ElementHandle``.
            deadline: Единый дедлайн операции.
        """
        await handle.scroll_into_view_if_needed(timeout=max(100, int(deadline.remaining() * 1000)))

    async def _frame_content_origin(self, frame_ctx: Any) -> FrameLocalPoint:
        """Вычисляет content origin дочернего frame относительно top-level viewport."""
        if frame_ctx is self._page or frame_ctx == getattr(self._page, "main_frame", None):
            return FrameLocalPoint(0.0, 0.0)
        chain: list[Any] = []
        cur = frame_ctx
        while cur is not None and cur != getattr(self._page, "main_frame", None):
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

    async def to_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: FrameLocalPoint,
    ) -> TopLevelPoint:
        """Преобразует frame-local координаты в top-level viewport.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов.
            point: Точка в локальных координатах фрейма.

        Returns:
            Точка ``TopLevelPoint`` в координатах top-level viewport.
        """
        origin = await self._frame_content_origin(frame_ctx)
        return TopLevelPoint(x=origin.x + point.x, y=origin.y + point.y)

    async def hit_test_top_level(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any | None,
        point: TopLevelPoint,
    ) -> HitTestOutcome:
        """Проверяет перекрытие от top-level документа до целевого frame.

        Args:
            frame_ctx: Контекст целевого фрейма.
            frame_path: Путь фреймов до целевого фрейма.
            handle: Ожидаемый ``ElementHandle`` или ``None``.
            point: Точка в координатах top-level viewport.

        Returns:
            Результат проверки перекрытия ``HitTestOutcome``.
        """
        # 1. Если цель в дочернем frame, проверяем, не перекрыт ли сам iframe в родителе
        main_frame = getattr(self._page, "main_frame", self._page)
        if frame_ctx is not main_frame and frame_ctx is not self._page:
            frame_el = await frame_ctx.frame_element()
            parent_frame = getattr(frame_ctx, "parent_frame", main_frame)
            if frame_el is not None and parent_frame is not None:
                parent_origin = await self._frame_content_origin(parent_frame)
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

        origin = await self._frame_content_origin(frame_ctx)
        local_pt = {"x": point.x - origin.x, "y": point.y - origin.y, "target": handle}
        res = await frame_ctx.evaluate(build_hit_test_at_point_script(), local_pt)
        return HitTestOutcome(
            status=res.get("status", "no_hit"), top_element=res.get("top_element")
        )

    async def element_at_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: TopLevelPoint,
        *,
        expected_state: LocatorState,
    ) -> ProbeResult:
        """Находит элемент по top-level координатам через elementsFromPoint (для Vision).

        Args:
            frame_ctx: Контекст целевого фрейма.
            frame_path: Путь фреймов до целевого фрейма.
            point: Точка в координатах top-level viewport.
            expected_state: Ожидаемое состояние найденного элемента.

        Returns:
            Результат ``ProbeResult`` с найденным элементом.
        """
        origin = await self._frame_content_origin(frame_ctx)
        lx = point.x - origin.x
        ly = point.y - origin.y
        res_handle = await frame_ctx.evaluate_handle(
            """({ x, y, expectedState }) => {
              const stack = document.elementsFromPoint(x, y);
              if (!stack || !stack.length) return { count: 0, candidates: [], element: null };
              const top = stack[0];
              const visible = Boolean(top && top.isConnected && top.getBoundingClientRect().width > 0);
              const enabled = Boolean(top && !top.disabled && top.getAttribute('aria-disabled') !== 'true');
              const ok = expectedState === 'attached' ? Boolean(top && top.isConnected)
                       : expectedState === 'visible' ? visible
                       : visible && enabled;
              if (!ok) return { count: 0, candidates: [], element: null };
              return {
                count: 1,
                candidates: [{ index: 0, kind: 'element', attached: true, visible, enabled, editable: false }],
                element: top,
              };
            }""",
            {"x": lx, "y": ly, "expectedState": expected_state},
        )
        try:
            payload = await res_handle.evaluate(
                "(r) => ({ count: r.count, candidates: r.candidates })"
            )
            has_el = await res_handle.evaluate("(r) => Boolean(r.element)")
            el = await res_handle.evaluate_handle("(r) => r.element") if has_el else None
            return _parse_probe_payload(payload, handle=el)
        finally:
            await res_handle.dispose()

    async def capture_viewport(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
    ) -> ScreenshotInfo:
        """Снимает viewport страницы и читает размеры CSS + DPR.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов.

        Returns:
            Данные снимка ``ScreenshotInfo``.
        """
        metrics = await frame_ctx.evaluate(
            "() => ({ w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio || 1, sx: window.scrollX || 0, sy: window.scrollY || 0 })"
        )
        image = await self._page.screenshot(full_page=False)
        dpr = float(metrics.get("dpr", 1.0))
        return ScreenshotInfo(
            image=bytes(image),
            width=max(1, round(float(metrics["w"]) * dpr)),
            height=max(1, round(float(metrics["h"]) * dpr)),
            pixel_space="device_pixels",
            dpr=dpr,
            scroll_x=float(metrics.get("sx", 0.0)),
            scroll_y=float(metrics.get("sy", 0.0)),
        )

    async def focus_element(self, frame_ctx: Any, handle: Any) -> None:
        """Фокусирует ElementHandle.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный ``ElementHandle``.
        """
        await handle.focus()

    async def move_mouse(self, point: TopLevelPoint) -> None:
        """Перемещает мышь Playwright в top-level viewport.

        Args:
            point: Целевая точка в координатах top-level viewport.
        """
        await self._page.mouse.move(point.x, point.y)

    async def mouse_down(self, point: TopLevelPoint) -> None:
        """Нажимает левую кнопку мыши в top-level viewport.

        Args:
            point: Точка нажатия в координатах top-level viewport.
        """
        await self._page.mouse.move(point.x, point.y)
        await self._page.mouse.down()

    async def mouse_up(self, point: TopLevelPoint) -> None:
        """Отпускает левую кнопку мыши в top-level viewport.

        Args:
            point: Точка отпускания в координатах top-level viewport.
        """
        await self._page.mouse.move(point.x, point.y)
        await self._page.mouse.up()

    async def type_into_handle(
        self,
        frame_ctx: Any,
        handle: Any,
        text: str,
        *,
        error_rate: float = 0.05,
        speed_wpm: float = 40.0,
        key_hold_time: tuple[float, float] = (0.04, 0.09),
        layout_error_rate: float = 0.0,
        delayed_fix_rate: float = 0.0,
        paste_threshold: int | None = None,
        paste_delay_before: tuple[float, float] = (0.4, 1.0),
        paste_delay_after: tuple[float, float] = (0.3, 0.8),
        paste_mode: str = "cdp_insert",
        react_fallback: bool = True,
    ) -> None:
        """Вводит текст в разрешённый ElementHandle.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный ``ElementHandle`` поля ввода.
            text: Вводимый текст.
            error_rate: Вероятность опечатки.
            speed_wpm: Скорость печати в словах в минуту.
            key_hold_time: Диапазон длительности удержания клавиши в секундах.
            layout_error_rate: Вероятность ошибки раскладки клавиатуры.
            delayed_fix_rate: Вероятность отложенного исправления опечатки.
            paste_threshold: Порог длины текста для переключения на вставку.
            paste_delay_before: Диапазон паузы перед вставкой в секундах.
            paste_delay_after: Диапазон паузы после вставки в секундах.
            paste_mode: Режим вставки текста.
            react_fallback: Использовать ли fallback для управляемых React-полей.
        """
        from browser_stealth.humanize.input.typing_engine import _async_type_playwright_handle

        await _async_type_playwright_handle(
            self._page,
            handle,
            text,
            error_rate=error_rate,
            speed_wpm=speed_wpm,
            layout_error_rate=layout_error_rate,
            delayed_fix_rate=delayed_fix_rate,
            paste_threshold=paste_threshold,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
            paste_mode=paste_mode,
            react_fallback=react_fallback,
        )


__all__ = ["PlaywrightLocatorBackend"]
