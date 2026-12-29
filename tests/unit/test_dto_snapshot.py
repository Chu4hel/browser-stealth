"""Тесты нормализации PageSnapshot и валидаторов DTO."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from browser_stealth.dto import (
    DownloadResult,
    PageNodeInfo,
    PageSnapshot,
    ProfileReport,
    ViewportInfo,
)


def test_page_snapshot_from_raw_dict_normalizes_payload() -> None:
    """from_raw_dict нормализует viewport, узлы, вложенные поля и обрезает секреты."""
    payload: dict[str, object] = {
        "url": "https://user:pass@example.com/page?token=secret-123&page=2",
        "title": "Личный кабинет token=abc123",
        "viewport": {"width": "1280", "height": 720, "scrollX": 12, "scrollY": 34.5},
        "nodes": [
            {
                "tag": "button",
                "role": "button",
                "name": "OK",
                "text": "OK",
                "selector": "#ok",
                "box": [1, 2.5, 30, 40],
                "visible": True,
                "enabled": False,
                "attrs": {"id": "ok", "data-count": 3},
            },
            "not-a-dict",
            {"tag": "input"},
        ],
        "total": -5,
        "truncated": True,
    }

    snapshot = PageSnapshot.from_raw_dict(payload, session_id="s-1", page_id="p-1")

    assert snapshot.session_id == "s-1"
    assert snapshot.page_id == "p-1"
    assert snapshot.viewport == ViewportInfo(
        width=1280.0, height=720.0, scroll_x=12.0, scroll_y=34.5
    )
    assert snapshot.total == 0
    assert snapshot.truncated is True
    assert len(snapshot.nodes) == 2

    first = snapshot.nodes[0]
    assert isinstance(first, PageNodeInfo)
    assert first.tag == "button"
    assert first.role == "button"
    assert first.name == "OK"
    assert first.selector == "#ok"
    assert first.box == (1.0, 2.5, 30.0, 40.0)
    assert first.visible is True
    assert first.enabled is False
    assert first.attrs == {"id": "ok", "data-count": "3"}

    second = snapshot.nodes[1]
    assert second.tag == "input"
    assert second.box == (0.0, 0.0, 0.0, 0.0)
    assert second.attrs == {}

    assert "secret-123" not in snapshot.url
    assert "pass@" not in snapshot.url
    assert "page=2" in snapshot.url
    assert "abc123" not in snapshot.title


def test_page_snapshot_from_raw_dict_defaults_and_snake_viewport() -> None:
    """Поддерживаются snake_case ключи viewport и значения по умолчанию."""
    payload: dict[str, object] = {
        "viewport": {"scroll_x": 1.5, "scroll_y": 2.5},
        "nodes": [],
    }

    snapshot = PageSnapshot.from_raw_dict(payload)

    assert snapshot.url == ""
    assert snapshot.title == ""
    assert snapshot.viewport == ViewportInfo(width=0.0, height=0.0, scroll_x=1.5, scroll_y=2.5)
    assert snapshot.nodes == ()
    assert snapshot.total == 0
    assert snapshot.truncated is False


def test_page_snapshot_from_raw_dict_ignores_bad_container_types() -> None:
    """Некорректные типы viewport/nodes/attrs/box не валят нормализацию."""
    payload: dict[str, object] = {
        "viewport": "bad",
        "nodes": [
            {"tag": "div", "box": [1, 2], "attrs": "bad"},
            {"tag": "span", "box": "bad", "attrs": {"x": None}},
        ],
        "total": "not-a-number",
    }

    snapshot = PageSnapshot.from_raw_dict(payload)

    assert snapshot.viewport.width == 0.0
    assert snapshot.total == 2
    assert snapshot.nodes[0].box == (0.0, 0.0, 0.0, 0.0)
    assert snapshot.nodes[0].attrs == {}
    assert snapshot.nodes[1].box == (0.0, 0.0, 0.0, 0.0)
    assert snapshot.nodes[1].attrs == {"x": "None"}


def test_download_result_sanitizes_source_url_and_validates_size() -> None:
    """DownloadResult обрезает креды/секреты URL и запрещает отрицательный размер."""
    result = DownloadResult(
        artifact_id="a-1",
        source_url="https://user:pass@example.com/file?token=t0ken&name=f.pdf",
        filename="f.pdf",
        mime_type="application/pdf",
        size_bytes=10,
    )

    assert result.schema_version == 1
    assert result.status == "completed"
    assert result.source_url is not None
    assert "t0ken" not in result.source_url
    assert "pass@" not in result.source_url
    assert "token=" in result.source_url

    with pytest.raises(ValidationError):
        DownloadResult(artifact_id="a-1", filename="f.pdf", size_bytes=-1)


def test_profile_report_defaults() -> None:
    """ProfileReport имеет безопасные значения по умолчанию."""
    report = ProfileReport(profile_id="p-1")

    assert report.schema_version == 1
    assert report.state == "ready"
    assert report.portability_capabilities == ()
    assert report.warnings == ()
    assert report.last_used_at is None
    assert report.application_report is None
