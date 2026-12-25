"""ElementResolver, ResolvedTarget и controlled healing pipeline."""

from __future__ import annotations

import asyncio
from typing import Any

from browser_stealth.exceptions import (
    AmbiguousElementError,
    BrowserSessionDisconnectedError,
    ElementNotFoundError,
    LocatorError,
    StaleTargetError,
)
from browser_stealth.locators._deadline import ClockFn, Deadline
from browser_stealth.locators._ref_resolve import (
    resolve_element_ref,
    resolve_existing_target,
    resolve_native_locator,
)
from browser_stealth.locators._strategies import (
    _build_strategy_steps,
    _is_native_playwright_locator,
    _state_satisfied,
    _StrategyStep,
)
from browser_stealth.locators._target import (
    ResolvedTarget,
    build_resolved_target,
    document_identity_matches,
)
from browser_stealth.locators._vision_resolve import (
    _get_document_identity_bounded,
    probe_vision_step,
    resolve_vision_match,
)
from browser_stealth.locators.backends.protocol import DocumentIdentity, LocatorBackend
from browser_stealth.locators.backends.session import resolve_backend
from browser_stealth.locators.models import (
    ElementRef,
    LocatorSpec,
    LocatorState,
    RequestedDescriptor,
    VisionMatch,
)
from browser_stealth.locators.vision import VisionProvider


class ElementResolver:
    """Единый строгий резолвер локаторов, refs, native Locator и vision-целей."""

    def __init__(self, *, clock: ClockFn | None = None) -> None:
        """Инициализирует резолвер с источником монотонного времени.

        Args:
            clock: Функция времени в секундах (по умолчанию ``time.monotonic``).
        """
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
            return await resolve_existing_target(backend, target, state=state)
        if isinstance(target, ElementRef):
            return await resolve_element_ref(backend, target, state=state, deadline=deadline)
        if isinstance(target, VisionMatch):
            return await resolve_vision_match(
                backend, target, state=state or "visible", deadline=deadline
            )
        if _is_native_playwright_locator(target):
            return await resolve_native_locator(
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

        if not steps:
            raise ElementNotFoundError(
                "Элемент не найден по заданному локатору", operation="resolve"
            )

        # Повторяем полный проход по стратегиям, пока не истечёт общий deadline:
        # окно slice_window ограничивает опрос одной стратегии, но не должно
        # обрывать ожидание появления элемента раньше общего таймаута.
        while not deadline.expired():
            for idx, step in enumerate(steps):
                if deadline.expired():
                    break

                if step.kind == "vision":
                    resolved, attempts = await probe_vision_step(
                        backend=backend,
                        step=step,
                        remaining_strategies=steps[idx + 1 :],
                        frame_ctx=frame_ctx,
                        frame_path=frame_path,
                        identity=identity,
                        expected_state=expected_state,
                        strict=strict,
                        candidate_index=candidate_index,
                        spec=spec,
                        requested=requested,
                        vision_provider=vision_provider,
                        deadline=deadline,
                        force_healed=force_healed,
                        attempts=attempts,
                    )
                    if resolved is not None:
                        return resolved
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
                        # Handle мог быть получен уже в новом документе после навигации:
                        # сверяем identity, чтобы handle и identity относились к одному документу.
                        latest_identity = await _get_document_identity_bounded(
                            backend,
                            frame_ctx,
                            frame_path,
                            identity.frame_id,
                            deadline,
                            operation="resolve",
                        )
                        if not document_identity_matches(identity, latest_identity):
                            raise StaleTargetError(
                                "Документ изменился во время поиска элемента",
                                operation="resolve",
                            )
                        healed = force_healed or not step.is_primary
                        return build_resolved_target(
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

            if all(step.kind == "vision" for step in steps):
                break

        if deadline.expired():
            raise ElementNotFoundError(
                "Истёк общий таймаут разрешения локатора",
                code="resolution_timeout",
                retryable=True,
                operation="resolve",
            )
        raise ElementNotFoundError("Элемент не найден по заданному локатору", operation="resolve")


__all__ = ["ElementResolver", "ResolvedTarget"]
