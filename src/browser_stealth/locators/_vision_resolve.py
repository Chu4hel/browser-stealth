"""Визуальное разрешение целей (``VisionMatch`` и ``vision``-стратегия)."""

from __future__ import annotations

import asyncio
from typing import Any

from browser_stealth.errors import CapabilityOperation
from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
    LocatorError,
    StaleTargetError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._strategies import _StrategyStep
from browser_stealth.locators._target import (
    ResolvedTarget,
    build_resolved_target,
    document_identity_matches,
)
from browser_stealth.locators.backends.protocol import (
    DocumentIdentity,
    FrameLocalPoint,
    LocatorBackend,
    ProbeResult,
    ScreenshotInfo,
    TopLevelPoint,
)
from browser_stealth.locators.models import (
    LocatorSpec,
    LocatorState,
    RequestedDescriptor,
    VisionMatch,
    VisionMatchSource,
)
from browser_stealth.locators.vision import (
    DEFAULT_VISION_CONFIDENCE_THRESHOLD,
    VisionProvider,
    bind_vision_match,
    validate_vision_source,
)


async def _get_document_identity_bounded(
    backend: LocatorBackend,
    frame_ctx: Any,
    frame_path: tuple[str, ...],
    frame_id: str,
    deadline: Deadline,
    *,
    operation: CapabilityOperation = "vision",
) -> DocumentIdentity:
    """Читает identity документа, не превышая оставшийся бюджет deadline.

    Args:
        backend: Адаптер бэкенда локаторов.
        frame_ctx: Контекст фрейма.
        frame_path: Путь фреймов.
        frame_id: Идентификатор фрейма.
        deadline: Единый дедлайн операции.
        operation: Имя операции для ошибки таймаута.

    Returns:
        Актуальная идентичность документа.

    Raises:
        ElementNotFoundError: Если бюджет истёк или чтение не уложилось в него.
    """
    remaining = deadline.remaining()
    if remaining <= 0:
        raise ElementNotFoundError(
            "Истёк общий таймаут разрешения локатора",
            code="resolution_timeout",
            retryable=True,
            operation=operation,
        )
    try:
        return await asyncio.wait_for(
            backend.get_document_identity(frame_ctx, frame_path, frame_id),
            timeout=remaining,
        )
    except TimeoutError as exc:
        raise ElementNotFoundError(
            "Истёк общий таймаут разрешения локатора",
            code="resolution_timeout",
            retryable=True,
            operation=operation,
        ) from exc


async def vision_center_to_top_level(
    backend: LocatorBackend,
    frame_ctx: Any,
    frame_path: tuple[str, ...],
    match: VisionMatch,
    src: VisionMatchSource,
) -> TopLevelPoint:
    """Переводит центр ``VisionMatch.bbox`` в координаты верхнего документа.

    Args:
        backend: Адаптер бэкенда локаторов.
        frame_ctx: Контекст фрейма.
        frame_path: Путь фреймов.
        match: Совпадение визуального поиска.
        src: Метаданные снимка экрана.

    Returns:
        Координата центра области в пространстве top-level viewport.
    """
    cx = match.bbox[0] + match.bbox[2] / 2.0
    cy = match.bbox[1] + match.bbox[3] / 2.0
    if src.pixel_space == "device_pixels":
        cx /= src.dpr
        cy /= src.dpr
    return await backend.to_top_level_point(frame_ctx, frame_path, FrameLocalPoint(cx, cy))


async def _probe_vision_point(
    backend: LocatorBackend,
    frame_ctx: Any,
    frame_path: tuple[str, ...],
    match: VisionMatch,
    src: VisionMatchSource,
    *,
    expected_state: LocatorState,
    strict: bool,
) -> ProbeResult:
    """Находит DOM-кандидатов в центре ``VisionMatch`` и проверяет неоднозначность."""
    top_point = await vision_center_to_top_level(backend, frame_ctx, frame_path, match, src)
    probe = await backend.element_at_top_level_point(
        frame_ctx, frame_path, top_point, expected_state=expected_state
    )
    if probe.count > 1 and strict:
        raise AmbiguousElementError(
            candidate_count=probe.count,
            candidates=[c.to_candidate_description() for c in probe.candidates],
            operation="vision",
        )
    return probe


async def _resolve_vision_frame(
    backend: LocatorBackend,
    frame_path: tuple[str, ...],
    deadline: Deadline,
) -> tuple[Any, tuple[str, ...], str]:
    """Разрешает frame контекст для ``VisionMatchSource.frame_path``.

    Args:
        backend: Адаптер бэкенда локаторов.
        frame_path: Сохранённый путь фреймов из источника vision-снимка.
        deadline: Единый дедлайн операции.

    Returns:
        Кортеж ``(frame_ctx, frame_path, frame_id)``.

    Raises:
        StaleTargetError: Если фрейм из источника больше не найден.
    """
    if not frame_path:
        return await backend.resolve_frame_path((), deadline)
    resolver = getattr(backend, "resolve_frame_by_path", None)
    if callable(resolver):
        resolved: tuple[Any, tuple[str, ...], str] = await resolver(frame_path, deadline)
        return resolved
    frame_ctx, current_path, frame_id = await backend.resolve_frame_path((), deadline)
    if current_path == frame_path:
        return frame_ctx, current_path, frame_id
    # Бэкенд не умеет искать frame по идентификаторам — используем путь из источника
    # с контекстом, полученным от бэкенда.
    return frame_ctx, frame_path, frame_path[-1]


