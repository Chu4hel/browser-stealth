"""Регрессионные тесты исправлений код-ревью 0.8.0 (proxy/concurrency/permissions)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.concurrency.models import ClaimedJob, Job, Lease, safe_error
from browser_stealth.concurrency.pool import BrowserProcessPool
from browser_stealth.concurrency.queues import PersistentTaskQueue
from browser_stealth.concurrency.queues.redis import RedisTaskQueue
from browser_stealth.concurrency.reaper import IdleBrowserReaper, IdleReaperConfig
from browser_stealth.concurrency.tabs import SessionTabPool
from browser_stealth.permissions.api import build_permission_prefs
from browser_stealth.permissions.models import Permission, PermissionPolicy
from browser_stealth.proxy.models import ProxyConfig
from browser_stealth.proxy.parser import parse_proxy
from browser_stealth.proxy.pool import ProxyPool
from browser_stealth.proxy.resolver import SmartProxyResolver
from browser_stealth.proxy.storage import KeyringProxyStorage
from browser_stealth.proxy.tunnel import AsyncProxyTunnel


class _MemorySecrets:
    """Минимальное хранилище секретов для тестов."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get_secret(self, key: str) -> str | None:
        return self.values.get(key)

    def save_secret(self, key: str, value: str) -> None:
        self.values[key] = value

    def delete_secret(self, key: str) -> None:
        self.values.pop(key, None)


class _FailingSecrets(_MemorySecrets):
    """Хранилище, всегда падающее при записи."""

    def save_secret(self, key: str, value: str) -> None:
        raise RuntimeError("keyring-secret")


@pytest.mark.asyncio
async def test_resolver_disk_cache_does_not_store_proxy_password(tmp_path: Path) -> None:
    """Файловый кэш резолвера не содержит пароль прокси открытым текстом."""
    cache_path = tmp_path / "proxy_cache.json"
    resolver = SmartProxyResolver(cache_path=cache_path, use_memory_cache=False)
    secret = "disk-cache-secret"
    raw = f"http://user:{secret}@1.2.3.4:8080"

    with patch.object(resolver, "probe_proxy", new=AsyncMock(return_value=True)):
        resolved = await resolver.resolve(raw)

    assert resolved == raw
    assert cache_path.exists()
    text = cache_path.read_text(encoding="utf-8")
    assert secret not in text


def test_proxy_config_hides_password_encodes_credentials_and_brackets_ipv6() -> None:
    """ProxyConfig скрывает пароль, кодирует креды и оборачивает IPv6 в скобки."""
    proxy = ProxyConfig(
        protocol="http",
        host="2001:db8::1",
        port=8080,
        username="u@x",
        password="p@ss:/",
    )

    assert "p@ss:/" not in repr(proxy)
    assert "p@ss:/" not in str(proxy)
    assert "p@ss:/" not in str(proxy.model_dump())
    assert proxy.server_url == "http://[2001:db8::1]:8080"
    assert proxy.url == "http://u%40x:p%40ss%3A%2F@[2001:db8::1]:8080"
    assert proxy.masked_url == "http://u%40x:***@[2001:db8::1]:8080"
    assert proxy.to_chrome_arg() == "--proxy-server=http://[2001:db8::1]:8080"


def test_proxy_storage_reports_failure_and_does_not_share_fallback() -> None:
    """Ошибка записи в Keyring не считается успехом и не кэширует пароль в fallback."""
    storage = KeyringProxyStorage(secret_manager=cast(Any, _FailingSecrets()))
    raw = "http://user:storage-secret@proxy.example:8080"

    assert storage.set_proxy("profile", raw) is False
    assert storage.get_proxy("profile") is None

    working = KeyringProxyStorage(secret_manager=cast(Any, _MemorySecrets()))
    assert working.set_proxy("profile", raw) is True
    other = KeyringProxyStorage(secret_manager=cast(Any, _FailingSecrets()))
    assert other.get_proxy("profile") is None


