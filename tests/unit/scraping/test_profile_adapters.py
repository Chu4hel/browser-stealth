"""Тесты адаптеров профилей браузеров (nodriver, playwright, selenium)."""

import traceback
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from browser_stealth.profiles.adapters.nodriver import (
    export_nodriver_profile,
    import_nodriver_profile,
)
from browser_stealth.profiles.adapters.playwright import (
    export_playwright_profile,
    import_playwright_profile,
)
from browser_stealth.profiles.adapters.selenium import (
    export_selenium_profile,
    import_selenium_profile,
)
from browser_stealth.profiles.manager import ProfileManager
from browser_stealth.profiles.models import (
    BrowserProfile,
    CookieData,
    HeaderData,
    ProfileApplicationItem,
    ProfileApplicationReport,
    StorageData,
)


@pytest.mark.asyncio
async def test_playwright_adapter():
    context_mock = AsyncMock()
    context_mock.storage_state.return_value = {
        "cookies": [
            {
                "name": "pw_token",
                "value": "12345",
                "domain": "example.org",
                "path": "/",
                "expires": 1700000000,
                "httpOnly": True,
                "secure": True,
                "sameSite": "Lax",
            }
        ],
        "origins": [
            {
                "origin": "https://example.org",
                "localStorage": [{"name": "key", "value": "val"}],
            }
        ],
    }

    profile = await export_playwright_profile(context_mock)
    assert profile.engine_origin == "playwright"
    assert len(profile.cookies) == 1
    assert profile.cookies[0].name == "pw_token"
    assert profile.storage.local_storage["https://example.org"]["key"] == "val"

    # Импорт
    await import_playwright_profile(context_mock, profile)
    context_mock.add_cookies.assert_called_once()


@pytest.mark.asyncio
async def test_nodriver_adapter():
    tab_mock = AsyncMock()
    tab_mock.send.side_effect = [
        {
            "cookies": [
                {
                    "name": "nd_cookie",
                    "value": "abc",
                    "domain": "nodriver.dev",
                    "path": "/",
                    "sameSite": "Strict",
                }
            ]
        },
        None,  # for Network.setCookies
        None,  # for Network.setUserAgentOverride
    ]
    tab_mock.evaluate.return_value = "Mozilla/5.0 Nodriver"

    profile = await export_nodriver_profile(tab_mock)
    assert profile.engine_origin == "nodriver"
    assert len(profile.cookies) == 1
    assert profile.cookies[0].name == "nd_cookie"
    assert profile.headers.user_agent == "Mozilla/5.0 Nodriver"

    await import_nodriver_profile(tab_mock, profile)
    assert tab_mock.send.call_count >= 2


@pytest.mark.asyncio
async def test_nodriver_adapter_cdp_cookie_objects():
    """Проверяет экспорт, когда send возвращает список объектов cdp.network.Cookie с enum same_site."""

    class FakeSameSiteEnum:
        value = "Lax"

    class FakeCDPCookie:
        def __init__(self):
            self.name = "cdp_token"
            self.value = "secret_xyz"
            self.domain = "target.com"
            self.path = "/api"
            self.expires = 1700000000.0
            self.http_only = True
            self.secure = True
            self.same_site = FakeSameSiteEnum()

    tab_mock = AsyncMock()
    tab_mock.send.return_value = [FakeCDPCookie()]
    tab_mock.evaluate.return_value = "Mozilla/5.0 Nodriver"

    profile = await export_nodriver_profile(tab_mock)
    assert len(profile.cookies) == 1
    cookie = profile.cookies[0]
    assert cookie.name == "cdp_token"
    assert cookie.value == "secret_xyz"
    assert cookie.domain == "target.com"
    assert cookie.path == "/api"
    assert cookie.expires == 1700000000.0
    assert cookie.http_only is True
    assert cookie.secure is True
    assert cookie.same_site == "Lax"


