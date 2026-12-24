"""Регрессионные unit-тесты исправлений код-ревью в locators и testing."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from browser_stealth.exceptions import (
    AmbiguousElementError,
    ElementNotFoundError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.locators._strategies import _build_strategy_steps
from browser_stealth.locators.backends import _nd_frames
from browser_stealth.locators.backends._pw_frames import get_pw_frame_path
from browser_stealth.locators.backends.nodriver import (
    NodriverLocatorBackend,
    _build_handle_probe_script,
)
from browser_stealth.locators.backends.playwright import PlaywrightLocatorBackend
from browser_stealth.locators.backends.protocol import (
    DocumentIdentity,
    ProbeMatch,
    ProbeResult,
    ScreenshotInfo,
    TopLevelPoint,
)
from browser_stealth.locators.models import (
    DocumentRef,
    ElementRef,
    FrameRef,
    LocatorSpec,
    RequestedDescriptor,
    VisionMatch,
    VisionMatchSource,
    VisualQuery,
)
from browser_stealth.testing.recorder import DOMActionRecorder
from browser_stealth.testing.snapshot import SnapshotRecorder

# ---------------------------------------------------------------------------
# Стратегии и реестр
# ---------------------------------------------------------------------------


def test_strategy_steps_dedup_considers_name_exact_vision_and_fallbacks() -> None:
    """Дедупликация стратегий учитывает name/exact/vision/fallbacks."""
    spec = LocatorSpec(
        selector="#main",
        role="button",
        name="Save",
        text="Save",
        exact=True,
        fallbacks=(
            LocatorSpec(text="Save", exact=False),
            LocatorSpec(role="button", name="Another"),
        ),
    )
    steps = _build_strategy_steps(spec)
    ids = [s.strategy_id for s in steps]
    # primary_css, fallback_role, fallback_text(exact), оба explicit-фоллбэка
    assert "primary_css" in ids
    assert "fallback_role" in ids
    assert "explicit_fallback_0_text" in ids
    assert "explicit_fallback_1_role" in ids

    vision_spec = LocatorSpec(
        vision=VisualQuery(text="Login"),
        fallbacks=(LocatorSpec(vision=VisualQuery(text="Sign in")),),
    )
    vision_ids = [s.strategy_id for s in _build_strategy_steps(vision_spec)]
    assert vision_ids[:2] == ["primary_vision", "explicit_fallback_0_vision"]
    assert "fallback_visible_candidate" in vision_ids


class _SyncHandle:
    """Handle с синхронным dispose."""

    def __init__(self) -> None:
        self.disposed = 0

    def dispose(self) -> None:
        self.disposed += 1


class _AsyncHandle:
    """Handle с асинхронным dispose."""

    def __init__(self) -> None:
        self.disposed = 0

    async def dispose(self) -> None:
        self.disposed += 1


def _make_ref(ref_id: str, target_key: str = "page-1") -> ElementRef:
    return ElementRef(
        ref_id=ref_id,
        session_id="sess-1",
        provider="playwright",
        target_key=target_key,
        frame_ref=FrameRef(frame_id="main"),
        document_ref=DocumentRef(target_id=target_key, generation=1),
        resolved_by="primary_css",
    )


@pytest.mark.asyncio
async def test_registry_disposes_handles_on_invalidate_and_clear() -> None:
    """invalidate_target и clear освобождают синхронные и асинхронные handles."""
    registry = SessionTargetRegistry("sess-1", ttl_seconds=None)
    sync_handle = _SyncHandle()
    async_handle = _AsyncHandle()
    registry.register(
        ref=_make_ref("r1"),
        spec=LocatorSpec(selector="#ok"),
        resolved_by="primary_css",
        healed=False,
        strategy_id="primary_css",
        frame_path=(),
        document_key="doc-1",
        generation=1,
        handle=async_handle,
    )
    registry.register(
        ref=_make_ref("r2", target_key="page-2"),
        spec=LocatorSpec(selector="#ok"),
        resolved_by="primary_css",
        healed=False,
        strategy_id="primary_css",
        frame_path=(),
        document_key="doc-2",
        generation=1,
        handle=sync_handle,
    )
    registry.invalidate_target("page-1")
    await asyncio.sleep(0)
    assert async_handle.disposed == 1
    registry.clear()
    assert sync_handle.disposed == 1


def test_registry_limit_and_ttl_evict_and_dispose() -> None:
    """Реестр ограничен по количеству и TTL, освобождая вытесненные handles."""
    now = [0.0]
    registry = SessionTargetRegistry(
        "sess-1", max_entries=2, ttl_seconds=10.0, clock=lambda: now[0]
    )
    handles = [_SyncHandle() for _ in range(3)]
    for idx, handle in enumerate(handles):
        registry.register(
            ref=_make_ref(f"r{idx}"),
            spec=LocatorSpec(selector="#ok"),
            resolved_by="primary_css",
            healed=False,
            strategy_id="primary_css",
            frame_path=(),
            document_key="doc",
            generation=1,
            handle=handle,
        )
    assert handles[0].disposed == 1
    assert registry.get("r0") is None
    assert registry.get("r1") is not None
    assert registry.get("r2") is not None
    assert len(registry._entries) == 2

    now[0] = 11.0
    assert registry.get("r1") is None
    assert handles[1].disposed == 1


# ---------------------------------------------------------------------------
# nodriver frames / point handles / expected_state
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nd_frame_path_matches_iframe_to_child_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resolve_nd_frame_path сопоставляет iframe с правильным child frame по name/src."""
    child_promo = SimpleNamespace(
        frame=SimpleNamespace(id_="f1", name="promo", url="https://ex/promo"), child_frames=[]
    )
    child_target = SimpleNamespace(
        frame=SimpleNamespace(id_="f2", name="target", url="https://ex/target"), child_frames=[]
    )
    tree = SimpleNamespace(
        frame=SimpleNamespace(id_="root", name="", url="https://ex/"),
        child_frames=[child_promo, child_target],
    )
    fake_cdp_page = SimpleNamespace(get_frame_tree=lambda: object())
    monkeypatch.setattr(_nd_frames, "require_nodriver_cdp", lambda: (fake_cdp_page, None, None))

    tab = MagicMock()
    tab.send = AsyncMock(return_value=tree)
    eval_json = AsyncMock(return_value=[{"name": "target", "src": "https://ex/target"}])

    _, path, frame_id = await _nd_frames.resolve_nd_frame_path(
        tab, (SimpleNamespace(selector="iframe#frame", name=None, url=None),), eval_json
    )
    assert path == ("f2",)
    assert frame_id == "f2"