async def resolve_vision_match(
    backend: LocatorBackend,
    match: VisionMatch,
    *,
    state: LocatorState,
    deadline: Deadline,
) -> ResolvedTarget:
    """Разрешает ранее полученный ``VisionMatch`` в ``ResolvedTarget``.

    Args:
        backend: Адаптер бэкенда локаторов.
        match: Визуальное совпадение с метаданными источника.
        state: Ожидаемое состояние DOM-элемента.
        deadline: Единый дедлайн операции.

    Returns:
        Разрешённый объект ``ResolvedTarget``.

    Raises:
        LocatorError: Если ``VisionMatch`` не содержит ``source``.
        ElementNotFoundError: Если уверенность ниже порога или DOM-элемент не найден.
        StaleTargetError: Если снимок устарел или документ/фрейм изменился.
        AmbiguousElementError: Если в точке найдено более одного кандидата.
    """
    src = match.source
    if src is None:
        raise LocatorError("VisionMatch не содержит source metadata", operation="vision")
    if match.confidence < DEFAULT_VISION_CONFIDENCE_THRESHOLD:
        raise ElementNotFoundError(
            "Уверенность VisionMatch ниже допустимого порога", operation="vision"
        )
    if (
        backend.registry is not None
        and src.capture_id is not None
        and backend.registry.get_vision_capture(src.capture_id) is None
    ):
        raise StaleTargetError("VisionMatch ссылается на устаревший снимок", operation="vision")

    frame_ctx, frame_path, frame_id = await _resolve_vision_frame(backend, src.frame_path, deadline)
    identity = await _get_document_identity_bounded(
        backend, frame_ctx, frame_path, frame_id, deadline
    )
    if not validate_vision_source(
        match,
        expected_frame_path=frame_path,
        expected_document_key=identity.target_key,
        expected_generation=identity.generation,
    ):
        raise StaleTargetError(
            "VisionMatch не соответствует текущему документу или frame", operation="vision"
        )

    probe = await _probe_vision_point(
        backend,
        frame_ctx,
        frame_path,
        match,
        src,
        expected_state=state,
        strict=True,
    )
    if probe.count == 0:
        raise ElementNotFoundError("В точке VisionMatch не найден DOM-кандидат", operation="vision")

    latest_identity = await _get_document_identity_bounded(
        backend, frame_ctx, frame_path, frame_id, deadline
    )
    if not document_identity_matches(identity, latest_identity):
        raise StaleTargetError(
            "Документ изменился во время поиска vision-элемента", operation="vision"
        )
    requested = RequestedDescriptor(
        target_kind="vision_match",
        strategies=("vision",),
        has_frame=bool(frame_path),
        state=state,
    )
    return build_resolved_target(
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


async def probe_vision_step(
    *,
    backend: LocatorBackend,
    step: _StrategyStep,
    remaining_strategies: tuple[_StrategyStep, ...],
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
    attempts: int,
) -> tuple[ResolvedTarget | None, int]:
    """Выполняет один шаг ``vision`` в каскаде стратегий разрешения.

    Returns:
        Кортеж ``(ResolvedTarget | None, обновлённое_число_попыток)``.

    Raises:
        UnsupportedCapabilityError: Если не передан ``vision_provider``.
        AmbiguousElementError: Если найдено более одного подходящего совпадения в ``strict=True``.
    """
    if vision_provider is None:
        raise UnsupportedCapabilityError(
            "Для vision-локатора требуется явный VisionProvider",
            operation="vision",
        )
    if step.spec.vision is None:
        return None, attempts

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

    if deadline.expired():
        raise ElementNotFoundError(
            "Истёк общий таймаут vision-разрешения локатора",
            code="resolution_timeout",
            retryable=True,
            operation="vision",
        )
    try:
        matches = await asyncio.wait_for(
            vision_provider.locate(shot.image, step.spec.vision),
            timeout=max(0.01, deadline.remaining()),
        )
    except TimeoutError as exc:
        raise ElementNotFoundError(
            "Истёк таймаут ожидания vision-провайдера",
            code="resolution_timeout",
            retryable=True,
            operation="vision",
        ) from exc
    qualified = [
        bind_vision_match(m, src)
        for m in matches
        if m.confidence >= DEFAULT_VISION_CONFIDENCE_THRESHOLD
    ]
    if len(qualified) > 1 and strict:
        raise AmbiguousElementError(candidate_count=len(qualified), operation="vision")

    if len(qualified) >= 1:
        index = 0 if strict else (candidate_index or 0)
        if index >= len(qualified):
            return None, attempts
        chosen = qualified[index]
        probe = await _probe_vision_point(
            backend,
            frame_ctx,
            frame_path,
            chosen,
            src,
            expected_state=expected_state,
            strict=strict,
        )
        if probe.count >= 1:
            latest_identity = await _get_document_identity_bounded(
                backend, frame_ctx, frame_path, identity.frame_id, deadline
            )
            if not document_identity_matches(identity, latest_identity):
                raise StaleTargetError(
                    "Документ изменился во время поиска vision-элемента", operation="vision"
                )
            healed = force_healed or not step.is_primary
            target = build_resolved_target(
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
                remaining_strategies=remaining_strategies if not healed else (),
                expected_state=expected_state,
                strict=strict,
                candidate_index=candidate_index,
            )
            return target, attempts
    return None, attempts


__all__ = ["probe_vision_step", "resolve_vision_match", "vision_center_to_top_level"]
