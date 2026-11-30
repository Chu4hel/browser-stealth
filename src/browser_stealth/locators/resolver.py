"""ElementResolver, ResolvedTarget и controlled healing pipeline."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from browser_stealth.exceptions import (
    AmbiguousElementError,
    BrowserSessionDisconnectedError,
    ElementNotFoundError,
    LocatorError,
    StaleTargetError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators._deadline import ClockFn, Deadline
from browser_stealth.locators.backends.protocol import (
    DocumentIdentity,
    FrameLocalPoint,
    LocatorBackend,
    ScreenshotInfo,
    TopLevelPoint,
)
from browser_stealth.locators.backends.session import resolve_backend
from browser_stealth.locators.models import (
    DocumentRef,
    ElementRef,
    FrameRef,
    LocatorSpec,
    LocatorState,
    RequestedDescriptor,
    ResolutionMetadata,
    ResolvedElement,
    StrategyKind,
    VisionMatch,
    VisionMatchSource,
)
from browser_stealth.locators.vision import (
    DEFAULT_VISION_CONFIDENCE_THRESHOLD,
    VisionProvider,
    bind_vision_match,
    validate_vision_source,
)

_STATE_RANK: dict[LocatorState, int] = {
    "attached": 0,
    "visible": 1,
    "enabled": 2,
    "editable": 3,
}


@dataclass(frozen=True, slots=True)
class _StrategyStep:
    kind: StrategyKind
    spec: LocatorSpec
    strategy_id: str
    is_primary: bool


def _state_satisfied(desc: Any, expected: LocatorState) -> bool:
    if expected == "attached":
        return bool(desc.attached)
    if expected == "visible":
        return bool(desc.attached and desc.visible)
    if expected == "enabled":
        return bool(desc.attached and desc.visible and desc.enabled)
    return bool(desc.attached and desc.visible and desc.enabled and desc.editable)


def _is_native_playwright_locator(target: Any) -> bool:
    mod = getattr(type(target), "__module__", "")
    return (
        isinstance(mod, str)
        and mod.startswith("playwright.")
        and hasattr(target, "element_handles")
    )


def _build_strategy_steps(spec: LocatorSpec) -> tuple[_StrategyStep, ...]:
    steps: list[_StrategyStep] = []
    seen_keys: set[tuple[str, str | None, str | None, str | None, str | None, str | None]] = set()

    def _add(kind: StrategyKind, s: LocatorSpec, strategy_id: str, *, is_primary: bool) -> None:
        key = (kind, s.css_selector, s.xpath, s.test_id, s.role, s.text)
        if key in seen_keys:
            return
        seen_keys.add(key)
        steps.append(
            _StrategyStep(kind=kind, spec=s, strategy_id=strategy_id, is_primary=is_primary)
        )

    # 1. Основная стратегия
    if spec.css_selector is not None:
        _add("css", spec, "primary_css", is_primary=True)
    elif spec.xpath is not None:
        _add("xpath", spec, "primary_xpath", is_primary=True)
    elif spec.test_id is not None:
        _add("test_id", spec, "primary_test_id", is_primary=True)
    elif spec.role is not None:
        _add("role", spec, "primary_role", is_primary=True)
    elif spec.text is not None:
        _add("text", spec, "primary_text", is_primary=True)
    elif spec.vision is not None:
        _add("vision", spec, "primary_vision", is_primary=True)

    # 2. Встроенный healing из semantic-подсказок самого spec
    if spec.role is not None:
        _add("role", spec, "fallback_role", is_primary=False)
    if spec.text is not None:
        _add("text", spec, "fallback_text", is_primary=False)
    if spec.test_id is not None:
        _add("test_id", spec, "fallback_test_id", is_primary=False)

    # 3. Явные fallbacks в заданном порядке
    for idx, fb in enumerate(spec.fallbacks):
        inherited = fb.model_copy(
            update={
                "frame": spec.frame,
                "scope": spec.scope,
                "state": spec.state,
                "shadow": spec.shadow,
            }
        )
        if inherited.css_selector is not None:
            _add("css", inherited, f"explicit_fallback_{idx}_css", is_primary=False)
        elif inherited.xpath is not None:
            _add("xpath", inherited, f"explicit_fallback_{idx}_xpath", is_primary=False)
        elif inherited.test_id is not None:
            _add("test_id", inherited, f"explicit_fallback_{idx}_test_id", is_primary=False)
        elif inherited.role is not None:
            _add("role", inherited, f"explicit_fallback_{idx}_role", is_primary=False)
        elif inherited.text is not None:
            _add("text", inherited, f"explicit_fallback_{idx}_text", is_primary=False)
        elif inherited.vision is not None:
            _add("vision", inherited, f"explicit_fallback_{idx}_vision", is_primary=False)

    # 4. Финальный built-in fallback: единственный видимый интерактивный кандидат
    if spec.strict:
        _add("visible_candidate", spec, "fallback_visible_candidate", is_primary=False)

    return tuple(steps)


class ResolvedTarget:
    """Runtime-цель с backend handle, ElementRef и метаданными разрешения."""

    def __init__(
        self,
        *,
        backend: LocatorBackend,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any,
        identity: DocumentIdentity,
        ref: ElementRef,
        resolution: ResolutionMetadata,
        spec: LocatorSpec | None = None,
        remaining_strategies: tuple[_StrategyStep, ...] = (),
        expected_state: LocatorState = "visible",
        strict: bool = True,
        candidate_index: int | None = None,
    ) -> None:
        self._backend = backend
        self._frame_ctx = frame_ctx
        self._frame_path = frame_path
        self._handle = handle
        self._identity = identity
        self.ref = ref
        self.resolution = resolution
        self._spec = spec
        self._remaining_strategies = remaining_strategies
        self._expected_state = expected_state
        self._strict = strict
        self._candidate_index = candidate_index

    @property
    def healed(self) -> bool:
        """Была ли цель найдена через fallback-стратегию."""
        return self.resolution.healed

    async def is_alive(self) -> bool:
        """Проверяет актуальность цели в том же документе и поколении.

        Returns:
            ``True``, если элемент всё ещё подключён к тому же документу.
        """
        return await self._backend.check_element_alive(
            self._frame_ctx,
            self._handle,
            self._identity,
        )

    def snapshot(self) -> ResolvedElement:
        """Возвращает безопасный сериализуемый снимок без backend handle.

        Returns:
            Сериализуемая модель ``ResolvedElement``.
        """
        return ResolvedElement(ref=self.ref, resolution=self.resolution)


class ElementResolver:
    """Единый строгий резолвер локаторов, refs, native Locator и vision-целей."""

    def __init__(self, *, clock: ClockFn | None = None) -> None:
        import time

        self._clock: ClockFn = clock or time.monotonic

    async def _ensure_backend(self, context: Any) -> LocatorBackend:
        if isinstance(context, LocatorBackend):
            return context
        return await resolve_backend(context)

    async def resolve(
        self,
        context: Any,
        target: LocatorSpec | ResolvedTarget | ElementRef | VisionMatch | Any,
        *,
        timeout: float = 10.0,
        state: LocatorState | None = None,
        vision_provider: VisionProvider | None = None,
        _deadline: Deadline | None = None,
    ) -> ResolvedTarget:
        """Разрешает цель в живой ResolvedTarget в пределах единого deadline.

        Args:
            context: Контекст браузера (``BrowserSession``, ``Page``, ``Frame``, ``Tab``
                или ``LocatorBackend``).
            target: Целевой локатор, ``ResolvedTarget``, ``ElementRef``, ``VisionMatch``
                или нативный Playwright ``Locator``.
            timeout: Таймаут ожидания в секундах.
            state: Переопределение ожидаемого состояния элемента.
            vision_provider: Провайдер визуального поиска для ``visual``-запросов.
            _deadline: Внутренний общий дедлайн операции.

        Returns:
            Живой объект ``ResolvedTarget``, готовый к выполнению действий.

        Raises:
            BrowserSessionDisconnectedError: Если вкладка или сессия закрыта.
            LocatorError: Если передан неподдерживаемый тип цели.
        """
        deadline = _deadline or Deadline.from_timeout(timeout, clock=self._clock)
        backend = await self._ensure_backend(context)
        if not await backend.is_target_alive():
            raise BrowserSessionDisconnectedError("Целевая вкладка или сессия закрыта")

        if isinstance(target, ResolvedTarget):
            return await self._resolve_existing_target(backend, target, state=state)
        if isinstance(target, ElementRef):
            return await self._resolve_element_ref(backend, target, state=state, deadline=deadline)
        if isinstance(target, VisionMatch):
            return await self._resolve_vision_match(
                backend, target, state=state or "visible", deadline=deadline
            )
        if _is_native_playwright_locator(target):
            return await self._resolve_native_locator(
                backend, target, state=state or "visible", deadline=deadline
            )
        if isinstance(target, LocatorSpec):
            return await self._resolve_spec(
                backend,
                target,
                expected_state=state or target.state,
                vision_provider=vision_provider,
                deadline=deadline,
            )
        raise LocatorError(
            f"Неподдерживаемый тип цели локатора: {type(target).__name__}",
            operation="resolve",
        )

    async def re_resolve_for_action(
        self,
        backend: LocatorBackend,
        target: ResolvedTarget,
        *,
        expected_state: LocatorState,
        deadline: Deadline,
        vision_provider: VisionProvider | None = None,
    ) -> ResolvedTarget:
        """Повторно проверяет цель перед действием, не начиная новый каскад.

        Args:
            backend: Адаптер бэкенда локаторов.
            target: Ранее разрешённый объект ``ResolvedTarget``.
            expected_state: Ожидаемое состояние элемента перед действием.
            deadline: Единый дедлайн операции.
            vision_provider: Провайдер визуального поиска (резервный параметр).

        Returns:
            Актуальный ``ResolvedTarget`` (тот же или найденный через оставшиеся fallback-и).

        Raises:
            BrowserSessionDisconnectedError: Если вкладка закрыта перед действием.
            StaleTargetError: Если документ или его поколение изменились.
        """
        if not await backend.is_target_alive():
            raise BrowserSessionDisconnectedError("Целевая вкладка закрыта перед действием")

        current_identity = await backend.get_document_identity(
            target._frame_ctx, target._frame_path, target._identity.frame_id
        )
        if (
            current_identity.target_key != target._identity.target_key
            or current_identity.frame_path != target._identity.frame_path
            or current_identity.generation != target._identity.generation
            or current_identity.url != target._identity.url
            or (
                target._identity.document_token is not None
                and current_identity.document_token != target._identity.document_token
            )
        ):
            raise StaleTargetError("Документ изменился до выполнения действия", operation="action")

        if await target.is_alive():
            actual_state = await backend.get_element_state(target._frame_ctx, target._handle)
            if _state_satisfied(actual_state, expected_state):
                return target

        # Если primary перестал находиться в том же document и healing ещё не израсходован,
        # продолжаем тот же ordered pass с первой неиспользованной fallback-стратегии.
        if not target.healed and target._remaining_strategies:
            return await self._run_strategy_pass(
                backend=backend,
                steps=target._remaining_strategies,
                frame_ctx=target._frame_ctx,
                frame_path=target._frame_path,
                frame_id=target._identity.frame_id,
                identity=current_identity,
                expected_state=expected_state,
                strict=target._strict,
                candidate_index=target._candidate_index,
                spec=target._spec,
                requested=target.resolution.requested,
                vision_provider=vision_provider,
                deadline=deadline,
                force_healed=True,
                prior_attempts=target.resolution.attempts,
            )

        raise StaleTargetError("Целевой элемент больше не доступен в DOM", operation="action")

    async def _resolve_existing_target(
        self,
        backend: LocatorBackend,
        target: ResolvedTarget,
        *,
        state: LocatorState | None,
    ) -> ResolvedTarget:
        if (
            target._backend.provider != backend.provider
            or target._identity.target_key != backend.target_key
        ):
            raise StaleTargetError(
                "ResolvedTarget принадлежит другому контексту", operation="resolve"
            )
        if target.ref.session_id is not None and target.ref.session_id != backend.session_id:
            raise StaleTargetError("ResolvedTarget принадлежит другой сессии", operation="resolve")
        if not await target.is_alive():
            raise StaleTargetError("ResolvedTarget устарел", operation="resolve")
        if state is not None:
            actual = await backend.get_element_state(target._frame_ctx, target._handle)
            if not _state_satisfied(actual, state):
                raise ElementNotFoundError(
                    "Элемент не соответствует требуемому состоянию", operation="resolve"
                )
        return target

    async def _resolve_element_ref(
        self,
        backend: LocatorBackend,
        ref: ElementRef,
        *,
        state: LocatorState | None,
        deadline: Deadline,
    ) -> ResolvedTarget:
        if ref.session_id is None or backend.registry is None or backend.session_id is None:
            raise StaleTargetError(
                "Эфемерный ElementRef без session_id не принимается как живая цель",
                operation="resolve",
            )
        if (
            ref.session_id != backend.session_id
            or ref.provider != backend.provider
            or ref.target_key != backend.target_key
        ):
            raise StaleTargetError(
                "ElementRef не принадлежит текущей сессии или цели", operation="resolve"
            )
        entry = backend.registry.get(ref.ref_id)
        if entry is None:
            raise StaleTargetError(
                "ElementRef больше не зарегистрирован в сессии", operation="resolve"
            )

        frame_ctx = entry.handle and None
        # Проверяем текущую идентичность документа
        frame_ctx, frame_path, frame_id = await backend.resolve_frame_path(
            entry.spec.frame_steps if entry.spec is not None else (), deadline
        )
        identity = await backend.get_document_identity(frame_ctx, frame_path, frame_id)
        if (
            identity.generation != entry.generation
            or identity.frame_path != entry.frame_path
            or (
                identity.document_token is not None
                and identity.document_token != entry.document_key
            )
        ):
            raise StaleTargetError(
                "Документ изменился после выдачи ElementRef", operation="resolve"
            )

        if entry.handle is not None and await backend.check_element_alive(
            frame_ctx, entry.handle, identity
        ):
            expected = state or (entry.spec.state if entry.spec else "visible")
            actual = await backend.get_element_state(frame_ctx, entry.handle)
            if not _state_satisfied(actual, expected):
                raise ElementNotFoundError(
                    "Элемент не удовлетворяет ожидаемому состоянию", operation="resolve"
                )
            meta = ResolutionMetadata(
                requested=RequestedDescriptor(
                    target_kind="element_ref",
                    strategies=("element_ref",),
                    has_frame=bool(frame_path),
                    state=expected,
                ),
                resolved_by=entry.resolved_by,
                healed=entry.healed,
                elapsed_ms=deadline.elapsed_ms(),
                attempts=1,
                candidate_count=1,
            )
            return ResolvedTarget(
                backend=backend,
                frame_ctx=frame_ctx,
                frame_path=frame_path,
                handle=entry.handle,
                identity=identity,
                ref=ref,
                resolution=meta,
                spec=entry.spec,
                expected_state=expected,
            )
        raise StaleTargetError(
            "Элемент по ElementRef больше не существует в DOM", operation="resolve"
        )

    async def _resolve_native_locator(
        self,
        backend: LocatorBackend,
        locator: Any,
        *,
        state: LocatorState,
        deadline: Deadline,
    ) -> ResolvedTarget:
        frame_ctx, frame_path, frame_id, probe = await backend.resolve_native_locator(
            locator,
            expected_state=state,
            strict=True,
            candidate_index=None,
            deadline=deadline,
        )
        if probe.count == 0:
            raise ElementNotFoundError("Playwright Locator не нашёл элемент", operation="resolve")
        if probe.count > 1:
            raise AmbiguousElementError(
                candidate_count=probe.count,
                candidates=[c.to_candidate_description() for c in probe.candidates],
                operation="resolve",
            )
        identity = await backend.get_document_identity(frame_ctx, frame_path, frame_id)
        requested = RequestedDescriptor(
            target_kind="native_locator",
            strategies=("native_locator",),
            has_frame=bool(frame_path),
            state=state,
            strict=True,
        )
        return self._build_resolved_target(
            backend=backend,
            frame_ctx=frame_ctx,
            frame_path=frame_path,
            handle=probe.handle,
            identity=identity,
            resolved_by="native_locator",
            healed=False,
            attempts=1,
            candidate_count=1,
            requested=requested,
            deadline=deadline,
            expected_state=state,
        )

    async def _resolve_vision_match(
        self,
        backend: LocatorBackend,
        match: VisionMatch,
        *,
        state: LocatorState,
        deadline: Deadline,
    ) -> ResolvedTarget:
        src = match.source
        if src is None:
            raise LocatorError("VisionMatch не содержит source metadata", operation="vision")
        if match.confidence < DEFAULT_VISION_CONFIDENCE_THRESHOLD:
            raise ElementNotFoundError(
                "Уверенность VisionMatch ниже допустимого порога", operation="vision"
            )
        if backend.registry is not None and src.capture_id is not None:
            registered = backend.registry.get_vision_capture(src.capture_id)
            if registered is None:
                raise StaleTargetError(
                    "VisionMatch ссылается на устаревший снимок", operation="vision"
                )

        frame_ctx, frame_path, frame_id = await backend.resolve_frame_path((), deadline)
        identity = await backend.get_document_identity(frame_ctx, frame_path, frame_id)
        if not validate_vision_source(
            match,
            expected_frame_path=frame_path,
            expected_document_key=identity.target_key,
            expected_generation=identity.generation,
        ):
            raise StaleTargetError(
                "VisionMatch не соответствует текущему документу или frame", operation="vision"
            )

        top_point = await self._vision_center_to_top_level(
            backend, frame_ctx, frame_path, match, src
        )
        probe = await backend.element_at_top_level_point(
            frame_ctx, frame_path, top_point, expected_state=state
        )
        if probe.count == 0:
            raise ElementNotFoundError(
                "В точке VisionMatch не найден DOM-кандидат", operation="vision"
            )
        if probe.count > 1:
            raise AmbiguousElementError(
                candidate_count=probe.count,
                candidates=[c.to_candidate_description() for c in probe.candidates],
                operation="vision",
            )
        requested = RequestedDescriptor(
            target_kind="vision_match",
            strategies=("vision",),
            has_frame=bool(frame_path),
            state=state,
        )
        return self._build_resolved_target(
            backend=backend,
            frame_ctx=frame_ctx,
            frame_path=frame_path,
            handle=probe.handle,
            identity=identity,
            resolved_by="vision",
            healed=False,
            attempts=1,
            candidate_count=1,
            requested=requested,
            deadline=deadline,
            expected_state=state,
        )

    async def _vision_center_to_top_level(
        self,
        backend: LocatorBackend,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        match: VisionMatch,
        src: VisionMatchSource,
    ) -> TopLevelPoint:
        cx = match.bbox[0] + match.bbox[2] / 2.0
        cy = match.bbox[1] + match.bbox[3] / 2.0
        if src.pixel_space == "device_pixels":
            cx /= src.dpr
            cy /= src.dpr
        return await backend.to_top_level_point(frame_ctx, frame_path, FrameLocalPoint(cx, cy))

    async def _resolve_spec(
        self,
        backend: LocatorBackend,
        spec: LocatorSpec,
        *,
        expected_state: LocatorState,
        vision_provider: VisionProvider | None,
        deadline: Deadline,
    ) -> ResolvedTarget:
        steps = _build_strategy_steps(spec)
        requested = RequestedDescriptor(
            target_kind="locator_spec",
            strategies=tuple(s.kind for s in steps),
            has_frame=bool(spec.frame_steps),
            has_scope=spec.scope is not None,
            shadow=spec.shadow,
            state=expected_state,
            strict=spec.strict,
        )
        frame_ctx, frame_path, frame_id = await backend.resolve_frame_path(
            spec.frame_steps, deadline
        )
        identity = await backend.get_document_identity(frame_ctx, frame_path, frame_id)
        return await self._run_strategy_pass(
            backend=backend,
            steps=steps,
            frame_ctx=frame_ctx,
            frame_path=frame_path,
            frame_id=frame_id,
            identity=identity,
            expected_state=expected_state,
            strict=spec.strict,
            candidate_index=spec.candidate_index,
            spec=spec,
            requested=requested,
            vision_provider=vision_provider,
            deadline=deadline,
            force_healed=False,
            prior_attempts=0,
        )

    async def _run_strategy_pass(
        self,
        *,
        backend: LocatorBackend,
        steps: tuple[_StrategyStep, ...],
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        frame_id: str,
        identity: DocumentIdentity,
        expected_state: LocatorState,
        strict: bool,
        candidate_index: int | None,
        spec: LocatorSpec | None,
        requested: RequestedDescriptor,
        vision_provider: VisionProvider | None,
        deadline: Deadline,
        force_healed: bool,
        prior_attempts: int,
    ) -> ResolvedTarget:
        attempts = prior_attempts
        select_idx = None if strict else (candidate_index or 0)

        for idx, step in enumerate(steps):
            if deadline.expired():
                break

            if step.kind == "vision":
                if vision_provider is None:
                    raise UnsupportedCapabilityError(
                        "Для vision-локатора требуется явный VisionProvider",
                        operation="vision",
                    )
                if step.spec.vision is None:
                    continue
                attempts += 1
                shot: ScreenshotInfo = await backend.capture_viewport(frame_ctx, frame_path)
                src = VisionMatchSource(
                    width=shot.width,
                    height=shot.height,
                    pixel_space=shot.pixel_space,
                    dpr=shot.dpr,
                    frame_path=frame_path,
                    document_key=identity.target_key,
                    generation=identity.generation,
                )
                if backend.registry is not None:
                    cid = backend.registry.register_vision_capture(src)
                    src = src.model_copy(update={"capture_id": cid})
                matches = await asyncio.wait_for(
                    vision_provider.locate(shot.image, step.spec.vision),
                    timeout=max(0.01, deadline.remaining()),
                )
                qualified = [
                    bind_vision_match(m, src)
                    for m in matches
                    if m.confidence >= DEFAULT_VISION_CONFIDENCE_THRESHOLD
                ]
                if len(qualified) > 1 and strict:
                    raise AmbiguousElementError(
                        candidate_count=len(qualified),
                        operation="vision",
                    )
                if len(qualified) >= 1:
                    chosen = qualified[0 if strict else (candidate_index or 0)]
                    top_pt = await self._vision_center_to_top_level(
                        backend, frame_ctx, frame_path, chosen, src
                    )
                    probe = await backend.element_at_top_level_point(
                        frame_ctx, frame_path, top_pt, expected_state=expected_state
                    )
                    if probe.count > 1 and strict:
                        raise AmbiguousElementError(
                            candidate_count=probe.count,
                            candidates=[c.to_candidate_description() for c in probe.candidates],
                            operation="vision",
                        )
                    if probe.count >= 1:
                        healed = force_healed or not step.is_primary
                        return self._build_resolved_target(
                            backend=backend,
                            frame_ctx=frame_ctx,
                            frame_path=frame_path,
                            handle=probe.handle,
                            identity=identity,
                            resolved_by=step.strategy_id,
                            healed=healed,
                            attempts=attempts,
                            candidate_count=probe.count,
                            requested=requested,
                            deadline=deadline,
                            spec=spec,
                            remaining_strategies=steps[idx + 1 :] if not healed else (),
                            expected_state=expected_state,
                            strict=strict,
                            candidate_index=candidate_index,
                        )
                continue

            # Ограниченное окно опроса для текущей стратегии внутри общего deadline
            window_end = min(deadline.deadline_at, self._clock() + deadline.slice_window(0.2))
            while True:
                attempts += 1
                if step.kind == "visible_candidate":
                    probe = await backend.probe_visible_candidates(
                        frame_ctx,
                        scope=step.spec.scope,
                        shadow=step.spec.shadow,
                        expected_state=expected_state,
                        select_index=0 if strict else select_idx,
                    )
                else:
                    probe = await backend.probe(
                        frame_ctx,
                        step.kind,
                        step.spec,
                        expected_state=expected_state,
                        select_index=0 if strict else select_idx,
                        deadline=deadline,
                    )

                if probe.count > 1 and strict:
                    raise AmbiguousElementError(
                        candidate_count=probe.count,
                        candidates=[c.to_candidate_description() for c in probe.candidates],
                        operation="resolve",
                    )

                if (strict and probe.count == 1) or (
                    not strict and probe.count > 0 and (select_idx or 0) < probe.count
                ):
                    healed = force_healed or not step.is_primary
                    return self._build_resolved_target(
                        backend=backend,
                        frame_ctx=frame_ctx,
                        frame_path=frame_path,
                        handle=probe.handle,
                        identity=identity,
                        resolved_by=step.strategy_id,
                        healed=healed,
                        attempts=attempts,
                        candidate_count=probe.count,
                        requested=requested,
                        deadline=deadline,
                        spec=spec,
                        remaining_strategies=steps[idx + 1 :] if not healed else (),
                        expected_state=expected_state,
                        strict=strict,
                        candidate_index=candidate_index,
                    )

                if self._clock() >= window_end or deadline.expired():
                    break
                await asyncio.sleep(min(0.05, max(0.0, deadline.remaining())))

        if deadline.expired():
            raise ElementNotFoundError(
                "Истёк общий таймаут разрешения локатора",
                code="resolution_timeout",
                retryable=True,
                operation="resolve",
            )
        raise ElementNotFoundError("Элемент не найден по заданному локатору", operation="resolve")

    def _build_resolved_target(
        self,
        *,
        backend: LocatorBackend,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any,
        identity: DocumentIdentity,
        resolved_by: str,
        healed: bool,
        attempts: int,
        candidate_count: int,
        requested: RequestedDescriptor,
        deadline: Deadline,
        spec: LocatorSpec | None = None,
        remaining_strategies: tuple[_StrategyStep, ...] = (),
        expected_state: LocatorState = "visible",
        strict: bool = True,
        candidate_index: int | None = None,
    ) -> ResolvedTarget:
        ref = ElementRef(
            ref_id=uuid4().hex,
            session_id=backend.session_id,
            provider=backend.provider,
            target_key=identity.target_key,
            frame_ref=FrameRef(frame_id=identity.frame_id, frame_path=frame_path),
            document_ref=DocumentRef(
                target_id=identity.target_key,
                frame_path=frame_path,
                generation=identity.generation,
            ),
            resolved_by=resolved_by,
            candidate_index=candidate_index if not strict else None,
            locator_digest=spec.digest() if spec is not None else None,
        )
        if backend.registry is not None and backend.session_id is not None:
            backend.registry.register(
                ref=ref,
                spec=spec,
                resolved_by=resolved_by,
                healed=healed,
                strategy_id=resolved_by,
                frame_path=frame_path,
                document_key=identity.document_token or identity.target_key,
                generation=identity.generation,
                handle=handle,
            )
        meta = ResolutionMetadata(
            requested=requested,
            resolved_by=resolved_by,
            healed=healed,
            elapsed_ms=deadline.elapsed_ms(),
            attempts=attempts,
            candidate_count=candidate_count,
        )
        return ResolvedTarget(
            backend=backend,
            frame_ctx=frame_ctx,
            frame_path=frame_path,
            handle=handle,
            identity=identity,
            ref=ref,
            resolution=meta,
            spec=spec,
            remaining_strategies=remaining_strategies,
            expected_state=expected_state,
            strict=strict,
            candidate_index=candidate_index,
        )


__all__ = ["ElementResolver", "ResolvedTarget"]
