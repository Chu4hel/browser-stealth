"""nodriver-адаптер для LocatorBackend с CDP identity и coordinate spaces."""

from __future__ import annotations

import base64
import json
from typing import Any

from browser_stealth.exceptions import (
    BrowserSessionDisconnectedError,
    LocatorError,
    StaleTargetError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.locators.backends._js import build_probe_script
from browser_stealth.locators.backends._nd_frames import (
    ensure_nd_nav_listener,
    get_nd_document_identity,
    get_nd_nav_generation,
    nd_frame_tree_info,
    require_nodriver_cdp,
    resolve_nd_frame_path,
)
from browser_stealth.locators.backends._parsing import parse_probe_payload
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


def _is_point_handle(handle: Any) -> bool:
    """Проверяет, является ли handle координатной точкой vision-цели."""
    return isinstance(handle, dict) and handle.get("kind") == "point"


def _point_coords(handle: dict[str, Any]) -> tuple[float, float]:
    """Извлекает координаты точки из handle (поддерживает вложенный и плоский формат)."""
    nested = handle.get("point")
    if isinstance(nested, dict):
        return float(nested.get("x", 0.0)), float(nested.get("y", 0.0))
    return float(handle.get("x", 0.0)), float(handle.get("y", 0.0))


def _point_target_expr(handle: dict[str, Any]) -> str:
    """Строит JS-выражение для получения элемента, сохранённого для vision-точки."""
    token = handle.get("token")
    if isinstance(token, str) and token:
        return f"((window.__bsVisionTargets || {{}})[{json.dumps(token)}] || null)"
    x, y = _point_coords(handle)
    return f"document.elementFromPoint({x}, {y})"


def _build_handle_probe_script(handle: dict[str, Any]) -> str:
    """Строит JS-скрипт повторного поиска элемента по сохранённому дескриптору handle."""
    return build_probe_script(
        kind=handle["kind"],
        selector=handle.get("selector"),
        xpath=handle.get("xpath"),
        test_id=handle.get("test_id"),
        role=handle.get("role"),
        name=handle.get("name"),
        text=handle.get("text"),
        exact=bool(handle.get("exact", False)),
        scope=handle.get("scope"),
        shadow=bool(handle.get("shadow", False)),
        expected_state=str(handle.get("expected_state", "attached")),
        return_element=True,
        select_index=int(handle.get("index", 0)),
    )


class NodriverLocatorBackend:
    """Реализация LocatorBackend для nodriver Tab."""

    def __init__(
        self,
        tab: Any,
        *,
        session_id: str | None = None,
        target_key: str | None = None,
        session_generation: int | None = None,
        registry: SessionTargetRegistry | None = None,
    ) -> None:
        """Инициализирует адаптер nodriver для вкладки ``Tab``.

        Args:
            tab: Объект вкладки nodriver (``Tab``).
            session_id: Идентификатор сессии.
            target_key: Уникальный ключ целевой вкладки.
            session_generation: Счётчик поколений сессии.
            registry: Реестр ``ElementRef`` текущей сессии.
        """
        self.provider = "nodriver"
        self._tab = tab
        self.session_id = session_id
        self.target_key = target_key or f"nd-{id(tab)}"
        self.session_generation = session_generation
        self.registry = registry
        ensure_nd_nav_listener(self._tab)

    async def is_target_alive(self) -> bool:
        """Проверяет, что вкладка nodriver ещё открыта и отвечает.

        Returns:
            ``True``, если вкладка открыта и отвечает на команды.
        """
        closed = getattr(self._tab, "closed", False)
        if closed is True:
            return False
        try:
            await self._tab.evaluate("1")
            return True
        except Exception:
            return False

    async def resolve_frame_path(
        self,
        steps: tuple[FrameSpec, ...],
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str]:
        """Разрешает путь FrameSpec строго; при отсутствии шагов возвращает main tab.

        Args:
            steps: Последовательность шагов ``FrameSpec`` до целевого фрейма.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(frame_ctx, frame_path, frame_id)``.
        """
        return await resolve_nd_frame_path(self._tab, steps, self._eval_json)

    async def resolve_frame_by_path(
        self,
        frame_path: tuple[str, ...],
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str]:
        """Возвращает контекст вкладки nodriver для сохранённого ``frame_path``.

        Args:
            frame_path: Путь идентификаторов фреймов от корня.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(tab, frame_path, frame_id)``.
        """
        _ = deadline
        if not frame_path:
            return await resolve_nd_frame_path(self._tab, (), self._eval_json)
        return self._tab, frame_path, frame_path[-1]

    async def get_document_identity(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        frame_id: str,
    ) -> DocumentIdentity:
        """Возвращает идентичность на основе CDP loaderId + same-document generation + URL.

        Args:
            frame_ctx: Контекст фрейма (вкладка nodriver).
            frame_path: Путь фреймов от корня.
            frame_id: Идентификатор фрейма.

        Returns:
            Снимок идентичности документа ``DocumentIdentity``.
        """
        return await get_nd_document_identity(
            tab=self._tab,
            target_key=self.target_key,
            frame_path=frame_path,
            frame_id=frame_id,
            session_generation=self.session_generation,
        )

    async def _eval_json(self, expression: str) -> Any:
        raw = await self._tab.evaluate(f"JSON.stringify({expression})", return_by_value=True)
        return json.loads(raw) if isinstance(raw, str) else raw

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
        """Выполняет JS-probe в nodriver Tab.

        Args:
            frame_ctx: Контекст целевого фрейма.
            kind: Стратегия поиска элемента.
            spec: Спецификация локатора.
            expected_state: Ожидаемое состояние элемента.
            select_index: Индекс кандидата для извлечения handle или ``None``.
            deadline: Единый дедлайн операции.

        Returns:
            Результат прохода ``ProbeResult``.

        Raises:
            LocatorError: При некорректном ответе probe.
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
            return_element=False,
            select_index=select_index,
        )
        payload = await self._eval_json(script)
        if not isinstance(payload, dict):
            raise LocatorError("Неожиданный ответ probe", operation="resolve")
        parsed = parse_probe_payload(payload)
        handle = None
        if select_index is not None and 0 <= select_index < parsed.count:
            # Храним дескриптор воспроизведения внутри handle-словаря
            handle = {
                "kind": kind,
                "selector": spec.css_selector,
                "xpath": spec.xpath,
                "test_id": spec.test_id,
                "role": spec.role,
                "name": spec.name,
                "text": spec.text,
                "exact": spec.exact,
                "scope": spec.scope,
                "shadow": spec.shadow,
                "expected_state": expected_state,
                "index": select_index,
            }
        return ProbeResult(count=parsed.count, candidates=parsed.candidates, handle=handle)

    async def probe_visible_candidates(
        self,
        frame_ctx: Any,
        *,
        scope: str | None,
        shadow: bool,
        expected_state: LocatorState,
        select_index: int | None = None,
    ) -> ProbeResult:
        """Ищет интерактивных кандидатов для healing.

        Args:
            frame_ctx: Контекст целевого фрейма.
            scope: CSS-селектор ограничивающего контейнера или ``None``.
            shadow: Искать ли внутри открытого Shadow DOM.
            expected_state: Ожидаемое состояние элемента.
            select_index: Индекс кандидата для извлечения handle или ``None``.

        Returns:
            Результат прохода ``ProbeResult``.
        """
        dummy = LocatorSpec(selector="*", scope=scope, shadow=shadow, state=expected_state)
        return await self.probe(
            frame_ctx,
            "visible_candidate",
            dummy,
            expected_state=expected_state,
            select_index=select_index,
            deadline=Deadline.from_timeout(1.0),
        )

    async def resolve_native_locator(
        self,
        locator: Any,
        *,
        expected_state: LocatorState,
        strict: bool,
        candidate_index: int | None,
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str, ProbeResult]:
        """Отклоняет Playwright Locator для nodriver.

        Args:
            locator: Нативный Playwright ``Locator``.
            expected_state: Ожидаемое состояние элемента.
            strict: Требовать ли единственность совпадения.
            candidate_index: Явный индекс кандидата.
            deadline: Единый дедлайн операции.

        Returns:
            Не возвращается; всегда выбрасывает исключение.

        Raises:
            UnsupportedCapabilityError: nodriver не поддерживает Playwright ``Locator``.
        """
        raise UnsupportedCapabilityError(
            "nodriver не поддерживает Playwright Locator", operation="resolve"
        )

    async def check_element_alive(
        self,
        frame_ctx: Any,
        handle: Any,
        identity: DocumentIdentity,
    ) -> bool:
        """Проверяет loaderId, same-document generation и URL.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Дескриптор элемента nodriver.
            identity: Ожидаемая идентичность документа.

        Returns:
            ``True``, если документ и поколение не изменились.

        Raises:
            BrowserSessionDisconnectedError: При сбое связи с nodriver.
        """
        if not await self.is_target_alive():
            return False
        try:
            loader_id, url = await nd_frame_tree_info(self._tab, identity.frame_path)
        except StaleTargetError:
            return False
        except Exception as exc:
            raise BrowserSessionDisconnectedError(
                "Сбой связи с nodriver при проверке документа"
            ) from exc
        if loader_id != identity.document_token or url != identity.url:
            return False
        return get_nd_nav_generation(self._tab, self.session_generation) == identity.generation

    async def get_element_state(self, frame_ctx: Any, handle: Any) -> CandidateDescription:
        """Перепроверяет состояние элемента по сохранённым параметрам handle.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Дескриптор элемента nodriver.

        Returns:
            Описание состояния элемента ``CandidateDescription``.

        Raises:
            StaleTargetError: Если целевой элемент больше недоступен.
        """
        if _is_point_handle(handle):
            x, y = _point_coords(handle)
            st = await self._eval_json(
                f"""(() => {{
                  const el = {_point_target_expr(handle)};
                  if (!el || !el.isConnected) return null;
                  const style = window.getComputedStyle(el);
                  const visible = Boolean(
                    style && style.display !== 'none' && style.visibility !== 'hidden'
                    && parseFloat(style.opacity || '1') > 0
                    && el.getBoundingClientRect().width > 0
                    && el.getBoundingClientRect().height > 0
                  );
                  const enabled = Boolean(!el.disabled && el.getAttribute('aria-disabled') !== 'true');
                  const tag = (el.tagName || 'element').toLowerCase();
                  return {{
                    kind: tag === 'input' || tag === 'select' || tag === 'textarea' ? tag : 'element',
                    attached: true,
                    visible,
                    enabled,
                    editable: Boolean(
                      (tag === 'textarea' || tag === 'input' || tag === 'select')
                      && !el.readOnly && enabled
                    ) || Boolean(el.isContentEditable && enabled),
                  }};
                }})()"""
            )
            if isinstance(st, dict):
                return CandidateDescription(
                    index=0,
                    kind=st.get("kind", "element"),
                    attached=bool(st.get("attached", True)),
                    visible=bool(st.get("visible", False)),
                    enabled=bool(st.get("enabled", False)),
                    editable=bool(st.get("editable", False)),
                )
            _ = (x, y)
            raise StaleTargetError("Целевой элемент nodriver больше недоступен", operation="action")
        if isinstance(handle, dict) and "kind" in handle:
            expected_state = str(handle.get("expected_state", "attached"))
            res = await self.probe(
                frame_ctx,
                handle["kind"],
                LocatorSpec(
                    selector=handle.get("selector"),
                    xpath=handle.get("xpath"),
                    test_id=handle.get("test_id"),
                    role=handle.get("role"),
                    name=handle.get("name"),
                    text=handle.get("text"),
                    exact=bool(handle.get("exact", False)),
                    scope=handle.get("scope"),
                    shadow=bool(handle.get("shadow", False)),
                    state=expected_state,
                ),
                expected_state=expected_state,
                select_index=None,
                deadline=Deadline.from_timeout(1.0),
            )
            idx = int(handle.get("index", 0))
            if 0 <= idx < len(res.candidates):
                return res.candidates[idx].to_candidate_description()
        raise StaleTargetError("Целевой элемент nodriver больше недоступен", operation="action")

    async def get_top_level_bbox(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any,
    ) -> ViewportRect:
        """Вычисляет top-level viewport rect для элемента.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов до элемента.
            handle: Дескриптор элемента nodriver.

        Returns:
            Прямоугольник ``ViewportRect`` в координатах top-level viewport.

        Raises:
            UnsupportedCapabilityError: При попытке работы с дочерним фреймом.
            StaleTargetError: Если handle некорректен или элемент не найден.
        """
        if frame_path:
            raise UnsupportedCapabilityError(
                "Преобразование координат дочернего frame nodriver требует явной поддержки",
                operation="action",
            )
        if not isinstance(handle, dict):
            raise StaleTargetError("Некорректный handle nodriver", operation="action")
        if _is_point_handle(handle):
            px, py = _point_coords(handle)
            return ViewportRect(x=px, y=py, width=0.0, height=0.0)
        script = _build_handle_probe_script(handle)
        rect = await self._eval_json(
            f"(() => {{ const r = {script}; if (!r.element) return null; "
            f"const b = r.element.getBoundingClientRect(); "
            f"return {{ x: b.left, y: b.top, width: b.width, height: b.height }}; }})()"
        )
        if not isinstance(rect, dict):
            raise StaleTargetError("Элемент не найден для чтения координат", operation="action")
        return ViewportRect(
            x=float(rect["x"]),
            y=float(rect["y"]),
            width=float(rect["width"]),
            height=float(rect["height"]),
        )

    async def scroll_into_view(self, frame_ctx: Any, handle: Any, deadline: Deadline) -> None:
        """Прокручивает элемент в видимую область.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Дескриптор элемента nodriver.
            deadline: Единый дедлайн операции.
        """
        if not isinstance(handle, dict) or _is_point_handle(handle):
            return
        script = _build_handle_probe_script(handle)
        await self._tab.evaluate(
            f"(() => {{ const r = {script}; "
            f"if (r.element) r.element.scrollIntoView({{ block: 'center', inline: 'center' }}); }})()"
        )

    async def to_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: FrameLocalPoint,
    ) -> TopLevelPoint:
        """Преобразует frame-local координаты в top-level.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов.
            point: Точка в локальных координатах фрейма.

        Returns:
            Точка ``TopLevelPoint`` в координатах top-level viewport.

        Raises:
            UnsupportedCapabilityError: При попытке cross-frame преобразования.
        """
        if frame_path:
            raise UnsupportedCapabilityError(
                "Преобразование координат дочернего frame nodriver не поддерживается для cross-frame",
                operation="action",
            )
        return TopLevelPoint(x=point.x, y=point.y)

    async def hit_test_top_level(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any | None,
        point: TopLevelPoint,
    ) -> HitTestOutcome:
        """Выполняет hit-test в точке для nodriver Tab.

        Args:
            frame_ctx: Контекст целевого фрейма.
            frame_path: Путь фреймов до целевого фрейма.
            handle: Ожидаемый дескриптор элемента или ``None``.
            point: Точка в координатах top-level viewport.

        Returns:
            Результат проверки перекрытия ``HitTestOutcome``.

        Raises:
            UnsupportedCapabilityError: При попытке hit-test в дочернем фрейме.
        """
        if frame_path:
            raise UnsupportedCapabilityError(
                "Hit-test дочернего frame nodriver требует явного преобразования",
                operation="action",
            )
        if _is_point_handle(handle):
            target_expr = _point_target_expr(handle)
        elif isinstance(handle, dict):
            target_expr = f"({_build_handle_probe_script(handle)}).element"
        else:
            target_expr = "null"
        res = await self._eval_json(
            f"""(() => {{
              const x = {point.x};
              const y = {point.y};
              const vw = window.innerWidth || document.documentElement.clientWidth || 0;
              const vh = window.innerHeight || document.documentElement.clientHeight || 0;
              if (x < 0 || y < 0 || x >= vw || y >= vh) return {{ status: 'outside_viewport', top_element: null }};
              const top = document.elementFromPoint(x, y);
              if (!top) return {{ status: 'no_hit', top_element: null }};
              const target = {target_expr};
              const desc = (top.tagName || 'unknown').toLowerCase() + (top.id ? '#' + top.id : '');
              if (!target || top === target) return {{ status: 'target', top_element: desc }};
              let cur = top;
              while (cur) {{
                if (cur === target) return {{ status: 'descendant', top_element: desc }};
                cur = cur.parentNode || cur.host || null;
              }}
              return {{ status: 'overlay', top_element: desc }};
            }})()"""
        )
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
        """Находит элемент по координатам через elementsFromPoint.

        Args:
            frame_ctx: Контекст целевого фрейма.
            frame_path: Путь фреймов до целевого фрейма.
            point: Точка в координатах top-level viewport.
            expected_state: Ожидаемое состояние найденного элемента.

        Returns:
            Результат ``ProbeResult`` с найденным элементом.
        """
        res = await self._eval_json(
            f"""(() => {{
              const stack = document.elementsFromPoint({point.x}, {point.y});
              if (!stack || !stack.length) return {{ count: 0, candidates: [], token: null }};
              const top = stack[0];
              const visible = Boolean(top && top.isConnected && top.getBoundingClientRect().width > 0);
              const enabled = Boolean(top && !top.disabled && top.getAttribute('aria-disabled') !== 'true');
              const ok = {json.dumps(expected_state)} === 'attached' ? Boolean(top && top.isConnected)
                       : {json.dumps(expected_state)} === 'visible' ? visible
                       : visible && enabled;
              if (!ok) return {{ count: 0, candidates: [], token: null }};
              const token = 'v' + Date.now().toString(36) + Math.random().toString(36).slice(2);
              window.__bsVisionTargets = window.__bsVisionTargets || {{}};
              window.__bsVisionTargets[token] = top;
              return {{
                count: 1,
                token,
                candidates: [{{ index: 0, kind: 'element', attached: true, visible, enabled, editable: false }}]
              }};
            }})()"""
        )
        candidates = tuple(
            ProbeMatch(
                index=0,
                kind="element",
                attached=True,
                visible=bool(c.get("visible")),
                enabled=bool(c.get("enabled")),
                editable=False,
            )
            for c in (res.get("candidates") or [])
        )
        token = res.get("token")
        handle: dict[str, Any] | None = None
        if candidates:
            handle = {
                "kind": "point",
                "x": point.x,
                "y": point.y,
                "expected_state": expected_state,
            }
            if isinstance(token, str) and token:
                handle["token"] = token
        return ProbeResult(count=int(res.get("count", 0)), candidates=candidates, handle=handle)

    async def capture_viewport(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
    ) -> ScreenshotInfo:
        """Снимает viewport через CDP Page.captureScreenshot.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов.

        Returns:
            Данные снимка ``ScreenshotInfo``.
        """
        cdp_page, _, _ = require_nodriver_cdp()
        metrics = await self._eval_json(
            "({ w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio || 1, sx: window.scrollX || 0, sy: window.scrollY || 0 })"
        )
        b64_data = await self._tab.send(cdp_page.capture_screenshot(format_="png"))
        image = base64.b64decode(b64_data) if isinstance(b64_data, str) else b""
        dpr = float(metrics.get("dpr", 1.0))
        return ScreenshotInfo(
            image=image,
            width=max(1, round(float(metrics["w"]) * dpr)),
            height=max(1, round(float(metrics["h"]) * dpr)),
            pixel_space="device_pixels",
            dpr=dpr,
            scroll_x=float(metrics.get("sx", 0.0)),
            scroll_y=float(metrics.get("sy", 0.0)),
        )

    async def focus_element(self, frame_ctx: Any, handle: Any) -> None:
        """Фокусирует элемент в nodriver.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Дескриптор элемента nodriver.
        """
        if not isinstance(handle, dict) or handle.get("kind") == "point":
            return
        probe_js = _build_handle_probe_script(handle)
        await self._tab.evaluate(
            f"(() => {{ const r = {probe_js}; if (r.element) r.element.focus(); }})()"
        )

    async def move_mouse(self, point: TopLevelPoint) -> None:
        """Перемещает мышь в точку top-level viewport через CDP.

        Args:
            point: Целевая точка в координатах top-level viewport.
        """
        _, _, cdp_input = require_nodriver_cdp()
        await self._tab.send(
            cdp_input.dispatch_mouse_event("mouseMoved", x=float(point.x), y=float(point.y))
        )

    async def mouse_down(self, point: TopLevelPoint) -> None:
        """Нажимает левую кнопку мыши в точке top-level viewport через CDP.

        Args:
            point: Точка нажатия в координатах top-level viewport.
        """
        _, _, cdp_input = require_nodriver_cdp()
        await self._tab.send(
            cdp_input.dispatch_mouse_event(
                "mousePressed",
                x=float(point.x),
                y=float(point.y),
                button=cdp_input.MouseButton.LEFT,
                click_count=1,
            )
        )

    async def mouse_up(self, point: TopLevelPoint) -> None:
        """Отпускает левую кнопку мыши в точке top-level viewport через CDP.

        Args:
            point: Точка отпускания в координатах top-level viewport.
        """
        _, _, cdp_input = require_nodriver_cdp()
        await self._tab.send(
            cdp_input.dispatch_mouse_event(
                "mouseReleased",
                x=float(point.x),
                y=float(point.y),
                button=cdp_input.MouseButton.LEFT,
                click_count=1,
            )
        )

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
        """Вводит текст в уже сфокусированный handle nodriver.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Дескриптор поля ввода nodriver.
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
        from browser_stealth.humanize.input.typing_engine import _async_type_nodriver_focused

        await self.focus_element(frame_ctx, handle)
        await _async_type_nodriver_focused(
            self._tab,
            text,
            error_rate=error_rate,
            speed_wpm=speed_wpm,
            key_hold_time=key_hold_time,
            layout_error_rate=layout_error_rate,
            delayed_fix_rate=delayed_fix_rate,
            paste_threshold=paste_threshold,
            paste_delay_before=paste_delay_before,
            paste_delay_after=paste_delay_after,
            paste_mode=paste_mode,
        )


__all__ = ["NodriverLocatorBackend"]