def test_safe_error_redacts_url_credentials() -> None:
    """safe_error редактирует user:password@host в тексте ошибки."""
    message = safe_error("connect failed for http://user:super-secret@proxy.example:8080")

    assert "super-secret" not in message
    assert "proxy.example:8080" in message


@pytest.mark.asyncio
async def test_process_pool_reserves_worker_from_reaper() -> None:
    """Возвращённый get_or_create_worker воркер защищён от reaper до захвата lock."""

    async def factory(key: str) -> object:
        return object()

    pool = BrowserProcessPool(
        worker_factory=factory,
        max_parallel_workers=2,
        idle_timeout_seconds=0.001,
        scale_to_zero_seconds=0.001,
        check_interval_seconds=10.0,
    )
    try:
        await pool.get_or_create_worker("k")
        pool._worker_last_used["k"] = time.time() - 1000

        closed = await pool.reap_idle_workers()

        assert closed == 0
        assert "k" in pool.workers
    finally:
        await pool.close_all()


@pytest.mark.asyncio
async def test_redis_nack_forwards_retryable_flag() -> None:
    """Redis nack передаёт retryable в Lua-скрипт и учитывает его при dead-letter."""
    calls: list[tuple[str, list[str], list[str]]] = []

    class _FakeRedis:
        def register_script(self, source: str) -> Any:
            async def runner(*, keys: list[str], args: list[str]) -> int:
                calls.append((source, list(keys), list(args)))
                return 1

            return runner

    queue = RedisTaskQueue(redis_client=_FakeRedis())
    claim = ClaimedJob(
        job=Job(payload={"x": 1}, job_id="job-1", max_attempts=5),
        attempt=1,
        lease=Lease("token", time.time() + 100),
    )

    assert await queue.nack(claim, "boom", retryable=False) is True
    finish_calls = [(src, args) for src, _, args in calls if "retryable" in src]
    assert finish_calls
    assert finish_calls[-1][1][-1] == "0"

    assert await queue.ack(claim) is True
    finish_calls = [(src, args) for src, _, args in calls if "retryable" in src]
    assert finish_calls[-1][1][-1] == "1"


@pytest.mark.asyncio
async def test_tabs_pool_does_not_close_foreign_tabs_by_default() -> None:
    """Без явного флага чужие вкладки браузера не закрываются."""
    close_mock = AsyncMock()
    pool = SessionTabPool(max_tabs=3, close_tab_fn=close_mock)
    foreign = MagicMock()
    browser = MagicMock()
    browser.tabs = [foreign]
    browser.get = AsyncMock(return_value=MagicMock())

    await pool.get_or_create_tab(browser, "session-1")

    close_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_tabs_pool_closes_orphans_when_flag_enabled() -> None:
    """Явный флаг разрешает закрытие осиротевших вкладок браузера."""
    close_mock = AsyncMock()
    pool = SessionTabPool(max_tabs=3, close_tab_fn=close_mock, close_orphan_tabs=True)
    foreign = MagicMock()
    browser = MagicMock()
    browser.tabs = [foreign]
    browser.get = AsyncMock(return_value=MagicMock())

    await pool.get_or_create_tab(browser, "session-1")

    close_mock.assert_awaited_with(foreign)


@pytest.mark.asyncio
async def test_tabs_pool_ignores_stale_browser_tabs_for_lru() -> None:
    """Устаревший список browser.tabs не вызывает лишнее LRU-вытеснение."""
    close_mock = AsyncMock()
    pool = SessionTabPool(max_tabs=2, close_tab_fn=close_mock)
    tab1 = MagicMock()
    tab2 = MagicMock()
    browser = MagicMock()
    browser.tabs = [MagicMock() for _ in range(10)]
    browser.get = AsyncMock(side_effect=[tab1, tab2])

    await pool.get_or_create_tab(browser, "session-1")
    await pool.get_or_create_tab(browser, "session-2")

    assert pool.get_session("session-1") is not None
    assert pool.get_session("session-2") is not None
    close_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_tabs_pool_closes_new_tab_when_hook_fails() -> None:
    """Исключение в on_tab_created закрывает созданную вкладку и не регистрирует сессию."""
    close_mock = AsyncMock()
    pool = SessionTabPool(max_tabs=2, close_tab_fn=close_mock)
    new_tab = MagicMock()
    browser = MagicMock()
    browser.get = AsyncMock(return_value=new_tab)

    async def failing_hook(tab: Any) -> None:
        raise RuntimeError("hook failed")

    with pytest.raises(RuntimeError, match="hook failed"):
        await pool.get_or_create_tab(browser, "session-1", on_tab_created=failing_hook)

    close_mock.assert_awaited_with(new_tab)
    assert pool.active_session_count == 0


