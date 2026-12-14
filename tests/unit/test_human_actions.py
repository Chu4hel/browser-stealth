"""Unit-тесты для human_*, ActionResult и обратной совместимости async_click/async_type_text."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth._click_types import ActionResult, ClickResult
from browser_stealth.exceptions import ElementObscuredError, UnsupportedCapabilityError
from browser_stealth.humanize.actions import async_click, async_type_text
from browser_stealth.humanize.target_actions import (
    human_click,
    human_drag,
    human_hover,
    human_scroll_to,
    human_type,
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
)


@dataclass
class _FakeActionBackend:
    """Локальный fake-бэкенд для unit-тестов human_*."""

    provider: str = "playwright"
    session_id: str | None = "sess-1"
    target_key: str = "page-1"
    session_generation: int | None = 1
    registry: SessionTargetRegistry | None = field(
        default_factory=lambda: SessionTargetRegistry("sess-1")
    )
    probes: dict[StrategyKind, ProbeResult] = field(default_factory=dict)
    element_state: CandidateDescription = field(
        default_factory=lambda: CandidateDescription(
            index=0, kind="button", attached=True, visible=True, enabled=True, editable=False
        )
    )
    hit_test: HitTestOutcome = field(default_factory=lambda: HitTestOutcome(status="target"))
    mouse_moves: list[TopLevelPoint] = field(default_factory=list)
    mouse_downs: list[TopLevelPoint] = field(default_factory=list)
    mouse_ups: list[TopLevelPoint] = field(default_factory=list)
    typed_texts: list[str] = field(default_factory=list)

    async def is_target_alive(self) -> bool:
        return True

    async def resolve_frame_path(
        self, steps: tuple[FrameSpec, ...], deadline: Deadline
    ) -> tuple[Any, tuple[str, ...], str]:
        return "main-frame", (), "main"

    async def get_document_identity(
        self, frame_ctx: Any, frame_path: tuple[str, ...], frame_id: str
    ) -> DocumentIdentity:
        return DocumentIdentity(
            target_key=self.target_key,
            frame_path=frame_path,
            frame_id=frame_id,
            generation=1,
            url="https://example.com",
            document_token="doc-1",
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
        return ProbeResult(count=0, candidates=())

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
        return True

    async def get_element_state(self, frame_ctx: Any, handle: Any) -> CandidateDescription:
        return self.element_state

    async def get_top_level_bbox(
        self, frame_ctx: Any, frame_path: tuple[str, ...], handle: Any
    ) -> ViewportRect:
        return ViewportRect(100, 200, 80, 32)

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
        return ProbeResult(count=0, candidates=())

    async def capture_viewport(self, frame_ctx: Any, frame_path: tuple[str, ...]) -> ScreenshotInfo:
        return ScreenshotInfo(b"", 1280, 720, "css_viewport", 1.0, 0.0, 0.0)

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
async def test_human_actions_return_action_result_without_secrets() -> None:
    """Все human_* операции возвращают безопасный ActionResult."""
    backend = _FakeActionBackend(
        probes={
            "css": ProbeResult(
                count=1,
                candidates=(ProbeMatch(0, "input", True, True, True, True),),
                handle="input-handle",
            )
        },
        element_state=CandidateDescription(
            index=0, kind="input", attached=True, visible=True, enabled=True, editable=True
        ),
    )

    click_res = await human_click(backend, LocatorSpec(selector="#btn"))
    assert isinstance(click_res, ActionResult)
    assert click_res.action == "click"
    assert click_res.status == "clicked"
    assert len(backend.mouse_downs) == 1
    assert len(backend.mouse_ups) == 1

    hover_res = await human_hover(backend, LocatorSpec(selector="#btn"))
    assert hover_res.action == "hover"
    assert hover_res.status == "hovered"

    scroll_res = await human_scroll_to(backend, LocatorSpec(selector="#btn"))
    assert scroll_res.action == "scroll"
    assert scroll_res.status == "scrolled"

    type_res = await human_type(
        backend,
        LocatorSpec(selector="#password"),
        text="super-secret-password",
    )
    assert type_res.action == "type"
    assert type_res.status == "typed"
    assert backend.typed_texts == ["super-secret-password"]
    assert "super-secret-password" not in str(type_res.to_dict())
    assert "#password" not in str(type_res.to_dict())


@pytest.mark.asyncio
async def test_human_click_and_type_abort_before_input_when_obscured() -> None:
    """Перекрытый элемент даёт ElementObscuredError без mouse_down и ввода текста."""
    backend = _FakeActionBackend(
        probes={
            "css": ProbeResult(
                count=1,
                candidates=(ProbeMatch(0, "input", True, True, True, True),),
                handle="h1",
            )
        },
        element_state=CandidateDescription(
            index=0, kind="input", attached=True, visible=True, enabled=True, editable=True
        ),
        hit_test=HitTestOutcome(status="overlay", top_element="div#modal"),
    )

    with pytest.raises(ElementObscuredError) as exc_info:
        await human_click(backend, LocatorSpec(selector="#btn"))
    assert exc_info.value.code == "element_obscured"
    assert "div#modal" not in str(exc_info.value.to_dict())
    assert backend.mouse_downs == []

    with pytest.raises(ElementObscuredError):
        await human_type(backend, LocatorSpec(selector="#inp"), text="abc")
    assert backend.typed_texts == []


@pytest.mark.asyncio
async def test_human_drag_checks_source_and_target() -> None:
    """human_drag перемещает от source к target и возвращает ActionResult(status='dragged')."""
    backend = _FakeActionBackend(
        probes={
            "css": ProbeResult(
                count=1,
                candidates=(ProbeMatch(0, "button", True, True, True, False),),
                handle="h1",
            )
        }
    )
    res = await human_drag(backend, LocatorSpec(selector="#src"), LocatorSpec(selector="#dst"))
    assert res.action == "drag"
    assert res.status == "dragged"
    assert len(backend.mouse_downs) == 1
    assert len(backend.mouse_ups) == 1


@pytest.mark.asyncio
async def test_legacy_async_click_and_type_return_action_results() -> None:
    """async_click возвращает ClickResult и без hit_test; async_type_text возвращает ActionResult."""
    mock_page = MagicMock()
    mock_page.evaluate = AsyncMock(return_value=2)
    mock_page.mouse = MagicMock()
    mock_page.mouse.move = AsyncMock()
    mock_page.mouse.down = AsyncMock()
    mock_page.mouse.up = AsyncMock()

    with (
        patch("browser_stealth.humanize.pointer._backends._is_playwright", return_value=True),
        patch("browser_stealth.humanize.pointer._backends._is_nodriver", return_value=False),
        patch("browser_stealth.humanize.pointer._backends._ensure_playwright"),
        patch(
            "browser_stealth.humanize.pointer.click._resolve_async_element_box_and_coordinates",
            new=AsyncMock(return_value=((50, 60), None)),
        ),
    ):
        res = await async_click(mock_page, selector="button.item", hit_test=False)
        assert isinstance(res, ClickResult)
        assert isinstance(res, ActionResult)
        assert res.clicked is True
        assert res.candidate_count == 2
        assert res.x == 50 and res.y == 60

    with (
        patch("browser_stealth.humanize.input.typing_actions._is_playwright", return_value=True),
        patch("browser_stealth.humanize.input.typing_actions._is_nodriver", return_value=False),
        patch(
            "browser_stealth.humanize.input.typing_actions._async_type_playwright",
            new=AsyncMock(),
        ),
    ):
        type_res = await async_type_text(mock_page, "#input", "hello", jitter_mouse=False)
        assert isinstance(type_res, ActionResult)
        assert type_res.action == "type"
        assert type_res.status == "typed"
