"""Playwright-адаптер для LocatorBackend."""

from __future__ import annotations

import asyncio
from typing import Any

from browser_stealth.exceptions import BrowserSessionDisconnectedError, StaleTargetError
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.locators.backends._js import build_element_state_script, build_probe_script
from browser_stealth.locators.backends._parsing import parse_probe_payload, to_candidate_kind
from browser_stealth.locators.backends._pw_frames import (
    attach_navigation_listener,
    get_page_doc_states,
    get_pw_document_identity,
    get_pw_frame_path,
    pw_frame_content_origin,
    pw_hit_test_top_level,
    resolve_pw_frame_path,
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
    FrameSpec,
    LocatorSpec,
    LocatorState,
    StrategyKind,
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
        """Инициализирует адаптер Playwright для страницы или фрейма.

        Args:
            target: Объект ``Page`` или ``Frame`` Playwright.
            session_id: Идентификатор сессии.
            target_key: Уникальный ключ целевой вкладки.
            session_generation: Счётчик поколений сессии.
            registry: Реестр ``ElementRef`` текущей сессии.
        """
        self.provider = "playwright"
        self._target = target
        self._page = getattr(target, "page", target)
        self.session_id = session_id
        self.target_key = target_key or f"pw-{id(target)}"
        self.session_generation = session_generation
        self.registry = registry
        self._doc_handles = get_page_doc_states(self._page)
        attach_navigation_listener(self._page)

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
        base = attach_navigation_listener(self._page)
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
        """
        return await resolve_pw_frame_path(self._target, steps)

    async def resolve_frame_by_path(
        self,
        frame_path: tuple[str, ...],
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str]:
        """Находит Playwright ``Frame`` по сохранённому ``frame_path``.

        Args:
            frame_path: Путь идентификаторов фреймов от main frame.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(frame_ctx, frame_path, frame_id)``.

        Raises:
            StaleTargetError: Если frame с таким путём отсутствует на странице.
        """
        _ = deadline
        main_frame = getattr(self._page, "main_frame", self._page)
        if not frame_path:
            return main_frame, (), "main"
        frames = getattr(self._page, "frames", None)
        candidates = list(frames) if isinstance(frames, (list, tuple)) else [main_frame]
        for fr in candidates:
            path, frame_id = get_pw_frame_path(self._page, fr)
            if path == frame_path:
                return fr, path, frame_id
        raise StaleTargetError(
            "Целевой frame из VisionMatch не найден на странице", operation="vision"
        )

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
        return await get_pw_document_identity(
            frame_ctx=frame_ctx,
            frame_path=frame_path,
            frame_id=frame_id,
            target_key=self.target_key,
            generation=self._generation(),
            doc_handles=self._doc_handles,
        )

    async def _eval_probe_handle(
        self,
        frame_ctx: Any,
        script: str,
        select_index: int | None,
    ) -> ProbeResult:
        """Выполняет JS-probe скрипт и безопасно извлекает ``ElementHandle``."""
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
            return parse_probe_payload(payload, handle=element_handle)
        finally:
            await res_handle.dispose()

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
        return await self._eval_probe_handle(frame_ctx, script, select_index)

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
        return await self._eval_probe_handle(frame_ctx, script, select_index)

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
        state_fn = build_element_state_script()
        qualified_handles: list[Any] = []
        candidates: list[ProbeMatch] = []
        while True:
            handles = await locator.element_handles()
            for h in handles:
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
                            kind=to_candidate_kind(st.get("kind")),
                            attached=bool(st.get("attached", True)),
                            visible=bool(st.get("visible", False)),
                            enabled=bool(st.get("enabled", False)),
                            editable=bool(st.get("editable", False)),
                        )
                    )
                else:
                    await h.dispose()
            if qualified_handles or deadline.expired():
                break
            await asyncio.sleep(min(0.05, max(0.0, deadline.remaining())))

        count = len(qualified_handles)
        selected_handle = None
        if count > 0:
            pick = 0 if strict else (candidate_index or 0)
            if (strict and count == 1) or (not strict and pick < count):
                selected_handle = qualified_handles[pick]
            for h in qualified_handles:
                if h is not selected_handle:
                    await h.dispose()

        frame_ctx = self._target
        frame_path: tuple[str, ...] = ()
        frame_id = "main"
        if selected_handle is not None:
            owner_frame = await selected_handle.owner_frame()
            if owner_frame is not None:
                frame_ctx = owner_frame
                frame_path, frame_id = get_pw_frame_path(self._page, owner_frame)
        return (
            frame_ctx,
            frame_path,
            frame_id,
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
            kind=to_candidate_kind(st.get("kind")),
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
        origin = await pw_frame_content_origin(self._page, frame_ctx)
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
        return await pw_hit_test_top_level(self._page, frame_ctx, handle, point)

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
        origin = await pw_frame_content_origin(self._page, frame_ctx)
        lx = point.x - origin.x
        ly = point.y - origin.y
        res_handle = await frame_ctx.evaluate_handle(
            """({ x, y, expectedState }) => {
              const isVisible = (el) => {
                if (!el || !el.isConnected) return false;
                const style = window.getComputedStyle(el);
                if (!style || style.display === 'none' || style.visibility === 'hidden') return false;
                if (parseFloat(style.opacity || '1') === 0) return false;
                const rect = el.getBoundingClientRect();
                return rect.width > 0 && rect.height > 0;
              };
              const isEnabled = (el) => Boolean(
                el && el.isConnected && !('disabled' in el && el.disabled)
                && el.getAttribute('aria-disabled') !== 'true'
              );
              const isEditable = (el) => {
                if (!el || !el.isConnected) return false;
                const tag = (el.tagName || '').toLowerCase();
                if (tag === 'textarea' || tag === 'select' || tag === 'input') {
                  return !el.readOnly && isEnabled(el);
                }
                return Boolean(el.isContentEditable) && isEnabled(el);
              };
              const stateOk = (el) => {
                if (!el || !el.isConnected) return false;
                if (expectedState === 'attached') return true;
                if (!isVisible(el)) return false;
                if (expectedState === 'visible') return true;
                if (!isEnabled(el)) return false;
                if (expectedState === 'enabled') return true;
                if (expectedState === 'editable') return isEditable(el);
                return false;
              };
              let stack = Array.from(document.elementsFromPoint(x, y) || []);
              let guard = 0;
              while (
                stack.length && stack[0].shadowRoot
                && typeof stack[0].shadowRoot.elementsFromPoint === 'function'
                && guard < 16
              ) {
                const inner = Array.from(stack[0].shadowRoot.elementsFromPoint(x, y) || []);
                if (!inner.length || inner[0] === stack[0]) break;
                stack = inner.concat(stack.slice(1));
                guard += 1;
              }
              const distinct = [];
              for (const el of stack) {
                if (!el || !el.isConnected) continue;
                let isAncestor = false;
                for (const chosen of distinct) {
                  if (
                    el.contains(chosen)
                    || (chosen.getRootNode && chosen.getRootNode().host === el)
                  ) {
                    isAncestor = true;
                    break;
                  }
                }
                if (!isAncestor) distinct.push(el);
              }
              const qualified = distinct.filter((el) => stateOk(el));
              if (!qualified.length) return { count: 0, candidates: [], element: null };
              const kindOf = (el) => {
                const role = ((el.getAttribute && el.getAttribute('role')) || '').toLowerCase();
                if (['button', 'link', 'checkbox', 'radio', 'switch', 'tab', 'menuitem', 'option', 'combobox'].includes(role)) return role;
                const tag = (el.tagName || '').toLowerCase();
                if (tag === 'button') return 'button';
                if (tag === 'a' && el.hasAttribute('href')) return 'link';
                if (tag === 'input' || tag === 'select' || tag === 'textarea') return tag;
                return 'element';
              };
              const candidates = qualified.map((el, index) => ({
                index,
                kind: kindOf(el),
                attached: true,
                visible: isVisible(el),
                enabled: isEnabled(el),
                editable: isEditable(el),
              }));
              return { count: qualified.length, candidates, element: qualified[0] };
            }""",
            {"x": lx, "y": ly, "expectedState": expected_state},
        )
        try:
            payload = await res_handle.evaluate(
                "(r) => ({ count: r.count, candidates: r.candidates })"
            )
            has_el = await res_handle.evaluate("(r) => Boolean(r.element)")
            el = await res_handle.evaluate_handle("(r) => r.element") if has_el else None
            return parse_probe_payload(payload, handle=el)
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