@pytest.mark.asyncio
async def test_reaper_validates_overrides_and_parses_bool_strings() -> None:
    """Overrides reaper перевалидируются, а строка 'false' читается как False."""

    async def close(key: str) -> None:
        return None

    with pytest.raises(ValueError):
        IdleBrowserReaper(
            close_worker_fn=close,
            is_worker_busy_fn=lambda key: False,
            get_active_workers_fn=list,
            get_last_used_fn=lambda key: 0.0,
            idle_timeout_seconds=-1.0,
        )

    cfg = IdleReaperConfig.from_settings(config_dict={"enabled": "false"})
    assert cfg.enabled is False

    reaper = IdleBrowserReaper(
        close_worker_fn=close,
        is_worker_busy_fn=lambda key: False,
        get_active_workers_fn=list,
        get_last_used_fn=lambda key: 0.0,
        config=cfg,
    )
    with pytest.raises(ValueError):
        reaper.configure(check_interval_seconds=0.0)


@pytest.mark.asyncio
async def test_persistent_queue_prunes_finished_jobs(tmp_path: Path) -> None:
    """Старые completed/dead задания удаляются из таблицы jobs."""
    queue = PersistentTaskQueue(
        tmp_path / "queue.db",
        dedup_ttl=10.0,
        finished_retention_seconds=10.0,
        enable_metrics=False,
    )
    try:
        job = Job(payload={}, job_id="done")
        assert await queue.enqueue(job) is True
        claim = await queue.claim()
        assert claim is not None
        assert await queue.ack(claim) is True

        old = time.time() - 1000
        with queue._db_lock:
            assert queue._conn is not None
            queue._conn.execute(
                "UPDATE jobs SET finished_at=? WHERE job_id=?",
                (old, "done"),
            )

        assert await queue.size() == 0
        with queue._db_lock:
            assert queue._conn is not None
            row = queue._conn.execute("SELECT COUNT(*) FROM jobs WHERE job_id='done'").fetchone()
        assert int(row[0]) == 0
    finally:
        await queue.close()


def test_permission_prefs_rejects_clipboard_conflict() -> None:
    """Конфликтующие настройки clipboard-read/write не перезаписывают друг друга молча."""
    conflict = PermissionPolicy(
        allow={Permission.CLIPBOARD_READ},
        deny={Permission.CLIPBOARD_WRITE},
    )
    with pytest.raises(ValueError, match="Конфликт"):
        build_permission_prefs(conflict)

    same = PermissionPolicy(allow={Permission.CLIPBOARD_READ, Permission.CLIPBOARD_WRITE})
    prefs = build_permission_prefs(same)
    assert prefs == {"profile.default_content_setting_values": {"clipboard": 1}}


@pytest.mark.asyncio
async def test_socks4_rejected_code_is_not_success(tmp_path: Path) -> None:
    """Код SOCKS4 0x5B (request rejected) считается ошибкой, а 0x5A — успехом."""
    resolver = SmartProxyResolver(cache_path=tmp_path / "cache.json")
    writer = MagicMock()
    writer.drain = AsyncMock()
    writer.wait_closed = AsyncMock()

    rejected = AsyncMock()
    rejected.read.return_value = b"\x00\x5b\x00\x50\x01\x01\x01\x01"
    with patch(
        "browser_stealth.proxy.resolver.asyncio.open_connection",
        new=AsyncMock(return_value=(rejected, writer)),
    ):
        assert await resolver.probe_proxy("socks4://1.2.3.4:1080") is False

    accepted = AsyncMock()
    accepted.read.return_value = b"\x00\x5a\x00\x50\x01\x01\x01\x01"
    with patch(
        "browser_stealth.proxy.resolver.asyncio.open_connection",
        new=AsyncMock(return_value=(accepted, writer)),
    ):
        assert await resolver.probe_proxy("socks4://1.2.3.4:1080") is True


