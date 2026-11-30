"""nodriver-адаптер для LocatorBackend с CDP identity и coordinate spaces."""

from __future__ import annotations

import base64
import json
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
from browser_stealth.locators.backends._js import build_probe_script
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

_TAB_NAV_GENERATIONS: dict[int, int] = {}
_TAB_LISTENERS: set[int] = set()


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


def _require_nodriver_cdp() -> tuple[Any, Any, Any]:
    """Лениво импортирует CDP модули nodriver или поднимает UnsupportedCapabilityError."""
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
        self.provider = "nodriver"
        self._tab = tab
        self.session_id = session_id
        self.target_key = target_key or f"nd-{id(tab)}"
        self.session_generation = session_generation
        self.registry = registry
        self._ensure_nav_listener()

    def _ensure_nav_listener(self) -> None:
        tab_id = id(self._tab)
        if tab_id not in _TAB_NAV_GENERATIONS:
            _TAB_NAV_GENERATIONS[tab_id] = 1
            weakref.finalize(
                self._tab,
                lambda tid=tab_id: (
                    _TAB_NAV_GENERATIONS.pop(tid, None),
                    _TAB_LISTENERS.discard(tid),
                ),
            )
        if tab_id in _TAB_LISTENERS:
            return
        try:
            cdp_page, _, _ = _require_nodriver_cdp()
        except UnsupportedCapabilityError:
            return
        nav_event = getattr(cdp_page, "NavigatedWithinDocument", None)
        add_handler = getattr(self._tab, "add_handler", None)
        if nav_event is not None and callable(add_handler):

            def _on_same_doc(_event: Any) -> None:
                if tab_id in _TAB_NAV_GENERATIONS:
                    _TAB_NAV_GENERATIONS[tab_id] = _TAB_NAV_GENERATIONS.get(tab_id, 1) + 1

            try:
                add_handler(nav_event, _on_same_doc)
                _TAB_LISTENERS.add(tab_id)
            except Exception:
                pass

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

    async def _frame_tree_info(self, frame_path: tuple[str, ...]) -> tuple[str, str]:
        """Возвращает (loader_id, url) через CDP Page.getFrameTree."""
        cdp_page, _, _ = _require_nodriver_cdp()
        tree = await self._tab.send(cdp_page.get_frame_tree())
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

        Raises:
            ElementNotFoundError: Если целевой фрейм не найден.
            AmbiguousElementError: Если по шагу найдено несколько фреймов.
        """
        if not steps:
            cdp_page, _, _ = _require_nodriver_cdp()
            tree = await self._tab.send(cdp_page.get_frame_tree())
            frame_obj = getattr(tree, "frame", tree)
            return self._tab, (), str(getattr(frame_obj, "id_", "main"))

        cdp_page, _, _ = _require_nodriver_cdp()
        tree = await self._tab.send(cdp_page.get_frame_tree())
        current_node = tree
        path: list[str] = []
        for step in steps:
            children = getattr(current_node, "child_frames", None) or []
            matched: list[Any] = []
            for ch in children:
                fr = getattr(ch, "frame", ch)
                if (step.name is not None and getattr(fr, "name", None) == step.name) or (
                    step.url is not None and getattr(fr, "url", None) == step.url
                ):
                    matched.append(ch)
                elif step.selector is not None:
                    # Проверяем совпадение селектора через родительский документ
                    matched_ids = await self._eval_json(
                        f"Array.from(document.querySelectorAll({json.dumps(step.selector)})).length"
                    )
                    if int(matched_ids or 0) > 1:
                        raise AmbiguousElementError(
                            candidate_count=int(matched_ids),
                            safe_message="Найдено несколько iframe по селектору",
                            operation="resolve",
                        )
                    if int(matched_ids or 0) == 1:
                        matched.append(ch)
                        break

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

        return self._tab, tuple(path), path[-1]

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
        loader_id, url = await self._frame_tree_info(frame_path)
        nav_gen = _TAB_NAV_GENERATIONS.get(id(self._tab), 1)
        if self.session_generation is not None:
            nav_gen += self.session_generation * 100000
        return DocumentIdentity(
            target_key=self.target_key,
            frame_path=frame_path,
            frame_id=frame_id,
            generation=nav_gen,
            url=url,
            document_token=loader_id,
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
            LocatorError: При некорректном селекторе или ответе probe.
            ElementNotFoundError: Если корневой элемент ``scope`` не найден.
            AmbiguousElementError: Если ``scope`` соответствует нескольким элементам.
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
        candidates = tuple(
            ProbeMatch(
                index=int(item["index"]),
                kind=_to_candidate_kind(item.get("kind")),
                attached=bool(item.get("attached", True)),
                visible=bool(item.get("visible", False)),
                enabled=bool(item.get("enabled", False)),
                editable=bool(item.get("editable", False)),
            )
            for item in (payload.get("candidates") or [])
        )
        count = int(payload.get("count", len(candidates)))
        handle = None
        if select_index is not None and 0 <= select_index < count:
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
        return ProbeResult(count=count, candidates=candidates, handle=handle)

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
            loader_id, url = await self._frame_tree_info(identity.frame_path)
        except StaleTargetError:
            return False
        except Exception as exc:
            raise BrowserSessionDisconnectedError(
                "Сбой связи с nodriver при проверке документа"
            ) from exc
        if loader_id != identity.document_token or url != identity.url:
            return False
        nav_gen = _TAB_NAV_GENERATIONS.get(id(self._tab), 1)
        if self.session_generation is not None:
            nav_gen += self.session_generation * 100000
        return nav_gen == identity.generation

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
        if isinstance(handle, dict) and "kind" in handle:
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
                    state="attached",
                ),
                expected_state="attached",
                select_index=None,
                deadline=Deadline.from_timeout(1.0),
            )
            idx = int(handle.get("index", 0))
            if idx < len(res.candidates):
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
        script = build_probe_script(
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
            expected_state="attached",
            return_element=True,
            select_index=int(handle.get("index", 0)),
        )
        rect = await self._eval_json(
            f"(() => {{ const r = {script}; if (!r.element) return null; const b = r.element.getBoundingClientRect(); return {{ x: b.left, y: b.top, width: b.width, height: b.height }}; }})()"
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
        if not isinstance(handle, dict):
            return
        script = build_probe_script(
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
            expected_state="attached",
            return_element=True,
            select_index=int(handle.get("index", 0)),
        )
        await self._tab.evaluate(
            f"(() => {{ const r = {script}; if (r.element) r.element.scrollIntoView({{ block: 'center', inline: 'center' }}); }})()"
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
        target_expr = "null"
        if isinstance(handle, dict):
            probe_js = build_probe_script(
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
                expected_state="attached",
                return_element=True,
                select_index=int(handle.get("index", 0)),
            )
            target_expr = f"({probe_js}).element"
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
              if (!stack || !stack.length) return {{ count: 0, candidates: [] }};
              const top = stack[0];
              const visible = Boolean(top && top.isConnected && top.getBoundingClientRect().width > 0);
              const enabled = Boolean(top && !top.disabled && top.getAttribute('aria-disabled') !== 'true');
              const ok = {json.dumps(expected_state)} === 'attached' ? Boolean(top && top.isConnected)
                       : {json.dumps(expected_state)} === 'visible' ? visible
                       : visible && enabled;
              if (!ok) return {{ count: 0, candidates: [] }};
              return {{
                count: 1,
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
        handle = {"kind": "point", "x": point.x, "y": point.y} if candidates else None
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
        cdp_page, _, _ = _require_nodriver_cdp()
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
        probe_js = build_probe_script(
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
            expected_state="attached",
            return_element=True,
            select_index=int(handle.get("index", 0)),
        )
        await self._tab.evaluate(
            f"(() => {{ const r = {probe_js}; if (r.element) r.element.focus(); }})()"
        )

    async def move_mouse(self, point: TopLevelPoint) -> None:
        """Перемещает мышь в точку top-level viewport через CDP.

        Args:
            point: Целевая точка в координатах top-level viewport.
        """
        _, _, cdp_input = _require_nodriver_cdp()
        await self._tab.send(
            cdp_input.dispatch_mouse_event("mouseMoved", x=float(point.x), y=float(point.y))
        )

    async def mouse_down(self, point: TopLevelPoint) -> None:
        """Нажимает левую кнопку мыши в точке top-level viewport через CDP.

        Args:
            point: Точка нажатия в координатах top-level viewport.
        """
        _, _, cdp_input = _require_nodriver_cdp()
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
        _, _, cdp_input = _require_nodriver_cdp()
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
