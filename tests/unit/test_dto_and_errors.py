"""Тесты строгих DTO, безопасности сериализации, retry-политики и WorkerPool."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from browser_stealth import (
    ActionResult,
    BrowserCancelledError,
    BrowserSessionConfigurationError,
    BrowserSessionDisconnectedError,
    BrowserSessionStatus,
    BrowserSessionTimeoutError,
    BrowserStatus,
    CapabilityReport,
    DocumentRef,
    DownloadResult,
    ElementRef,
    ElementTimeoutError,
    FrameRef,
    NavigationResult,
    NavigationTimeoutError,
    PageSnapshot,
    ProfileLeaseLostError,
    ProfileReport,
    ProxyError,
    ProxyStatus,
    ProxySummary,
    RequestedDescriptor,
    ResolutionMetadata,
    ResolvedElement,
    SafeCause,
    TabInfo,
    UnsupportedCapabilityError,
    inspect,
    is_retryable_error,
)
from browser_stealth.concurrency import InMemoryTaskQueue, Job, WorkerPool


def test_strict_dtos_frozen_extra_forbid_and_no_secrets_in_json() -> None:
    """Все DTO неизменяемы, запрещают лишние поля и не сериализуют query/secrets."""
    secret_url = "https://user:pass@example.com/path?token=secret-123&code=xyz#frag"

    tab = TabInfo(tab_id="t1", provider="playwright", active=True, title="Main", url=secret_url)
    assert tab.schema_version == 1
    assert "secret-123" not in (tab.url or "")
    assert "pass@" not in (tab.url or "")
    assert "#frag" not in (tab.url or "")
    assert "secret-123" not in tab.model_dump_json()
    with pytest.raises(ValidationError):
        TabInfo(tab_id="t1", provider="playwright", extra_field="bad")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        tab.active = False  # type: ignore[misc]

    nav = NavigationResult(requested_url=secret_url, final_url=secret_url, http_status=200)
    assert nav.schema_version == 1
    assert "secret-123" not in nav.model_dump_json()
    assert "pass@" not in nav.model_dump_json()

    dl = DownloadResult(
        artifact_id="a1",
        source_url=secret_url,
        filename="report.pdf",
        mime_type="application/pdf",
        size_bytes=1024,
    )
    assert dl.schema_version == 1
    assert "secret-123" not in dl.model_dump_json()

    sess_status = BrowserSessionStatus(
        state="ready",
        provider="playwright",
        proxy=ProxyStatus(
            source="configured",
            effective=ProxySummary(protocol="http", host="1.2.3.4", port=8080, has_auth=True),
        ),
    )
    b_status = BrowserStatus.from_session_status(sess_status)
    assert b_status.schema_version == 1
    assert b_status.proxy is not None and b_status.proxy.host == "1.2.3.4"
    assert "1.2.3.4" in b_status.model_dump_json()

    prof = ProfileReport(
        profile_id="p1",
        state="ready",
        portability_capabilities=("cookies", "local_storage"),
    )
    assert prof.schema_version == 1
    assert "cookies" in prof.model_dump_json()

    cap = CapabilityReport(
        provider="playwright",
        operation="resolve",
        supported=True,
        operations={"resolve": "supported", "vision": "unknown"},
    )
    assert cap.schema_version == 1
    assert "supported" in cap.model_dump_json()

    ref = ElementRef(
        ref_id="r1",
        session_id="s1",
        provider="playwright",
        target_key="p1",
        frame_ref=FrameRef(frame_id="main"),
        document_ref=DocumentRef(target_id="p1", generation=1),
        resolved_by="primary_css",
    )
    meta = ResolutionMetadata(
        requested=RequestedDescriptor(target_kind="locator_spec", strategies=("css",)),
        resolved_by="primary_css",
    )
    resolved = ResolvedElement(ref=ref, resolution=meta)
    assert resolved.schema_version == 1
    act = ActionResult(action="click", status="clicked", target=ref, resolution=meta)
    assert act.to_dict()["schema_version"] == 1


@pytest.mark.parametrize(
    ("exc", "expected_retryable"),
    [
        (ElementTimeoutError("timeout"), True),
        (NavigationTimeoutError("nav timeout"), True),
        (BrowserSessionTimeoutError("op timeout"), True),
        (ProxyError("bad proxy"), False),
        (UnsupportedCapabilityError("no cap"), False),
        (BrowserSessionDisconnectedError("disconnected"), False),
        (BrowserCancelledError("cancelled"), False),
        (asyncio.CancelledError(), False),
        (ProfileLeaseLostError("lease lost"), False),
        (BrowserSessionConfigurationError("bad config"), False),
    ],
)
def test_retry_policy_table(exc: BaseException, expected_retryable: bool) -> None:
    """Table-driven проверка retry-политики по классу ошибки."""
    assert is_retryable_error(exc) is expected_retryable


def test_error_contract_has_safe_message_and_cause() -> None:
    """BrowserStealthError имеет safe_message и не сериализует сырой __cause__."""
    raw = RuntimeError("internal token=abc123")
    err = ProxyError(
        safe_message="Прокси недоступен",
        cause=SafeCause(
            code="proxy_connect",
            kind="proxy",
            retryable=False,
            message="Ошибка подключения к прокси",
            error_type="RuntimeError",
        ),
        operation="launch",
    )
    err.__cause__ = raw
    assert err.safe_message == "Прокси недоступен"
    dumped = err.to_dict()
    assert dumped["code"] == "proxy_error"
    assert dumped["kind"] == "proxy"
    assert dumped["retryable"] is False
    assert "abc123" not in str(dumped)


@pytest.mark.asyncio
async def test_worker_pool_uses_retryable_and_dead_letters_non_retryable() -> None:
    """WorkerPool отправляет неретраибельные ошибки сразу в dead-letter без повторов."""
    queue = InMemoryTaskQueue()
    await queue.enqueue(Job(payload={"url": "https://example.com"}, max_attempts=3))
    calls = 0

    async def handler(_payload: dict[str, Any]) -> None:
        nonlocal calls
        calls += 1
        raise UnsupportedCapabilityError("capability missing; secret_token=xyz")

    pool = WorkerPool(queue=queue, handler=handler, max_workers=1)
    await pool.start()
    for _ in range(40):
        dead = await queue.dead_letters()
        if dead:
            break
        await asyncio.sleep(0.05)
    await pool.stop()

    assert calls == 1
    dead = await queue.dead_letters()
    assert len(dead) == 1
    assert "xyz" not in dead[0].last_error


@pytest.mark.asyncio
async def test_inspect_typed_endpoints_return_page_snapshot() -> None:
    """inspect.snapshot_typed и find_typed возвращают версионированные PageSnapshot/PageNodeInfo."""
    tab = AsyncMock()
    tab.evaluate = AsyncMock(
        return_value={
            "url": "https://example.com/login?token=secret-xyz",
            "title": "Login",
            "viewport": {"width": 1280, "height": 720, "scrollX": 0, "scrollY": 0},
            "nodes": [
                {
                    "tag": "button",
                    "role": "button",
                    "name": "Войти",
                    "text": "Войти",
                    "selector": "#login",
                    "box": [10, 20, 100, 40],
                    "visible": True,
                    "enabled": True,
                    "attrs": {},
                }
            ],
            "total": 1,
            "truncated": False,
        }
    )

    snap = await inspect.snapshot_typed(tab, session_id="s1", page_id="p1")
    assert isinstance(snap, PageSnapshot)
    assert snap.schema_version == 1
    assert "secret-xyz" not in snap.model_dump_json()
    assert len(snap.nodes) == 1

    nodes = await inspect.find_typed(tab, role="button", text="Войти")
    assert len(nodes) == 1
    assert nodes[0].selector == "#login"
