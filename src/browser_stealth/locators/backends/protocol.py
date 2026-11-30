"""Внутренние контракты бэкендов локаторов, систем координат и идентичности документа."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.locators.models import (
    CandidateDescription,
    CandidateKind,
    FrameSpec,
    LocatorSpec,
    LocatorState,
    PixelSpace,
    StrategyKind,
)


@dataclass(frozen=True, slots=True)
class FrameLocalPoint:
    """Координаты в CSS-пикселях viewport внутри конкретного frame."""

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class TopLevelPoint:
    """Координаты в CSS-пикселях top-level viewport (для физического ввода)."""

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class DocumentPoint:
    """Координаты относительно документа."""

    x: float
    y: float


@dataclass(frozen=True, slots=True)
class ViewportRect:
    """Прямоугольник элемента в координатах top-level viewport."""

    x: float
    y: float
    width: float
    height: float

    @property
    def center(self) -> TopLevelPoint:
        """Возвращает центр прямоугольника в top-level viewport."""
        return TopLevelPoint(x=self.x + self.width / 2.0, y=self.y + self.height / 2.0)


@dataclass(frozen=True, slots=True)
class ScreenshotInfo:
    """Снимок viewport выбранного frame с параметрами преобразования координат."""

    image: bytes
    width: int
    height: int
    pixel_space: PixelSpace
    dpr: float
    scroll_x: float
    scroll_y: float


@dataclass(frozen=True, slots=True)
class DocumentIdentity:
    """Идентичность документа и поколения навигации для проверки StaleTarget."""

    target_key: str
    frame_path: tuple[str, ...]
    frame_id: str
    generation: int
    url: str
    document_token: str | None = None


@dataclass(frozen=True, slots=True)
class ProbeMatch:
    """Безопасное описание одного совпадения, возвращённого JS/backend probe."""

    index: int
    kind: CandidateKind
    attached: bool
    visible: bool
    enabled: bool
    editable: bool

    def to_candidate_description(self) -> CandidateDescription:
        """Конвертирует в публичный DTO CandidateDescription.

        Returns:
            Экземпляр ``CandidateDescription`` с полями кандидата.
        """
        return CandidateDescription(
            index=self.index,
            kind=self.kind,
            attached=self.attached,
            visible=self.visible,
            enabled=self.enabled,
            editable=self.editable,
        )


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Результат одного прохода probe по стратегии."""

    count: int
    candidates: tuple[ProbeMatch, ...]
    handle: Any | None = None


@dataclass(frozen=True, slots=True)
class HitTestOutcome:
    """Результат проверки перекрытия (hit-test) в точке."""

    status: Literal["target", "descendant", "overlay", "no_hit", "outside_viewport"]
    top_element: str | None = None