@pytest.mark.asyncio
async def test_nodriver_adapter_wrapped_result_and_direct_list():
    """Проверяет экспорт, когда send возвращает объект с атрибутом .cookies или список словарей."""

    # 1. Объект с атрибутом .cookies
    class FakeCDPResult:
        def __init__(self, cookies):
            self.cookies = cookies

    tab_mock = AsyncMock()
    tab_mock.send.return_value = FakeCDPResult(
        cookies=[
            {
                "name": "wrapped_cookie",
                "value": "val1",
                "domain": ".site.org",
                "sameSite": "Strict",
            }
        ]
    )
    tab_mock.evaluate.return_value = None

    profile = await export_nodriver_profile(tab_mock)
    assert len(profile.cookies) == 1
    assert profile.cookies[0].name == "wrapped_cookie"
    assert profile.cookies[0].same_site == "Strict"

    # 2. Прямой список словарей
    tab_mock.send.return_value = [
        {
            "name": "direct_list_cookie",
            "value": "val2",
            "domain": "site2.org",
        }
    ]
    profile2 = await export_nodriver_profile(tab_mock)
    assert len(profile2.cookies) == 1
    assert profile2.cookies[0].name == "direct_list_cookie"
    assert profile2.cookies[0].value == "val2"


def test_selenium_adapter():
    driver_mock = MagicMock()
    driver_mock.get_cookies.return_value = [
        {
            "name": "sel_cookie",
            "value": "sel_val",
            "domain": "selenium.dev",
            "path": "/",
            "expiry": 1800000000,
            "httpOnly": False,
            "secure": True,
            "sameSite": "Lax",
        }
    ]
    driver_mock.execute_script.return_value = "Mozilla/5.0 Selenium"

    profile = export_selenium_profile(driver_mock)
    assert profile.engine_origin == "selenium"
    assert len(profile.cookies) == 1
    assert profile.cookies[0].name == "sel_cookie"
    assert profile.headers.user_agent == "Mozilla/5.0 Selenium"

    import_selenium_profile(driver_mock, profile)
    driver_mock.add_cookie.assert_called_once()


def _portable_profile() -> BrowserProfile:
    return BrowserProfile(
        cookies=[CookieData(name="session", value="cookie-sentinel", domain="example.com")],
        storage=StorageData(
            local_storage={"https://example.com": {"theme": "dark"}},
            session_storage={"https://example.com": {"session": "session-sentinel"}},
            indexed_db={"https://example.com": {"record": "indexed-sentinel"}},
        ),
        headers=HeaderData(
            user_agent="ua-sentinel",
            custom_headers={"X-Test": "header-sentinel"},
        ),
    )


def test_profile_application_models_are_strict_frozen_and_safe() -> None:
    applied = ProfileApplicationItem(category="cookies", status="applied")
    skipped = ProfileApplicationItem(category="headers", status="skipped", reason="unsupported")
    failed = ProfileApplicationItem(category="local_storage", status="failed", reason="origin")
    report = ProfileApplicationReport(
        provider="playwright",
        items=(applied, skipped, failed),
        warnings=("warning",),
    )

    assert report.applied == (applied,)
    assert report.skipped == (skipped,)
    assert report.failed == (failed,)
    assert report.model_dump() == {
        "provider": "playwright",
        "items": (
            {"category": "cookies", "status": "applied", "reason": None},
            {"category": "headers", "status": "skipped", "reason": "unsupported"},
            {"category": "local_storage", "status": "failed", "reason": "origin"},
        ),
        "warnings": ("warning",),
    }
    assert "cookie-sentinel" not in report.model_dump_json()
    assert "header-sentinel" not in report.model_dump_json()

    with pytest.raises(ValidationError):
        ProfileApplicationItem(category="unknown", status="applied")
    with pytest.raises(ValidationError):
        ProfileApplicationReport(provider="playwright", unexpected="value")
    with pytest.raises(ValidationError):
        setattr(report, "provider", "selenium")


