"""Runtime-модель разрешённой цели ``ResolvedTarget`` и её сборка."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._strategies import _StrategyStep
from browser_stealth.locators.backends.protocol import DocumentIdentity, LocatorBackend
from browser_stealth.locators.models import (
    DocumentRef,
    ElementRef,
    FrameRef,
    LocatorSpec,
    LocatorState,
    RequestedDescriptor,
    ResolutionMetadata,
    ResolvedElement,
)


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
        """Инициализирует runtime-цель с привязкой к документу и стратегии.

        Args:
            backend: Адаптер бэкенда локаторов.
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов от верхнего документа.
            handle: Нативный handle элемента.
            identity: Идентичность документа, в котором найден элемент.
            ref: Стабильная сериализуемая ссылка ``ElementRef``.
            resolution: Метаданные разрешения локатора.
            spec: Исходная спецификация локатора.
            remaining_strategies: Неиспользованные fallback-стратегии для re-resolve.
            expected_state: Ожидаемое состояние элемента.
            strict: Строгий режим (единственный кандидат).
            candidate_index: Индекс кандидата при ``strict=False``.
        """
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


def build_resolved_target(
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
    """Создаёт ``ResolvedTarget``, регистрирует ``ElementRef`` и собирает метаданные.

    Args:
        backend: Адаптер бэкенда локаторов.
        frame_ctx: Контекст фрейма.
        frame_path: Путь фреймов.
        handle: Нативный handle элемента.
        identity: Идентичность документа.
        resolved_by: Идентификатор сработавшей стратегии.
        healed: Признак использования fallback-стратегии.
        attempts: Количество попыток разрешения.
        candidate_count: Количество найденных кандидатов.
        requested: Описание запрошенного локатора.
        deadline: Единый дедлайн операции.
        spec: Исходная спецификация локатора.
        remaining_strategies: Оставшиеся fallback-шаги.
        expected_state: Ожидаемое состояние элемента.
        strict: Строгий режим.
        candidate_index: Индекс кандидата при ``strict=False``.

    Returns:
        Готовый объект ``ResolvedTarget``.
    """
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


def document_identity_matches(expected: DocumentIdentity, actual: DocumentIdentity) -> bool:
    """Проверяет, что фактическая identity относится к тому же документу и поколению.

    Args:
        expected: Ожидаемая идентичность документа.
        actual: Фактическая идентичность документа.

    Returns:
        True, если target_key, frame_path, generation и url совпадают,
        а document_token (если он известен) не изменился.
    """
    if (
        actual.target_key != expected.target_key
        or actual.frame_path != expected.frame_path
        or actual.generation != expected.generation
        or actual.url != expected.url
    ):
        return False
    return expected.document_token is None or actual.document_token == expected.document_token


__all__ = ["ResolvedTarget", "build_resolved_target", "document_identity_matches"]