@runtime_checkable
class LocatorBackend(Protocol):
    """Абстракция backend-операций для ElementResolver и action pipeline."""

    provider: str
    session_id: str | None
    target_key: str
    session_generation: int | None
    registry: SessionTargetRegistry | None

    async def is_target_alive(self) -> bool:
        """Проверяет, что сама вкладка/страница ещё жива и подключена.

        Returns:
            ``True``, если цель активна и доступна для команд.
        """
        ...

    async def resolve_frame_path(
        self,
        steps: tuple[FrameSpec, ...],
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str]:
        """Строго разрешает путь FrameSpec и возвращает (frame_ctx, frame_path, frame_id).

        Args:
            steps: Последовательность шагов ``FrameSpec`` до целевого фрейма.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(frame_ctx, frame_path, frame_id)``.
        """
        ...

    async def get_document_identity(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        frame_id: str,
    ) -> DocumentIdentity:
        """Возвращает текущую идентичность документа и generation.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов от корня.
            frame_id: Идентификатор фрейма.

        Returns:
            Снимок идентичности документа ``DocumentIdentity``.
        """
        ...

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
        """Подсчитывает всех кандидатов стратегии и извлекает handle при select_index.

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
        ...

    async def probe_visible_candidates(
        self,
        frame_ctx: Any,
        *,
        scope: str | None,
        shadow: bool,
        expected_state: LocatorState,
        select_index: int | None = None,
    ) -> ProbeResult:
        """Ищет интерактивных кандидатов (последний этап built-in healing).

        Args:
            frame_ctx: Контекст целевого фрейма.
            scope: CSS-селектор ограничивающего контейнера или ``None``.
            shadow: Искать ли внутри открытого Shadow DOM.
            expected_state: Ожидаемое состояние элемента.
            select_index: Индекс кандидата для извлечения handle или ``None``.

        Returns:
            Результат прохода ``ProbeResult``.
        """
        ...

    async def resolve_native_locator(
        self,
        locator: Any,
        *,
        expected_state: LocatorState,
        strict: bool,
        candidate_index: int | None,
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str, ProbeResult]:
        """Разрешает переданный Playwright Locator в (frame_ctx, frame_path, frame_id, ProbeResult).

        Args:
            locator: Нативный Playwright ``Locator``.
            expected_state: Ожидаемое состояние элемента.
            strict: Требовать ли единственность совпадения.
            candidate_index: Явный индекс кандидата при нескольких совпадениях.
            deadline: Единый дедлайн операции.

        Returns:
            Кортеж ``(frame_ctx, frame_path, frame_id, ProbeResult)``.
        """
        ...

    async def check_element_alive(
        self,
        frame_ctx: Any,
        handle: Any,
        identity: DocumentIdentity,
    ) -> bool:
        """Проверяет, что handle принадлежит тому же документу и подключён к DOM.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный handle элемента.
            identity: Ожидаемая идентичность документа.

        Returns:
            ``True``, если элемент жив и относится к тому же документу.
        """
        ...

    async def get_element_state(self, frame_ctx: Any, handle: Any) -> CandidateDescription:
        """Читает актуальные state-флаги живого handle.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный handle элемента.

        Returns:
            Описание состояния элемента ``CandidateDescription``.
        """
        ...

    async def get_top_level_bbox(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any,
    ) -> ViewportRect:
        """Возвращает прямоугольник элемента в координатах top-level viewport.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов до элемента.
            handle: Нативный handle элемента.

        Returns:
            Прямоугольник ``ViewportRect`` в координатах top-level viewport.
        """
        ...

    async def scroll_into_view(self, frame_ctx: Any, handle: Any, deadline: Deadline) -> None:
        """Прокручивает элемент в видимую область viewport.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный handle элемента.
            deadline: Единый дедлайн операции.
        """
        ...

    async def hit_test_top_level(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        handle: Any | None,
        point: TopLevelPoint,
    ) -> HitTestOutcome:
        """Выполняет hit-test от top-level документа вниз по frame_path.

        Args:
            frame_ctx: Контекст целевого фрейма.
            frame_path: Путь фреймов до целевого фрейма.
            handle: Ожидаемый handle элемента или ``None``.
            point: Точка в координатах top-level viewport.

        Returns:
            Результат проверки перекрытия ``HitTestOutcome``.
        """
        ...

    async def element_at_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: TopLevelPoint,
        *,
        expected_state: LocatorState,
    ) -> ProbeResult:
        """Находит DOM-элемент в точке top-level viewport (для VisionMatch).

        Args:
            frame_ctx: Контекст целевого фрейма.
            frame_path: Путь фреймов до целевого фрейма.
            point: Точка в координатах top-level viewport.
            expected_state: Ожидаемое состояние найденного элемента.

        Returns:
            Результат ``ProbeResult`` с найденным элементом.
        """
        ...

    async def capture_viewport(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
    ) -> ScreenshotInfo:
        """Снимает изображение viewport выбранного frame и фиксирует DPR/размеры.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов.

        Returns:
            Данные снимка ``ScreenshotInfo``.
        """
        ...

    async def to_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: FrameLocalPoint,
    ) -> TopLevelPoint:
        """Преобразует frame-local CSS-координаты в top-level viewport.

        Args:
            frame_ctx: Контекст фрейма.
            frame_path: Путь фреймов.
            point: Точка в локальных координатах фрейма.

        Returns:
            Точка ``TopLevelPoint`` в координатах top-level viewport.
        """
        ...

    async def focus_element(self, frame_ctx: Any, handle: Any) -> None:
        """Устанавливает фокус на элемент.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный handle элемента.
        """
        ...

    async def move_mouse(self, point: TopLevelPoint) -> None:
        """Перемещает указатель мыши в координаты top-level viewport.

        Args:
            point: Целевая точка в координатах top-level viewport.
        """
        ...

    async def mouse_down(self, point: TopLevelPoint) -> None:
        """Нажимает кнопку мыши в координатах top-level viewport.

        Args:
            point: Точка нажатия в координатах top-level viewport.
        """
        ...

    async def mouse_up(self, point: TopLevelPoint) -> None:
        """Отпускает кнопку мыши в координатах top-level viewport.

        Args:
            point: Точка отпускания в координатах top-level viewport.
        """
        ...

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
        """Выполняет человеко-подобный ввод текста в уже разрешённый handle.

        Args:
            frame_ctx: Контекст фрейма.
            handle: Нативный handle элемента ввода.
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
        ...


__all__ = [
    "DocumentIdentity",
    "DocumentPoint",
    "FrameLocalPoint",
    "HitTestOutcome",
    "LocatorBackend",
    "ProbeMatch",
    "ProbeResult",
    "ScreenshotInfo",
    "TopLevelPoint",
    "ViewportRect",
]