@pytest.mark.asyncio
async def test_playwright_report_applied_and_explicitly_skipped() -> None:
    context = AsyncMock()
    page = AsyncMock()
    context.new_page.return_value = page

    report = await import_playwright_profile(
        context,
        _portable_profile(),
        provider="custom-playwright",
    )

    assert report.provider == "custom-playwright"
    assert {item.category for item in report.applied} == {"cookies", "local_storage"}
    assert {item.category for item in report.skipped} == {
        "session_storage",
        "indexed_db",
        "headers",
        "user_agent",
    }
    assert report.failed == ()
    assert report.warnings == ()
    context.add_cookies.assert_awaited_once()
    page.goto.assert_awaited_once_with("https://example.com")
    page.evaluate.assert_awaited_once()
    page.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_playwright_non_strict_reports_safe_per_origin_failures() -> None:
    context = AsyncMock()
    context.add_cookies.side_effect = RuntimeError("cookie-sentinel")
    failed_page = AsyncMock()
    failed_page.goto.side_effect = RuntimeError("storage-sentinel")
    successful_page = AsyncMock()
    context.new_page.side_effect = [failed_page, successful_page]
    profile = _portable_profile()
    profile.storage.local_storage["https://example.com"]["theme"] = "storage-sentinel"
    profile.storage.local_storage["https://second.example.com"] = {"key": "value"}

    report = await import_playwright_profile(context, profile)

    assert {item.category for item in report.failed} == {"cookies", "local_storage"}
    assert len(report.applied) == 1
    assert report.applied[0].category == "local_storage"
    assert len(report.warnings) == 2
    failed_page.close.assert_awaited_once()
    successful_page.close.assert_awaited_once()
    serialized = f"{report.model_dump()!r}{report.model_dump_json()}"
    for secret in ("cookie-sentinel", "storage-sentinel", "ua-sentinel", "header-sentinel"):
        assert secret not in serialized


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["playwright", "camoufox"])
@pytest.mark.parametrize("failed_category", ["cookies", "local_storage"])
async def test_playwright_strict_raises_safe_error(
    failed_category: str,
    provider: str,
) -> None:
    context = AsyncMock()
    if failed_category == "cookies":
        context.add_cookies.side_effect = RuntimeError("cookie-sentinel")
    else:
        context.new_page.return_value.goto.side_effect = RuntimeError("storage-sentinel")

    with pytest.raises(RuntimeError) as exc_info:
        await import_playwright_profile(
            context, _portable_profile(), strict=True, provider=provider
        )

    rendered = "".join(traceback.format_exception(exc_info.value))
    assert "cookie-sentinel" not in str(exc_info.value)
    assert "storage-sentinel" not in rendered
    assert exc_info.value.__context__ is None
    assert exc_info.value.report.provider == provider
    assert exc_info.value.report.failed[0].category == failed_category
    assert {item.category for item in exc_info.value.report.skipped} >= {
        "session_storage",
        "indexed_db",
        "headers",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["playwright", "camoufox"])
async def test_playwright_compatible_strict_report_lists_empty_categories(
    provider: str,
) -> None:
    context = AsyncMock()
    profile = BrowserProfile(headers=HeaderData(user_agent="ua-sentinel"))

    report = await import_playwright_profile(context, profile, strict=True, provider=provider)

    assert report.provider == provider
    assert report.applied == ()
    assert report.failed == ()
    assert {item.category for item in report.skipped} == {
        "cookies",
        "local_storage",
        "session_storage",
        "indexed_db",
        "headers",
        "user_agent",
    }
    assert any("User-Agent" in (item.reason or "") for item in report.skipped)
    context.add_cookies.assert_not_awaited()
    context.new_page.assert_not_awaited()
    assert "ua-sentinel" not in report.model_dump_json()


@pytest.mark.asyncio
async def test_nodriver_report_applies_cookie_and_user_agent() -> None:
    tab = AsyncMock()
    tab.send.return_value = None

    report = await import_nodriver_profile(tab, _portable_profile(), strict=True)

    assert report.provider == "nodriver"
    assert {item.category for item in report.applied} == {"cookies", "user_agent"}
    assert {item.category for item in report.skipped} == {
        "local_storage",
        "session_storage",
        "indexed_db",
        "headers",
    }
    assert report.failed == ()
    assert [call.args[0] for call in tab.send.await_args_list] == [
        "Network.setCookies",
        "Network.setUserAgentOverride",
    ]
    assert "header-sentinel" not in report.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("failed_category", ["cookies", "user_agent"])
