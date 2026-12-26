"""Unit и multiprocess-тесты для ProfileRegistry, ProfileLease, переносимости и BrowserSession."""

from __future__ import annotations

import asyncio
import multiprocessing
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from browser_stealth import (
    BrowserSession,
    ImportPolicy,
    PortabilityManifest,
    ProfileLeaseLostError,
    ProfileRegistry,
)
from browser_stealth.exceptions import BrowserSessionProfileError, StorageError
from browser_stealth.profiles.models import BrowserProfile, CookieData, StorageData
from browser_stealth.profiles.portability import (
    apply_import_policy,
    build_backend_manifest,
    export_transfer_archive,
    validate_transfer_archive,
)


def _mp_acquire_worker(
    db_path: str,
    profile_id: str,
    owner: str,
    out_q: Any,
    barrier: Any = None,
) -> None:
    """Процесс-воркер для проверки межпроцессной атомарности SQLite acquire."""

    async def _run() -> str:
        reg = ProfileRegistry(db_path)
        if barrier is not None:
            barrier.wait(timeout=15)
        try:
            lease = await reg.acquire(profile_id, owner=owner, ttl=10.0)
            await asyncio.sleep(0.5)
            await lease.release()
            return "acquired"
        except ProfileLeaseLostError:
            return "denied"

    out_q.put(asyncio.run(_run()))


@pytest.mark.asyncio
async def test_registry_acquire_exclusivity_fencing_and_reclaim(tmp_path: Path) -> None:
    """Два одновременных acquire запрещены; reclaim увеличивает fencing_token и блокирует старого."""
    now = 1000.0
    reg = ProfileRegistry(tmp_path / "profiles.db", clock=lambda: now)
    pdir = tmp_path / "shop-main"
    pdir.mkdir()

    rec = await reg.create_profile("shop-main", profile_dir=pdir, display_name="Shop Main")
    assert rec.state == "active"
    assert rec.profile_dir == pdir.resolve()

    lease1 = await reg.acquire("shop-main", owner="worker-1", ttl=30.0)
    assert lease1.fencing_token == 1

    # Второй acquire того же профиля не может быть успешным
    with pytest.raises(ProfileLeaseLostError):
        await reg.acquire("shop-main", owner="worker-2", ttl=30.0)

    # Продвигаем время за TTL -> reclaim
    now = 1035.0
    reclaimed = await reg.reclaim_expired()
    assert len(reclaimed) == 1
    assert reclaimed[0].fencing_token == 2

    # Старый lease1 не может heartbeat, commit_usage или release
    with pytest.raises(ProfileLeaseLostError):
        await lease1.heartbeat()
    with pytest.raises(ProfileLeaseLostError):
        await lease1.commit_usage()
    with pytest.raises(ProfileLeaseLostError):
        await lease1.release()

    # Новый владелец получает монотонно возросший fencing_token
    async with reg.acquire("shop-main", owner="worker-2", ttl=30.0) as lease2:
        assert lease2.fencing_token == 3
        await lease2.heartbeat()

    last_used, last_lease = await reg.get_last_usage("shop-main")
    assert last_used == 1035.0
    assert last_lease is not None and last_lease.released_at is not None


def test_registry_multiprocess_atomicity(tmp_path: Path) -> None:
    """Два отдельных OS-процесса не могут одновременно арендовать один профиль."""
    db_path = tmp_path / "mp_profiles.db"
    pdir = tmp_path / "mp-prof"
    pdir.mkdir()

    async def _setup() -> None:
        reg = ProfileRegistry(db_path)
        await reg.create_profile("mp-1", profile_dir=pdir)

    asyncio.run(_setup())

    ctx = multiprocessing.get_context("spawn")
    q: Any = ctx.Queue()
    barrier = ctx.Barrier(2)
    p1 = ctx.Process(target=_mp_acquire_worker, args=(str(db_path), "mp-1", "proc-1", q, barrier))
    p2 = ctx.Process(target=_mp_acquire_worker, args=(str(db_path), "mp-1", "proc-2", q, barrier))
    p1.start()
    p2.start()
    p1.join(timeout=15)
    p2.join(timeout=15)

    results = sorted([q.get(timeout=2), q.get(timeout=2)])
    assert results == ["acquired", "denied"]


