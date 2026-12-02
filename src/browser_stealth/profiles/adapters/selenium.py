"""Адаптер экспорта и импорта профилей для Selenium / undetected-chromedriver."""

from typing import Any

from browser_stealth.logging import get_logger as setup_logger
from browser_stealth.profiles.models import (
    BrowserProfile,
    CookieData,
    HeaderData,
    ProfileApplicationItem,
    ProfileApplicationReport,
    StorageData,
    _interrupted_profile_report,
    _ProfileApplicationError,
    _safe_profile_error,
)

logger = setup_logger(__name__)


def export_selenium_profile(driver: Any) -> BrowserProfile:
    """Экспортировать профиль сессии из Selenium WebDriver.

    Args:
        driver: Объект selenium.webdriver.Chrome/Firefox.

    Returns:
        Экземпляр BrowserProfile.
    """
    raw_cookies = driver.get_cookies()
    cookies_list: list[CookieData] = []
    for c in raw_cookies:
        same_site_val = c.get("sameSite")
        same_site_normalized = None
        if same_site_val in ("Strict", "Lax", "None"):
            same_site_normalized = same_site_val

        cookies_list.append(
            CookieData(
                name=c.get("name", ""),
                value=c.get("value", ""),
                domain=c.get("domain", ""),
                path=c.get("path", "/"),
                expires=c.get("expiry"),
                http_only=c.get("httpOnly", False),
                secure=c.get("secure", False),
                same_site=same_site_normalized,
            )
        )

    user_agent = None
    try:
        user_agent = driver.execute_script("return navigator.userAgent;")
    except Exception as e:
        logger.debug("Не удалось получить userAgent из Selenium: %s", e)

    return BrowserProfile(
        engine_origin="selenium",
        cookies=cookies_list,
        storage=StorageData(),
        headers=HeaderData(user_agent=user_agent if isinstance(user_agent, str) else None),
    )


def import_selenium_profile(
    driver: Any,
    profile: BrowserProfile,
    *,
    strict: bool = False,
) -> ProfileApplicationReport:
    """Импортировать переносимые данные профиля в Selenium WebDriver.

    Args:
        driver: Объект selenium.webdriver.
        profile: Экземпляр BrowserProfile.
        strict: Прерывать применение при ошибке добавления отдельной cookie.

    Returns:
        Отчёт о применённых, пропущенных и неудавшихся категориях.

    Raises:
        RuntimeError: Ошибка добавления cookie в строгом режиме.
    """
    items: list[ProfileApplicationItem] = []
    warnings: list[str] = []
    cookie_errors: list[str] = []
    for c in profile.cookies:
        cookie_dict: dict[str, Any] = {
            "name": c.name,
            "value": c.value,
            "domain": c.domain,
            "path": c.path,
        }
        if c.expires is not None:
            cookie_dict["expiry"] = int(c.expires)
        if c.http_only:
            cookie_dict["httpOnly"] = c.http_only
        if c.secure:
            cookie_dict["secure"] = c.secure
        if c.same_site:
            cookie_dict["sameSite"] = c.same_site

        cookie_error = None
        try:
            driver.add_cookie(cookie_dict)
        except Exception as exc:
            cookie_error = _safe_profile_error(profile, exc)
        if cookie_error is not None:
            cookie_errors.append(cookie_error)
            message = f"Не удалось применить cookie в Selenium: {cookie_error}"
            warnings.append(message)
            logger.warning("%s", message)
            if strict:
                items.append(
                    ProfileApplicationItem(
                        category="cookies",
                        status="failed",
                        reason=cookie_error,
                    )
                )
                raise _ProfileApplicationError(
                    message,
                    report=_interrupted_profile_report("selenium", tuple(items), tuple(warnings)),
                )

    if profile.cookies:
        if cookie_errors:
            items.append(
                ProfileApplicationItem(
                    category="cookies",
                    status="failed",
                    reason=cookie_errors[0],
                )
            )
        else:
            items.append(ProfileApplicationItem(category="cookies", status="applied"))
    else:
        items.append(
            ProfileApplicationItem(
                category="cookies",
                status="skipped",
                reason="В профиле нет cookies",
            )
        )

    user_agent = profile.headers.user_agent
    execute_cdp_cmd = getattr(driver, "execute_cdp_cmd", None)
    if user_agent and callable(execute_cdp_cmd):
        user_agent_error = None
        try:
            from browser_stealth.antidetect.core import _build_user_agent_metadata_payload

            cdp_platform, ua_meta_dict = _build_user_agent_metadata_payload(user_agent)
            execute_cdp_cmd(
                "Network.setUserAgentOverride",
                {
                    "userAgent": user_agent,
                    "platform": cdp_platform,
                    "userAgentMetadata": ua_meta_dict,
                },
            )
        except Exception as exc:
            user_agent_error = _safe_profile_error(profile, exc)
        if user_agent_error is None:
            items.append(ProfileApplicationItem(category="user_agent", status="applied"))
        else:
            items.append(
                ProfileApplicationItem(
                    category="user_agent",
                    status="failed",
                    reason=user_agent_error,
                )
            )
            message = f"Не удалось установить User-Agent в Selenium: {user_agent_error}"
            warnings.append(message)
            logger.warning("%s", message)
            if strict:
                raise _ProfileApplicationError(
                    message,
                    report=_interrupted_profile_report("selenium", tuple(items), tuple(warnings)),
                )
    else:
        reason = (
            "Selenium driver не поддерживает CDP-переопределение User-Agent"
            if user_agent
            else "В профиле не задан User-Agent"
        )
        items.append(
            ProfileApplicationItem(
                category="user_agent",
                status="skipped",
                reason=reason,
            )
        )

    items.extend(
        (
            ProfileApplicationItem(
                category="local_storage",
                status="skipped",
                reason="Selenium не поддерживает импорт LocalStorage",
            ),
            ProfileApplicationItem(
                category="session_storage",
                status="skipped",
                reason="Selenium не поддерживает импорт SessionStorage",
            ),
            ProfileApplicationItem(
                category="indexed_db",
                status="skipped",
                reason="Selenium не поддерживает импорт IndexedDB",
            ),
            ProfileApplicationItem(
                category="headers",
                status="skipped",
                reason="Selenium не поддерживает импорт заголовков профиля",
            ),
        )
    )
    return ProfileApplicationReport(
        provider="selenium", items=tuple(items), warnings=tuple(warnings)
    )