async def test_nodriver_non_strict_and_strict_failures(failed_category: str) -> None:
    secret = "cookie-sentinel" if failed_category == "cookies" else "ua-sentinel"
    failed_method = (
        "Network.setCookies" if failed_category == "cookies" else "Network.setUserAgentOverride"
    )

    async def send(method: str, _params: dict[str, object] | None = None) -> None:
        if method == failed_method:
            raise RuntimeError(secret)

    tab = AsyncMock()
    tab.send.side_effect = send
    report = await import_nodriver_profile(tab, _portable_profile())

    assert [item.category for item in report.failed] == [failed_category]
    assert len(report.applied) == 1
    assert len(report.warnings) == 1
    assert secret not in report.model_dump_json()

    strict_tab = AsyncMock()
    strict_tab.send.side_effect = send
    with pytest.raises(RuntimeError) as exc_info:
        await import_nodriver_profile(strict_tab, _portable_profile(), strict=True)
    assert secret not in str(exc_info.value)
    assert exc_info.value.__context__ is None
    assert exc_info.value.report.failed[0].category == failed_category
    assert len(exc_info.value.report.skipped) >= 4


def test_selenium_report_applies_cookie_and_user_agent() -> None:
    driver = MagicMock()
    driver.execute_cdp_cmd.return_value = None

    report = import_selenium_profile(driver, _portable_profile(), strict=True)

    assert {item.category for item in report.applied} == {"cookies", "user_agent"}
    assert report.failed == ()
    assert "ua-sentinel" not in report.model_dump_json()


def test_selenium_non_strict_continues_after_per_cookie_failure() -> None:
    driver = MagicMock()
    driver.add_cookie.side_effect = [None, RuntimeError("second-cookie-sentinel")]
    profile = _portable_profile()
    profile.cookies.append(
        CookieData(name="second", value="second-cookie-sentinel", domain="example.com")
    )

    report = import_selenium_profile(driver, profile)

    assert report.provider == "selenium"
    assert [item.category for item in report.failed] == ["cookies"]
    assert {item.category for item in report.skipped} == {
        "local_storage",
        "session_storage",
        "indexed_db",
        "headers",
    }
    assert driver.add_cookie.call_count == 2
    driver.execute_cdp_cmd.assert_called_once()
    cdp_method, cdp_payload = driver.execute_cdp_cmd.call_args.args
    assert cdp_method == "Network.setUserAgentOverride"
    assert cdp_payload["userAgent"] == "ua-sentinel"
    assert isinstance(cdp_payload["userAgentMetadata"], dict)
    assert len(report.warnings) == 1
    assert "second-cookie-sentinel" not in report.model_dump_json()


def test_selenium_strict_stops_at_failed_cookie() -> None:
    driver = MagicMock()
    driver.add_cookie.side_effect = RuntimeError("cookie-sentinel")
    profile = _portable_profile()
    profile.cookies.append(
        CookieData(name="second", value="second-cookie-sentinel", domain="example.com")
    )

    with pytest.raises(RuntimeError) as exc_info:
        import_selenium_profile(driver, profile, strict=True)

    assert driver.add_cookie.call_count == 1
    assert "cookie-sentinel" not in str(exc_info.value)
    assert "cookie-sentinel" not in "".join(traceback.format_exception(exc_info.value))
    assert exc_info.value.__context__ is None
    assert exc_info.value.report.failed[0].category == "cookies"
    assert len(exc_info.value.report.skipped) >= 4


@pytest.mark.asyncio
async def test_profile_manager_compatibility_wrappers_and_reports() -> None:
    profile = _portable_profile()
    context = AsyncMock()
    assert await ProfileManager.import_to_playwright(context, profile) is None
    playwright_report = await ProfileManager.import_to_playwright_report(
        context,
        profile,
        strict=True,
        provider="manager-playwright",
    )
    assert isinstance(playwright_report, ProfileApplicationReport)
    assert playwright_report.provider == "manager-playwright"

    tab = AsyncMock()
    tab.send.return_value = None
    assert await ProfileManager.import_to_nodriver(tab, profile) is None
    nodriver_report = await ProfileManager.import_to_nodriver_report(tab, profile, strict=True)
    assert isinstance(nodriver_report, ProfileApplicationReport)
    assert nodriver_report.provider == "nodriver"

    driver = MagicMock()
    assert ProfileManager.import_to_selenium(driver, profile) is None
    selenium_report = ProfileManager.import_to_selenium_report(driver, profile, strict=True)
    assert isinstance(selenium_report, ProfileApplicationReport)
    assert selenium_report.provider == "selenium"