@pytest.mark.asyncio
async def test_registry_windows_paths_archive_delete_and_no_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Archive/mark_deleted сохраняют каталог; Windows path normcase; секреты запрещены."""
    pdir = tmp_path / "UserData"
    pdir.mkdir()
    reg = ProfileRegistry(tmp_path / "reg.db")
    await reg.create_profile("acc-1", profile_dir=pdir, fingerprint_metadata={"os": "windows"})

    # Попытка зарегистрировать тот же каталог в другом регистре (Windows semantics) отклоняется
    alt_case = (
        Path(str(pdir).lower()) if str(pdir) != str(pdir).lower() else Path(str(pdir).upper())
    )
    if alt_case.resolve() == pdir.resolve():
        with pytest.raises(BrowserSessionProfileError):
            await reg.create_profile("acc-dup", profile_dir=alt_case)

    # Секретные ключи запрещены в реестре
    with pytest.raises(ValidationError):
        await reg.create_profile(
            "acc-secret",
            profile_dir=tmp_path / "sec",
            fingerprint_metadata={"proxy_password": "123"},
        )

    # Архивирование и mark_deleted не удаляют пользовательский каталог
    archived = await reg.archive_profile("acc-1")
    assert archived.state == "archived"
    assert pdir.is_dir()

    deleted = await reg.mark_deleted("acc-1")
    assert deleted.state == "deleted"
    assert pdir.is_dir()

    # Диагностика possibly_stale_process при наличии lock-файла без активной аренды
    monkeypatch.setattr("browser_stealth.profiles.registry.is_profile_locked", lambda _p: True)
    loaded = await reg.get_profile("acc-1")
    assert loaded.chromium_locked is True
    assert loaded.possibly_stale_process is True


def test_portability_manifest_archive_validation_and_import_policies(tmp_path: Path) -> None:
    """Manifest честен; повреждённый архив отклоняется; 3 ImportPolicy работают корректно."""
    with pytest.raises(ValidationError):
        PortabilityManifest(full_backup=True, session_storage="unsupported")

    manifest = build_backend_manifest("playwright", "nodriver")
    assert manifest.full_backup is False
    assert manifest.cookies == "supported"
    assert manifest.session_storage == "unsupported"
    assert manifest.extensions == "excluded"

    incoming = BrowserProfile(
        cookies=[
            CookieData(name="sid", value="new-val", domain=".example.com"),
            CookieData(name="extra", value="v2", domain=".example.com"),
        ],
        storage=StorageData(local_storage={"https://example.com": {"theme": "dark", "k": "2"}}),
    )
    target = BrowserProfile(
        cookies=[CookieData(name="sid", value="old-val", domain=".example.com")],
        storage=StorageData(local_storage={"https://example.com": {"theme": "light"}}),
    )

    archive_path = tmp_path / "export.zip"
    export_transfer_archive(
        incoming, archive_path, source_backend="playwright", target_backend="nodriver"
    )
    m2, p2 = validate_transfer_archive(archive_path)
    assert m2.source_backend == "playwright"
    assert len(p2.cookies) == 2

    # Повреждённый архив отклоняется до side effects
    bad_path = tmp_path / "corrupt.zip"
    bad_path.write_bytes(b"not-a-zip-archive")
    with pytest.raises(StorageError):
        validate_transfer_archive(bad_path)

    # 1. FAIL_ON_CONFLICT
    with pytest.raises(BrowserSessionProfileError):
        apply_import_policy(target, incoming, policy=ImportPolicy.FAIL_ON_CONFLICT)

    # 2. MERGE (сохраняет старые, добавляет новые)
    merged, rep_merge = apply_import_policy(
        target,
        incoming,
        policy=ImportPolicy.MERGE,
        source_backend="playwright",
        target_backend="nodriver",
    )
    assert {c.name: c.value for c in merged.cookies} == {"sid": "old-val", "extra": "v2"}
    assert merged.storage.local_storage["https://example.com"] == {"theme": "light", "k": "2"}
    assert "old-val" not in rep_merge.model_dump_json()
    assert "new-val" not in rep_merge.model_dump_json()

    # 3. REPLACE (заменяет значения)
    replaced, rep_replace = apply_import_policy(
        target,
        incoming,
        policy=ImportPolicy.REPLACE,
        source_backend="playwright",
        target_backend="nodriver",
    )
    assert {c.name: c.value for c in replaced.cookies} == {"sid": "new-val", "extra": "v2"}
    assert replaced.storage.local_storage["https://example.com"] == {"theme": "dark", "k": "2"}
    assert rep_replace.transferred == {"cookies": 2, "local_storage": 2}


@pytest.mark.asyncio
async def test_browser_session_closes_on_profile_lease_loss(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BrowserSession закрывает owned-ресурсы и поднимает ProfileLeaseLostError при потере lease."""
    from browser_stealth import (
        AntidetectApplyReport,
        ProviderCapabilities,
        ProxyStatus,
        ResourceOwnership,
    )
    from browser_stealth.session.protocol import AdapterLease, ProviderSnapshot, SessionOpenRequest

    reg = ProfileRegistry(tmp_path / "sess.db")
    pdir = tmp_path / "sess-prof"
    pdir.mkdir()
    await reg.create_profile("s-1", profile_dir=pdir)
    lease = await reg.acquire("s-1", owner="w-1", ttl=30.0)

    closed_called = False

    async def fake_close(lse: Any) -> None:
        nonlocal closed_called
        closed_called = True

    caps = ProviderCapabilities(
        launch=True,
        attach=False,
        cdp=False,
        persistent_profile=True,
        launch_proxy=True,
        wait_modes=("load",),
        new_page=True,
        pages=True,
        native=True,
        native_context=False,
        refresh=True,
        profile_data=False,
        antidetect=False,
        rollback=True,
    )
    fake_adapter = MagicMock()
    fake_adapter.capabilities.return_value = caps
    fake_adapter.prepare = AsyncMock(
        side_effect=lambda cfg, proxy: SessionOpenRequest(
            config=cfg,
            connection_mode="launch",
            ownership_intent=ResourceOwnership(browser_process=True, profile_directory=False),
            proxy_status=ProxyStatus(source="none"),
        )
    )
    fake_lease_obj = AdapterLease(
        native=MagicMock(),
        page=MagicMock(),
        ownership=ResourceOwnership(browser_process=True, profile_directory=False),
        proxy_status=ProxyStatus(source="none"),
        capabilities=caps,
        provider_state={"profile_dir": pdir},
        cleanup=AsyncMock(),
    )
    fake_adapter.open = AsyncMock(return_value=fake_lease_obj)
    fake_adapter.apply_antidetect = AsyncMock(return_value=AntidetectApplyReport(state="applied"))
    fake_adapter.describe = AsyncMock(
        return_value=ProviderSnapshot(
            connected=True,
            current_url="about:blank",
            browser_name="Chrome",
            browser_version="1",
        )
    )
    fake_adapter.close = AsyncMock(side_effect=fake_close)
    monkeypatch.setattr("browser_stealth.session.core.get_adapter", lambda provider: fake_adapter)

    session = BrowserSession.open(provider="nodriver", mode="launch", profile_ref=lease.profile_ref)
    await session.start()

    # Отзываем lease
    await lease.release()

    with pytest.raises(ProfileLeaseLostError):
        await session.goto("https://example.com")

    assert closed_called is True
    assert session.state == "closed"
