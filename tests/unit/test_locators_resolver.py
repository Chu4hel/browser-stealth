"""Acceptance unit-тесты ElementResolver и vision с fake backend."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
    StaleTargetError,
    UnsupportedCapabilityError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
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
    VisionMatch,
    VisualQuery,
)
from browser_stealth.locators.resolver import ElementResolver


@dataclass
class FakeBackend:
    """Управляемый fake-бэкенд для unit-тестов ElementResolver и action pipeline."""

    provider: str = "playwright"
    session_id: str | None = "sess-1"
    target_key: str = "page-1"
    session_generation: int | None = 1
    registry: SessionTargetRegistry | None = field(
        default_factory=lambda: SessionTargetRegistry("sess-1")
    )
    alive: bool = True
    generation: int = 1
    url: str = "https://example.com"
    doc_token: str = "doc-1"
    probes: dict[StrategyKind, ProbeResult] = field(default_factory=dict)
    visible_candidates: ProbeResult = field(
        default_factory=lambda: ProbeResult(count=0, candidates=())
    )
    element_alive: bool = True
    element_state: CandidateDescription = field(
        default_factory=lambda: CandidateDescription(
            index=0, kind="button", attached=True, visible=True, enabled=True, editable=False
        )
    )
    bbox: ViewportRect = field(default_factory=lambda: ViewportRect(100, 200, 80, 32))
    hit_test: HitTestOutcome = field(default_factory=lambda: HitTestOutcome(status="target"))
    point_probe: ProbeResult = field(
        default_factory=lambda: ProbeResult(
            count=1,
            candidates=(ProbeMatch(0, "button", True, True, True, False),),
            handle="vision-handle",
        )
    )
    mouse_moves: list[TopLevelPoint] = field(default_factory=list)
    mouse_downs: list[TopLevelPoint] = field(default_factory=list)
    mouse_ups: list[TopLevelPoint] = field(default_factory=list)
    typed_texts: list[str] = field(default_factory=list)

    async def is_target_alive(self) -> bool:
        return self.alive

    async def resolve_frame_path(
        self, steps: tuple[FrameSpec, ...], deadline: Deadline
    ) -> tuple[Any, tuple[str, ...], str]:
        if steps:
            return "child-frame", ("frame-0",), "frame-0"
        return "main-frame", (), "main"

    async def get_document_identity(
        self, frame_ctx: Any, frame_path: tuple[str, ...], frame_id: str
    ) -> DocumentIdentity:
        return DocumentIdentity(
            target_key=self.target_key,
            frame_path=frame_path,
            frame_id=frame_id,
            generation=self.generation,
            url=self.url,
            document_token=self.doc_token,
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
        return self.probes.get(kind, ProbeResult(count=0, candidates=()))

    async def probe_visible_candidates(
        self,
        frame_ctx: Any,
        *,
        scope: str | None,
        shadow: bool,
        expected_state: LocatorState,
        select_index: int | None = None,
    ) -> ProbeResult:
        return self.visible_candidates

    async def resolve_native_locator(
        self,
        locator: Any,
        *,
        expected_state: LocatorState,
        strict: bool,
        candidate_index: int | None,
        deadline: Deadline,
    ) -> tuple[Any, tuple[str, ...], str, ProbeResult]:
        raise UnsupportedCapabilityError("not supported")

    async def check_element_alive(
        self, frame_ctx: Any, handle: Any, identity: DocumentIdentity
    ) -> bool:
        return (
            self.element_alive
            and self.generation == identity.generation
            and self.doc_token == identity.document_token
            and self.url == identity.url
        )

    async def get_element_state(self, frame_ctx: Any, handle: Any) -> CandidateDescription:
        return self.element_state

    async def get_top_level_bbox(
        self, frame_ctx: Any, frame_path: tuple[str, ...], handle: Any
    ) -> ViewportRect:
        return self.bbox

    async def scroll_into_view(self, frame_ctx: Any, handle: Any, deadline: Deadline) -> None:
        return

    async def hit_test_top_level(
        self, frame_ctx: Any, frame_path: tuple[str, ...], handle: Any | None, point: TopLevelPoint
    ) -> HitTestOutcome:
        return self.hit_test

    async def element_at_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: TopLevelPoint,
        *,
        expected_state: LocatorState,
    ) -> ProbeResult:
        return self.point_probe

    async def capture_viewport(self, frame_ctx: Any, frame_path: tuple[str, ...]) -> ScreenshotInfo:
        return ScreenshotInfo(
            image=b"png-bytes",
            width=1280,
            height=720,
            pixel_space="css_viewport",
            dpr=1.0,
            scroll_x=0.0,
            scroll_y=0.0,
        )

    async def to_top_level_point(
        self, frame_ctx: Any, frame_path: tuple[str, ...], point: FrameLocalPoint
    ) -> TopLevelPoint:
        return TopLevelPoint(point.x, point.y)

    async def focus_element(self, frame_ctx: Any, handle: Any) -> None:
        return

    async def move_mouse(self, point: TopLevelPoint) -> None:
        self.mouse_moves.append(point)

    async def mouse_down(self, point: TopLevelPoint) -> None:
        self.mouse_downs.append(point)

    async def mouse_up(self, point: TopLevelPoint) -> None:
        self.mouse_ups.append(point)

    async def type_into_handle(self, frame_ctx: Any, handle: Any, text: str, **kwargs: Any) -> None:
        self.typed_texts.append(text)


@pytest.mark.asyncio
async def test_resolver_raises_ambiguous_on_multiple_candidates() -> None:
    """Три одинаковые кнопки дают AmbiguousElementError с безопасными candidates."""
    backend = FakeBackend(
        probes={
            "css": ProbeResult(
                count=3,
                candidates=(
                    ProbeMatch(0, "button", True, True, True, False),
                    ProbeMatch(1, "button", True, True, True, False),
                    ProbeMatch(2, "button", True, True, True, False),
                ),
            )
        }
    )
    resolver = ElementResolver()
    with pytest.raises(AmbiguousElementError) as exc_info:
        await resolver.resolve(backend, LocatorSpec(selector="button.submit", role="button"))
    assert exc_info.value.code == "ambiguous_element"
    assert exc_info.value.candidate_count == 3
    assert len(exc_info.value.candidates) == 3


@pytest.mark.asyncio
async def test_resolver_heals_stale_selector_with_role_and_reports_metadata() -> None:
    """Устаревший selector лечится role/name с healed=True и корректными метаданными."""
    now = 10.0

    def clock() -> float:
        nonlocal now
        now += 0.1
        return now

    backend = FakeBackend(
        probes={
            "css": ProbeResult(count=0, candidates=()),
            "role": ProbeResult(
                count=1,
                candidates=(ProbeMatch(0, "button", True, True, True, False),),
                handle="btn-handle",
            ),
        }
    )
    resolver = ElementResolver(clock=clock)
    target = await resolver.resolve(
        backend,
        LocatorSpec(selector="#old-btn", role="button", name="Войти"),
        timeout=5.0,
    )
    assert target.healed is True
    assert target.resolution.resolved_by == "fallback_role"
    assert target.resolution.attempts >= 2
    assert target.resolution.candidate_count == 1
    assert "css" in target.resolution.requested.strategies
    assert "role" in target.resolution.requested.strategies

    # После перезагрузки (смена generation) цель становится stale
    assert await target.is_alive() is True
    backend.generation = 2
    assert await target.is_alive() is False


@pytest.mark.asyncio
async def test_resolver_rejects_ephemeral_and_cross_session_refs() -> None:
    """Сырой Page/Tab ref (session_id=None) и cross-session ref отклоняются."""
    raw_backend = FakeBackend(session_id=None, registry=None)
    raw_backend.probes["css"] = ProbeResult(
        count=1,
        candidates=(ProbeMatch(0, "button", True, True, True, False),),
        handle="h1",
    )
    resolver = ElementResolver()
    ephemeral_target = await resolver.resolve(raw_backend, LocatorSpec(selector="#btn"))
    assert ephemeral_target.ref.session_id is None
    with pytest.raises(StaleTargetError):
        await resolver.resolve(raw_backend, ephemeral_target.ref)

    sess_a = FakeBackend(session_id="sess-A", registry=SessionTargetRegistry("sess-A"))
    sess_a.probes["css"] = ProbeResult(
        count=1,
        candidates=(ProbeMatch(0, "button", True, True, True, False),),
        handle="h-a",
    )
    target_a = await resolver.resolve(sess_a, LocatorSpec(selector="#btn"))

    sess_b = FakeBackend(session_id="sess-B", registry=SessionTargetRegistry("sess-B"))
    with pytest.raises(StaleTargetError):
        await resolver.resolve(sess_b, target_a.ref)


@pytest.mark.asyncio
async def test_resolver_vision_requires_provider_and_resolves_to_dom() -> None:
    """Vision без provider даёт UnsupportedCapabilityError, с provider — DOM-кандидата."""
    backend = FakeBackend()
    resolver = ElementResolver()
    spec = LocatorSpec(vision=VisualQuery(text="Кнопка Войти"))

    with pytest.raises(UnsupportedCapabilityError):
        await resolver.resolve(backend, spec)

    class FakeVisionProvider:
        async def locate(self, image: bytes, query: VisualQuery) -> list[VisionMatch]:
            assert image == b"png-bytes"
            return [VisionMatch(bbox=(100, 200, 80, 30), confidence=0.95, label="login")]

    resolved = await resolver.resolve(backend, spec, vision_provider=FakeVisionProvider())
    assert resolved.resolution.resolved_by == "primary_vision"
    assert resolved.ref.resolved_by == "primary_vision"


@pytest.mark.asyncio
async def test_resolver_single_deadline_expires_with_resolution_timeout() -> None:
    """Истечение общего deadline даёт ElementNotFoundError(code='resolution_timeout')."""
    now = 0.0

    def clock() -> float:
        nonlocal now
        now += 0.3
        return now

    backend = FakeBackend()
    resolver = ElementResolver(clock=clock)
    with pytest.raises(ElementNotFoundError) as exc_info:
        await resolver.resolve(backend, LocatorSpec(selector="#missing"), timeout=0.5)
    assert exc_info.value.code == "resolution_timeout"
    assert exc_info.value.retryable is True


@pytest.mark.asyncio
async def test_resolver_waits_for_delayed_element_beyond_first_window() -> None:
    """Элемент, появившийся позже окна slice_window(0.2), находится до общего таймаута."""
    attempts = 0

    class DelayedBackend(FakeBackend):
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
            nonlocal attempts
            attempts += 1
            if attempts < 6:
                return ProbeResult(count=0, candidates=())
            return ProbeResult(
                count=1,
                candidates=(ProbeMatch(0, "button", True, True, True, False),),
                handle="late-handle",
            )

    resolver = ElementResolver()
    target = await resolver.resolve(
        DelayedBackend(),
        LocatorSpec(selector="#late"),
        timeout=2.0,
    )

    assert target.resolution.resolved_by
    assert attempts >= 6


@pytest.mark.asyncio
async def test_resolver_vision_candidate_index_out_of_range_does_not_crash() -> None:
    """candidate_index за пределами списка совпадений не вызывает IndexError."""
    backend = FakeBackend()
    resolver = ElementResolver()
    spec = LocatorSpec(vision=VisualQuery(text="Кнопка Войти"), strict=False, candidate_index=1)

    class SingleMatchVisionProvider:
        async def locate(self, image: bytes, query: VisualQuery) -> list[VisionMatch]:
            assert image == b"png-bytes"
            return [VisionMatch(bbox=(100, 200, 80, 30), confidence=0.95, label="login")]

    with pytest.raises(ElementNotFoundError):
        await resolver.resolve(
            backend, spec, vision_provider=SingleMatchVisionProvider(), timeout=0.05
        )


@pytest.mark.asyncio
async def test_resolver_identity_check_is_bounded_by_deadline() -> None:
    """Зависшее повторное чтение identity ограничено оставшимся бюджетом."""
    import asyncio

    class HangingIdentityBackend(FakeBackend):
        identity_calls: int = 0

        async def get_document_identity(
            self, frame_ctx: Any, frame_path: tuple[str, ...], frame_id: str
        ) -> DocumentIdentity:
            self.identity_calls += 1
            if self.identity_calls > 1:
                await asyncio.sleep(10)
            return await super().get_document_identity(frame_ctx, frame_path, frame_id)

    backend = HangingIdentityBackend()
    backend.probes["css"] = ProbeResult(
        count=1,
        candidates=(ProbeMatch(0, "button", True, True, True, False),),
        handle="h-1",
    )
    resolver = ElementResolver()

    with pytest.raises(ElementNotFoundError) as exc_info:
        await resolver.resolve(backend, LocatorSpec(selector="#btn"), timeout=0.1)

    assert exc_info.value.code == "resolution_timeout"
    assert exc_info.value.retryable is True