def test_proxy_parser_handles_at_in_password_and_unquotes_colon_format() -> None:
    """Парсер поддерживает @ в пароле и выполняет unquote в колоночных форматах."""
    p1 = parse_proxy("user:p@ss@proxy.example:8080")
    assert p1.username == "user"
    assert p1.password == "p@ss"
    assert p1.host == "proxy.example"
    assert p1.port == 8080

    p2 = parse_proxy("proxy.example:8080:user%40x:pass%2F1")
    assert p2.username == "user@x"
    assert p2.password == "pass/1"

    p3 = parse_proxy("user%40x:pass%2F1:proxy.example:8080")
    assert p3.username == "user@x"
    assert p3.password == "pass/1"
    assert p3.host == "proxy.example"


def test_proxy_pool_keys_without_password_and_prunes_sticky_map() -> None:
    """Пул не различает прокси по паролю и очищает истёкшие sticky-привязки."""
    now = 1_000_000.0
    pool = ProxyPool(strategy="sticky", sticky_ttl=10.0)
    pool.add("http://user:secret-one@1.2.3.4:8080")
    pool.add("http://user:secret-two@1.2.3.4:8080")

    assert len(pool.get_all()) == 1

    with patch("browser_stealth.proxy.pool.time.time", return_value=now):
        first = pool.get_next(key="session-a")
        assert first is not None
        assert "secret-one" not in str(pool._sticky_map)

    with patch("browser_stealth.proxy.pool.time.time", return_value=now + 100):
        second = pool.get_next(key="session-b")
        assert second is not None
        assert "session-a" not in pool._sticky_map
        assert "session-b" in pool._sticky_map


@pytest.mark.asyncio
async def test_tunnel_enforces_connect_and_read_timeouts() -> None:
    """Туннель ограничивает open_connection и readuntil таймаутом и закрывает соединение."""
    tunnel = AsyncProxyTunnel(
        ProxyConfig(host="proxy.example", port=8080, protocol="http"),
        timeout=0.01,
    )
    client_reader = AsyncMock()
    client_writer = MagicMock()
    client_writer.drain = AsyncMock()
    client_writer.write = MagicMock()

    async def hanging_open(*args: Any, **kwargs: Any) -> tuple[Any, Any]:
        await asyncio.sleep(5)
        raise AssertionError("unreachable")

    with (
        patch(
            "browser_stealth.proxy.tunnel.asyncio.open_connection",
            new=hanging_open,
        ),
        patch("browser_stealth.proxy.tunnel.logger"),
    ):
        await asyncio.wait_for(
            tunnel._handle_connect("example.com:443", client_reader, client_writer),
            timeout=1.0,
        )

    assert any(
        b"502" in call.args[0]
        for call in client_writer.write.call_args_list
        if call.args and isinstance(call.args[0], bytes)
    )

    remote_reader = AsyncMock()

    async def hanging_readuntil(separator: bytes) -> bytes:
        await asyncio.sleep(5)
        return b""

    remote_reader.readuntil = hanging_readuntil
    remote_writer = MagicMock()
    remote_writer.write = MagicMock()
    remote_writer.drain = AsyncMock()
    remote_writer.close = MagicMock()
    remote_writer.wait_closed = AsyncMock()
    client_writer.reset_mock()

    with (
        patch(
            "browser_stealth.proxy.tunnel.asyncio.open_connection",
            new=AsyncMock(return_value=(remote_reader, remote_writer)),
        ),
        patch("browser_stealth.proxy.tunnel.logger"),
    ):
        await asyncio.wait_for(
            tunnel._handle_connect("example.com:443", client_reader, client_writer),
            timeout=1.0,
        )

    remote_writer.close.assert_called()
    remote_writer.wait_closed.assert_awaited()