@pytest.mark.asyncio
async def test_nd_frame_path_rejects_ambiguous_iframes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Несколько подходящих iframe по селектору дают AmbiguousElementError."""
    tree = SimpleNamespace(
        frame=SimpleNamespace(id_="root", name="", url="https://ex/"),
        child_frames=[
            SimpleNamespace(
                frame=SimpleNamespace(id_="f1", name="a", url="https://ex/a"), child_frames=[]
            )
        ],
    )
    fake_cdp_page = SimpleNamespace(get_frame_tree=lambda: object())
    monkeypatch.setattr(_nd_frames, "require_nodriver_cdp", lambda: (fake_cdp_page, None, None))
    tab = MagicMock()
    tab.send = AsyncMock(return_value=tree)
    eval_json = AsyncMock(
        return_value=[
            {"name": "a", "src": ""},
            {"name": "b", "src": ""},
        ]
    )
    with pytest.raises(AmbiguousElementError):
        await _nd_frames.resolve_nd_frame_path(
            tab, (SimpleNamespace(selector="iframe", name=None, url=None),), eval_json
        )


@pytest.mark.asyncio
async def test_nodriver_point_handle_state_bbox_and_hit_test() -> None:
    """Point-handle vision-цели поддерживает state/bbox/hit-test без ValidationError."""
    tab = MagicMock()
    tab.closed = False
    backend = NodriverLocatorBackend(tab)
    point_handle = {"kind": "point", "x": 10.0, "y": 20.0, "token": "tok-1"}

    backend._eval_json = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "kind": "button",
            "attached": True,
            "visible": True,
            "enabled": True,
            "editable": False,
        }
    )
    state = await backend.get_element_state(object(), point_handle)
    assert state.kind == "button"
    assert state.visible is True

    backend._eval_json = AsyncMock(  # type: ignore[method-assign]
        return_value={"status": "overlay", "top_element": "div#ov"}
    )
    outcome = await backend.hit_test_top_level(
        object(), (), point_handle, TopLevelPoint(10.0, 20.0)
    )
    assert outcome.status == "overlay"
    expression = backend._eval_json.await_args.args[0]
    assert "__bsVisionTargets" in expression
    assert "tok-1" in expression

    rect = await backend.get_top_level_bbox(object(), (), point_handle)
    assert (rect.x, rect.y, rect.width, rect.height) == (10.0, 20.0, 0.0, 0.0)

    # scroll_into_view для point handle — no-op без обращения к probe-скрипту
    backend._eval_json = AsyncMock()  # type: ignore[method-assign]
    await backend.scroll_into_view(object(), point_handle, Deadline.from_timeout(1.0))
    backend._eval_json.assert_not_awaited()


@pytest.mark.asyncio
async def test_nodriver_probe_handle_keeps_expected_state_filter() -> None:
    """get_element_state перепроверяет кандидата с тем же expected_state, что и probe."""
    tab = MagicMock()
    tab.closed = False
    backend = NodriverLocatorBackend(tab)
    backend._eval_json = AsyncMock(  # type: ignore[method-assign]
        return_value={
            "error": None,
            "count": 1,
            "candidates": [
                {
                    "index": 0,
                    "kind": "button",
                    "attached": True,
                    "visible": True,
                    "enabled": True,
                    "editable": False,
                }
            ],
        }
    )
    probe = await backend.probe(
        object(),
        "css",
        LocatorSpec(selector="#btn"),
        expected_state="visible",
        select_index=0,
        deadline=Deadline.from_timeout(1.0),
    )
    assert isinstance(probe.handle, dict)
    assert probe.handle["expected_state"] == "visible"
    script = _build_handle_probe_script(probe.handle)
    assert '"expected_state": "visible"' in script

    original_probe = backend.probe
    captured: dict[str, Any] = {}

    async def tracking_probe(*args: Any, **kwargs: Any) -> ProbeResult:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return await original_probe(*args, **kwargs)

    backend.probe = tracking_probe  # type: ignore[method-assign]
    description = await backend.get_element_state(object(), probe.handle)
    assert description.visible is True
    assert captured["kwargs"]["expected_state"] == "visible"
    spec_arg = captured["args"][2]
    assert isinstance(spec_arg, LocatorSpec)
    assert spec_arg.state == "visible"


# ---------------------------------------------------------------------------
# Playwright: стек элементов точки и нативный Locator
# ---------------------------------------------------------------------------


class _FakeResultHandle:
    """Мок JSHandle результата element_at_top_level_point."""

    def __init__(self, payload: dict[str, Any], element: Any) -> None:
        self._payload = payload
        self._element = element
        self.disposed = False

    async def evaluate(self, expression: str) -> Any:
        if "Boolean(r.element)" in expression:
            return self._element is not None
        return {
            "count": self._payload["count"],
            "candidates": self._payload["candidates"],
        }

    async def evaluate_handle(self, expression: str) -> Any:
        return self._element

    async def dispose(self) -> None:
        self.disposed = True


class _FakePwPage:
    """Минимальная страница Playwright для unit-тестов backend."""

    def __init__(self) -> None:
        self.url = "https://example.com"
        self.main_frame = self
        self.frames: list[Any] = [self]
        self.last_script = ""
        self.last_arg: Any = None
        self._result_handle: Any = None

    def on(self, event: str, handler: Any) -> None:
        return None

    async def evaluate_handle(self, script: str, arg: Any = None) -> Any:
        self.last_script = script
        self.last_arg = arg
        return self._result_handle


@pytest.mark.asyncio
async def test_playwright_element_at_point_returns_all_stack_candidates() -> None:
    """element_at_top_level_point возвращает всех кандидатов стека и count > 1."""
    page = _FakePwPage()
    element = object()
    page._result_handle = _FakeResultHandle(
        {
            "count": 2,
            "candidates": [
                {
                    "index": 0,
                    "kind": "div",
                    "attached": True,
                    "visible": True,
                    "enabled": True,
                    "editable": False,
                },
                {
                    "index": 1,
                    "kind": "button",
                    "attached": True,
                    "visible": True,
                    "enabled": True,
                    "editable": False,
                },
            ],
        },
        element,
    )
    backend = PlaywrightLocatorBackend(page)
    probe = await backend.element_at_top_level_point(
        page, (), TopLevelPoint(10.0, 20.0), expected_state="visible"
    )
    assert probe.count == 2
    assert len(probe.candidates) == 2
    assert probe.handle is element
    assert "elementsFromPoint" in page.last_script
    assert "shadowRoot" in page.last_script
    assert page.last_arg == {"x": 10.0, "y": 20.0, "expectedState": "visible"}


class _FakePwHandle:
    """ElementHandle мок для resolve_native_locator."""

    def __init__(self, owner_frame: Any, state: dict[str, Any]) -> None:
        self._owner_frame = owner_frame
        self._state = state
        self.disposed = False

    async def evaluate(self, script: str) -> dict[str, Any]:
        return self._state

    async def owner_frame(self) -> Any:
        return self._owner_frame

    async def dispose(self) -> None:
        self.disposed = True


@pytest.mark.asyncio
async def test_playwright_native_locator_uses_deadline_and_real_frame_path() -> None:
    """resolve_native_locator учитывает deadline и возвращает путь дочернего frame."""
    page = _FakePwPage()
    child_frame = SimpleNamespace(name="child", parent_frame=page, url="https://ex/frame")
    page.frames = [page, child_frame]
    handle = _FakePwHandle(
        child_frame,
        {"kind": "button", "attached": True, "visible": True, "enabled": True, "editable": False},
    )
    locator = MagicMock()
    locator.element_handles = AsyncMock(return_value=[handle])
    backend = PlaywrightLocatorBackend(page)

    frame_ctx, frame_path, frame_id, probe = await backend.resolve_native_locator(
        locator,
        expected_state="visible",
        strict=True,
        candidate_index=None,
        deadline=Deadline.from_timeout(2.0),
    )
    expected_path, expected_id = get_pw_frame_path(page, child_frame)
    assert probe.count == 1
    assert frame_ctx is child_frame
    assert frame_path == expected_path
    assert frame_id == expected_id
    assert frame_path
    assert frame_id != "main"

    now = [0.0]
    deadline = Deadline.from_timeout(0.5, clock=lambda: now[0])
    now[0] = 1.0
    empty_locator = MagicMock()
    empty_locator.element_handles = AsyncMock(return_value=[])
    _, _, _, empty_probe = await backend.resolve_native_locator(
        empty_locator,
        expected_state="visible",
        strict=True,
        candidate_index=None,
        deadline=deadline,
    )
    assert empty_probe.count == 0


# ---------------------------------------------------------------------------
# Vision: frame_path источника и обёртка TimeoutError
# ---------------------------------------------------------------------------


class _VisionBackend:
    """Минимальный fake backend для проверки vision-разрешения."""

    provider = "playwright"
    session_id: str | None = "sess-1"
    target_key = "page-1"
    session_generation = 1
    registry: SessionTargetRegistry | None = None

    async def resolve_frame_path(
        self, steps: Any, deadline: Deadline
    ) -> tuple[Any, tuple[str, ...], str]:
        if steps:
            return "child", ("frame-0",), "frame-0"
        return "main", (), "main"

    async def get_document_identity(
        self, frame_ctx: Any, frame_path: tuple[str, ...], frame_id: str
    ) -> DocumentIdentity:
        return DocumentIdentity(
            target_key="page-1",
            frame_path=frame_path,
            frame_id=frame_id,
            generation=1,
            url="https://example.com",
            document_token="doc-1",
        )

    async def element_at_top_level_point(
        self,
        frame_ctx: Any,
        frame_path: tuple[str, ...],
        point: TopLevelPoint,
        *,
        expected_state: str,
    ) -> ProbeResult:
        return ProbeResult(
            count=1,
            candidates=(ProbeMatch(0, "button", True, True, True, False),),
            handle="vision-handle",
        )

    async def to_top_level_point(
        self, frame_ctx: Any, frame_path: tuple[str, ...], point: Any
    ) -> TopLevelPoint:
        return TopLevelPoint(point.x, point.y)

    async def capture_viewport(self, frame_ctx: Any, frame_path: tuple[str, ...]) -> ScreenshotInfo:
        return ScreenshotInfo(
            image=b"png",
            width=640,
            height=480,
            pixel_space="css_viewport",
            dpr=1.0,
            scroll_x=0.0,
            scroll_y=0.0,
        )


@pytest.mark.asyncio
async def test_resolve_vision_match_uses_source_frame_path() -> None:
    """resolve_vision_match использует frame_path из VisionMatchSource."""
    from browser_stealth.locators._vision_resolve import resolve_vision_match

    backend = _VisionBackend()
    match = VisionMatch(
        bbox=(10, 20, 30, 40),
        confidence=0.9,
        source=VisionMatchSource(
            width=640,
            height=480,
            frame_path=("frame-0",),
            document_key="page-1",
            generation=1,
        ),
    )
    target = await resolve_vision_match(
        backend,  # type: ignore[arg-type]
        match,
        state="visible",
        deadline=Deadline.from_timeout(1.0),
    )
    assert target.ref.frame_ref.frame_path == ("frame-0",)


@pytest.mark.asyncio
async def test_probe_vision_step_wraps_provider_timeout() -> None:
    """Таймаут vision-провайдера превращается в ElementNotFoundError с кодом таймаута."""
    from browser_stealth.locators._strategies import _StrategyStep
    from browser_stealth.locators._vision_resolve import probe_vision_step

    class SlowVision:
        async def locate(self, image: bytes, query: VisualQuery) -> list[VisionMatch]:
            await asyncio.sleep(1.0)
            return []

    spec = LocatorSpec(vision=VisualQuery(text="Login"))
    backend = _VisionBackend()
    with pytest.raises(ElementNotFoundError) as exc_info:
        await probe_vision_step(
            backend=backend,  # type: ignore[arg-type]
            step=_StrategyStep(
                kind="vision", spec=spec, strategy_id="primary_vision", is_primary=True
            ),
            remaining_strategies=(),
            frame_ctx="main",
            frame_path=(),
            identity=DocumentIdentity(
                target_key="page-1",
                frame_path=(),
                frame_id="main",
                generation=1,
                url="https://example.com",
                document_token="doc-1",
            ),
            expected_state="visible",
            strict=True,
            candidate_index=None,
            spec=spec,
            requested=RequestedDescriptor(target_kind="locator_spec", strategies=("vision",)),
            vision_provider=SlowVision(),
            deadline=Deadline.from_timeout(0.05),
            force_healed=False,
            attempts=0,
        )
    assert exc_info.value.code == "resolution_timeout"


# ---------------------------------------------------------------------------
# Testing: recorder и snapshot
# ---------------------------------------------------------------------------


def test_recorder_build_report_filters_invalid_items_and_fields() -> None:
    """build_report пропускает некорректные записи и лишние поля."""
    recorder = DOMActionRecorder()
    raw_data: dict[str, Any] = {
        "page_url": "https://example.com",
        "page_title": "Example",
        "actions": [
            {
                "action_id": 1,
                "event_type": "click",
                "timestamp": "2026-01-01T00:00:00",
                "elapsed_seconds": 1.0,
                "tag_name": "button",
                "computed_selector": "#btn",
                "unknown_field": "ignored",
            },
            "not-a-dict",
            {"action_id": "bad"},
        ],
        "checklist": [
            {"id": "c1", "label": "Step 1", "extra": True},
            {"broken": True},
        ],
        "session_viewport": {
            "width": 1280,
            "height": 720,
            "device_pixel_ratio": 1.0,
            "breakpoint": "desktop_wide",
            "extra": "ignored",
        },
    }
    report = recorder.build_report(raw_data)
    assert report.total_actions == 1
    assert report.actions[0].action_id == 1
    assert len(report.checklist) == 1
    assert report.session_viewport is not None
    assert report.session_viewport.width == 1280


@pytest.mark.asyncio
async def test_recorder_wait_for_finish_stops_after_poll_errors() -> None:
    """wait_for_finish прерывается после N подряд неудачных опросов при timeout=None."""
    recorder = DOMActionRecorder()
    tab = MagicMock()

    async def failing_evaluate(expression: str) -> object:
        raise RuntimeError("page unavailable")

    tab.evaluate = failing_evaluate
    with pytest.raises(RuntimeError, match="не удался"):
        await recorder.wait_for_finish(tab, poll_interval=0.0, max_poll_errors=3)


def test_snapshot_recorder_rejects_path_traversal(tmp_path: Any) -> None:
    """Имя снапшота с .. не выходит за пределы snapshot_dir."""
    recorder = SnapshotRecorder(snapshot_dir=tmp_path / "snaps")
    with pytest.raises(ValueError):
        recorder.save("../../outside", "<p>x</p>")
