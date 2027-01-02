"""Unit-тесты моделей локаторов, ActionResult, исключений, дедлайна и реестра."""

from __future__ import annotations

import sys

import pytest
from pydantic import ValidationError

from browser_stealth._click_types import ActionResult, ClickResult
from browser_stealth.exceptions import (
    AmbiguousElementError,
    BrowserSessionError,
    BrowserStealthError,
    ClickInterceptedError,
    ElementNotFoundError,
    ElementObscuredError,
    LocatorError,
    StaleTargetError,
    UnsupportedCapabilityError,
    UnsupportedProviderCapabilityError,
)
from browser_stealth.locators._deadline import Deadline
from browser_stealth.locators._registry import SessionTargetRegistry
from browser_stealth.locators.models import (
    CandidateDescription,
    DocumentRef,
    ElementRef,
    FrameRef,
    FrameSpec,
    LocatorSpec,
    RequestedDescriptor,
    ResolutionMetadata,
    ResolvedElement,
    VisionMatch,
    VisionMatchSource,
    VisualQuery,
)


def test_locators_package_has_no_heavy_imports() -> None:
    """Импорт locators в чистом процессе не загружает playwright, nodriver или selenium."""
    import subprocess

    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, browser_stealth, browser_stealth.locators; "
                "assert 'playwright' not in sys.modules; "
                "assert 'nodriver' not in sys.modules; "
                "assert 'selenium' not in sys.modules"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0


def test_frame_spec_validation() -> None:
    """FrameSpec требует ровно одно непустое поле и скрывает значения в repr."""
    f1 = FrameSpec(selector="iframe#app")
    assert "iframe#app" not in repr(f1)

    with pytest.raises(ValidationError):
        FrameSpec()
    with pytest.raises(ValidationError):
        FrameSpec(selector="iframe", name="app")
    with pytest.raises(ValidationError):
        FrameSpec(url="   ")


def test_locator_spec_validation_rules() -> None:
    """Проверяет все ограничения валидации LocatorSpec."""
    spec = LocatorSpec(primary="#submit", role="button", name="Отправить")
    assert spec.css_selector == "#submit"
    assert "#submit" not in repr(spec)
    assert "Отправить" not in repr(spec)

    # primary и selector с одинаковым значением разрешены
    assert LocatorSpec(primary="#a", selector="#a").css_selector == "#a"

    # primary и selector с разными значениями запрещены
    with pytest.raises(ValidationError):
        LocatorSpec(primary="#a", selector="#b")

    # Нужен хотя бы один критерий
    with pytest.raises(ValidationError):
        LocatorSpec()

    # name требует role, exact требует text
    with pytest.raises(ValidationError):
        LocatorSpec(name="Submit")
    with pytest.raises(ValidationError):
        LocatorSpec(selector="#a", exact=True)

    # Не более одного primary механизма
    with pytest.raises(ValidationError):
        LocatorSpec(selector="#a", xpath="//button")
    with pytest.raises(ValidationError):
        LocatorSpec(selector="#a", test_id="btn")
    with pytest.raises(ValidationError):
        LocatorSpec(xpath="//button", test_id="btn")

    # shadow=True несовместим с xpath
    with pytest.raises(ValidationError):
        LocatorSpec(xpath="//button", shadow=True)

    # candidate_index только при strict=False и >= 0
    with pytest.raises(ValidationError):
        LocatorSpec(selector="#a", candidate_index=0)
    with pytest.raises(ValidationError):
        LocatorSpec(selector="#a", strict=False, candidate_index=-1)
    assert LocatorSpec(selector="#a", strict=False, candidate_index=1).candidate_index == 1

    # Пустые строки запрещены
    with pytest.raises(ValidationError):
        LocatorSpec(selector="  ")

    # Вложенные fallbacks и переопределение frame/scope/state/shadow запрещены
    with pytest.raises(ValidationError):
        LocatorSpec(
            selector="#a",
            fallbacks=(LocatorSpec(text="OK", fallbacks=(LocatorSpec(role="button"),)),),
        )
    with pytest.raises(ValidationError):
        LocatorSpec(
            selector="#a",
            scope="#root",
            fallbacks=(LocatorSpec(text="OK", scope="#other"),),
        )
    with pytest.raises(ValidationError):
        LocatorSpec(
            selector="#a",
            state="enabled",
            fallbacks=(LocatorSpec(text="OK", state="visible"),),
        )
    with pytest.raises(ValidationError):
        LocatorSpec(
            selector="#a",
            shadow=True,
            fallbacks=(LocatorSpec(text="OK", shadow=False),),
        )
    with pytest.raises(ValidationError):
        LocatorSpec(
            selector="#a",
            frame=FrameSpec(name="f1"),
            fallbacks=(LocatorSpec(text="OK", frame=FrameSpec(name="f2")),),
        )


