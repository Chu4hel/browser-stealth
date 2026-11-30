"""Разрешение существующих целей (``ResolvedTarget``, ``ElementRef``, native ``Locator``)."""

from __future__ import annotations

from typing import Any

from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
    StaleTargetError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._strategies import _state_satisfied
from browser_stealth.locators._target import ResolvedTarget, build_resolved_target
from browser_stealth.locators.backends.protocol import LocatorBackend
from browser_stealth.locators.models import (
    ElementRef,
    LocatorState,
    RequestedDescriptor,
    ResolutionMetadata,
)


async def resolve_existing_target(
    backend: LocatorBackend,
    target: ResolvedTarget,
    *,
    state: LocatorState | None,
) -> ResolvedTarget:
    """Проверяет актуальность и состояние переданного ``ResolvedTarget``.

    Args:
        backend: Адаптер бэкенда локаторов.
        target: Ранее разрешённый объект ``ResolvedTarget``.
        state: Опциональное требование к состоянию элемента.

    Returns:
        Тот же объект ``ResolvedTarget``, если он валиден и жив.

    Raises:
        StaleTargetError: Если цель принадлежит другому контексту/сессии или устарела.
        ElementNotFoundError: Если элемент не соответствует требуемому состоянию.
    """
    if (
        target._backend.provider != backend.provider
        or target._identity.target_key != backend.target_key
    ):
        raise StaleTargetError("ResolvedTarget принадлежит другому контексту", operation="resolve")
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


async def resolve_element_ref(
    backend: LocatorBackend,
    ref: ElementRef,
    *,
    state: LocatorState | None,
    deadline: Deadline,
) -> ResolvedTarget:
    """Восстанавливает ``ResolvedTarget`` по сериализованному ``ElementRef``.

    Args:
        backend: Адаптер бэкенда локаторов.
        ref: Ссылка на ранее найденный элемент.
        state: Переопределение ожидаемого состояния элемента.
        deadline: Единый дедлайн операции.

    Returns:
        Восстановленный объект ``ResolvedTarget``.

    Raises:
        StaleTargetError: Если ссылка эфемерна, принадлежит другой сессии/документу или удалена.
        ElementNotFoundError: Если элемент не удовлетворяет ожидаемому состоянию.
    """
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
        raise StaleTargetError("ElementRef больше не зарегистрирован в сессии", operation="resolve")

    frame_ctx, frame_path, frame_id = await backend.resolve_frame_path(
        entry.spec.frame_steps if entry.spec is not None else (), deadline
    )
    identity = await backend.get_document_identity(frame_ctx, frame_path, frame_id)
    if (
        identity.generation != entry.generation
        or identity.frame_path != entry.frame_path
        or (identity.document_token is not None and identity.document_token != entry.document_key)
    ):
        raise StaleTargetError("Документ изменился после выдачи ElementRef", operation="resolve")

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
    raise StaleTargetError("Элемент по ElementRef больше не существует в DOM", operation="resolve")


async def resolve_native_locator(
    backend: LocatorBackend,
    locator: Any,
    *,
    state: LocatorState,
    deadline: Deadline,
) -> ResolvedTarget:
    """Разрешает нативный Playwright ``Locator`` в ``ResolvedTarget``.

    Args:
        backend: Адаптер бэкенда локаторов.
        locator: Нативный Playwright ``Locator``.
        state: Ожидаемое состояние элемента.
        deadline: Единый дедлайн операции.

    Returns:
        Разрешённый объект ``ResolvedTarget``.

    Raises:
        ElementNotFoundError: Если локатор не нашёл элемент.
        AmbiguousElementError: Если локатор соответствует более чем одному элементу.
    """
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
    return build_resolved_target(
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


__all__ = ["resolve_element_ref", "resolve_existing_target", "resolve_native_locator"]