def test_vision_models_validation() -> None:
    """VisualQuery и VisionMatch валидируют границы координат и confidence."""
    q = VisualQuery(text="Кнопка входа", region=(0, 0, 100, 50))
    assert "Кнопка входа" not in repr(q)

    match = VisionMatch(
        bbox=(10, 20, 30, 40),
        confidence=0.9,
        label="login",
        source=VisionMatchSource(width=1280, height=720, pixel_space="css_viewport"),
    )
    assert match.confidence == 0.9

    with pytest.raises(ValidationError):
        VisionMatch(bbox=(10, 20, 0, 40), confidence=0.5)
    with pytest.raises(ValidationError):
        VisionMatch(bbox=(-1, 20, 30, 40), confidence=0.5)
    with pytest.raises(ValidationError):
        VisionMatch(bbox=(10, 20, 30, 40), confidence=1.5)


def test_action_result_and_click_result_compatibility() -> None:
    """ClickResult совместим с ActionResult и сохраняет прежнюю equality."""
    legacy = ClickResult("clicked", 10, 20, "#btn", reason="target")
    enriched = ClickResult(
        "clicked",
        10,
        20,
        "#btn",
        reason="target",
        candidate_count=1,
        elapsed_ms=12.5,
    )
    assert isinstance(legacy, ActionResult)
    assert legacy == enriched
    assert legacy.clicked is True
    assert legacy.action == "click"

    ref = ElementRef(
        ref_id="ref-1",
        session_id="sess-1",
        provider="playwright",
        target_key="t-1",
        frame_ref=FrameRef(frame_id="main", frame_path=()),
        document_ref=DocumentRef(target_id="t-1", frame_path=(), generation=1),
        resolved_by="primary_css",
    )
    meta = ResolutionMetadata(
        requested=RequestedDescriptor(target_kind="locator_spec", strategies=("css",)),
        resolved_by="primary_css",
    )
    dto = ResolvedElement(ref=ref, resolution=meta)
    assert dto.ref.ref_id == "ref-1"

    action_res = ActionResult(
        action="type",
        status="typed",
        target=ref,
        resolution=meta,
        elapsed_ms=42.0,
    )
    dumped = action_res.to_dict()
    assert dumped["action"] == "type"
    assert dumped["status"] == "typed"
    assert "selector" not in dumped


def test_error_hierarchy_and_serialization() -> None:
    """Проверяет иерархию новых исключений и безопасную сериализацию."""
    ambig = AmbiguousElementError(
        candidate_count=3,
        candidates=[
            CandidateDescription(index=0, kind="button", attached=True, visible=True, enabled=True),
            CandidateDescription(index=1, kind="button", attached=True, visible=True, enabled=True),
            CandidateDescription(index=2, kind="button", attached=True, visible=True, enabled=True),
        ],
    )
    assert isinstance(ambig, LocatorError)
    assert isinstance(ambig, BrowserStealthError)
    assert ambig.code == "ambiguous_element"
    d = ambig.to_dict()
    assert d["candidate_count"] == 3
    candidates = d["candidates"]
    assert isinstance(candidates, list)
    assert len(candidates) == 3

    not_found = ElementNotFoundError("not found")
    assert isinstance(not_found, LocatorError)
    assert isinstance(not_found, RuntimeError)
    assert not_found.code == "element_not_found"

    stale = StaleTargetError("stale")
    assert stale.code == "stale_target"
    assert stale.kind == "stale"

    click_err = ClickInterceptedError(ClickResult("intercepted", 1, 2, "#b", "overlay", "div#ov"))
    assert isinstance(click_err, ElementObscuredError)
    assert click_err.code == "element_obscured"
    assert "div#ov" not in str(click_err.to_dict())

    prov_err = UnsupportedProviderCapabilityError("no")
    assert isinstance(prov_err, UnsupportedCapabilityError)
    assert isinstance(prov_err, BrowserSessionError)


def test_deadline_uses_single_monotonic_budget() -> None:
    """Deadline не сбрасывается и точно отслеживает остаток по часам."""
    now = 100.0
    deadline = Deadline.from_timeout(5.0, clock=lambda: now)
    assert deadline.remaining() == 5.0
    now = 103.5
    assert deadline.remaining() == 1.5
    assert deadline.slice_window(2.0) == 1.5
    assert deadline.slice_window(0.5) == 0.5
    assert not deadline.expired()
    now = 105.0
    assert deadline.remaining() == 0.0
    assert deadline.expired()


def test_session_target_registry_lifecycle() -> None:
    """SessionTargetRegistry хранит и инвалидирует ссылки по target_key и clear()."""
    reg = SessionTargetRegistry("sess-1")
    ref = ElementRef(
        ref_id="r1",
        session_id="sess-1",
        provider="playwright",
        target_key="page-1",
        frame_ref=FrameRef(frame_id="main"),
        document_ref=DocumentRef(target_id="page-1", generation=1),
        resolved_by="primary_css",
    )
    reg.register(
        ref=ref,
        spec=LocatorSpec(selector="#ok"),
        resolved_by="primary_css",
        healed=False,
        strategy_id="primary_css",
        frame_path=(),
        document_key="doc-1",
        generation=1,
    )
    assert reg.get("r1") is not None
    reg.invalidate_target("page-1")
    assert reg.get("r1") is None

    cid = reg.register_vision_capture(
        VisionMatchSource(width=800, height=600, document_key="page-2", generation=1)
    )
    assert reg.get_vision_capture(cid) is not None
    reg.clear()
    assert reg.get_vision_capture(cid) is None
