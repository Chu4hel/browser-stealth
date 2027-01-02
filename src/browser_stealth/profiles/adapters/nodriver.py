"""Адаптер экспорта и импорта профилей для nodriver (CDP)."""

from typing import Any, Literal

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


def _extract_cookie_field(c: Any, *keys: str, default: Any = None) -> Any:
    """Безопасно извлекает значение поля из словаря или CDP-объекта Cookie."""
    if isinstance(c, dict):
        for k in keys:
            if k in c and c[k] is not None:
                return c[k]
        return default
    for k in keys:
        if hasattr(c, k):
            val = getattr(c, k)
            if val is not None:
                return getattr(val, "value", val)
    return default


async def export_nodriver_profile(tab: Any) -> BrowserProfile:
    """Экспортировать профиль сессии из вкладки nodriver Tab через CDP.

    Args:
        tab: Объект nodriver.Tab.

    Returns:
        Экземпляр BrowserProfile.
    """
    raw_cookies = None
    try:
        raw_cookies = await tab.send("Network.getAllCookies")
    except Exception:
        try:
            from nodriver.cdp import network

            raw_cookies = await tab.send(network.get_all_cookies())
        except Exception:
            try:
                from nodriver.cdp import network

                raw_cookies = await tab.send(network.get_cookies())
            except Exception as e:
                logger.debug("Не удалось получить куки через CDP: %s", e)

    raw_list: list[Any] = []
    if isinstance(raw_cookies, list):
        raw_list = raw_cookies
    elif isinstance(raw_cookies, dict):
        raw_list = raw_cookies.get("cookies", [])
    elif hasattr(raw_cookies, "cookies"):
        cookies_attr = getattr(raw_cookies, "cookies")
        if isinstance(cookies_attr, list):
            raw_list = cookies_attr

    cookies_list: list[CookieData] = []
    for c in raw_list:
        name = _extract_cookie_field(c, "name", default="")
        if not name:
            continue
        value = _extract_cookie_field(c, "value", default="")
        domain = _extract_cookie_field(c, "domain", default="")
        path = _extract_cookie_field(c, "path", default="/")
        expires = _extract_cookie_field(c, "expires", "expiry", default=None)
        http_only = bool(_extract_cookie_field(c, "httpOnly", "http_only", default=False))
        secure = bool(_extract_cookie_field(c, "secure", default=False))

        raw_same_site = _extract_cookie_field(c, "sameSite", "same_site", default=None)
        same_site_normalized: Literal["Strict", "Lax", "None"] | None = None
        if raw_same_site is not None:
            val_str = str(getattr(raw_same_site, "value", raw_same_site)).capitalize()
            if val_str == "Strict":
                same_site_normalized = "Strict"
            elif val_str == "Lax":
                same_site_normalized = "Lax"
            elif val_str == "None":
                same_site_normalized = "None"

        cookies_list.append(
            CookieData(
                name=str(name),
                value=str(value),
                domain=str(domain),
                path=str(path),
                expires=float(expires) if expires is not None else None,
                http_only=http_only,
                secure=secure,
                same_site=same_site_normalized,
            )
        )

    # Извлечение User-Agent
    user_agent = None
    try:
        eval_res = await tab.evaluate("navigator.userAgent")
        if isinstance(eval_res, str):
            user_agent = eval_res
    except Exception as e:
        logger.debug("Не удалось получить userAgent из nodriver: %s", e)

    return BrowserProfile(
        engine_origin="nodriver",
        cookies=cookies_list,
        storage=StorageData(),
        headers=HeaderData(user_agent=user_agent),
    )


async def import_nodriver_profile(
    tab: Any,
    profile: BrowserProfile,
    *,
    strict: bool = False,
) -> ProfileApplicationReport:
    """Импортировать переносимые данные профиля во вкладку nodriver Tab через CDP.

    Args:
        tab: Объект nodriver.Tab.
        profile: Экземпляр BrowserProfile.
        strict: Прерывать применение при первой ошибке.

    Returns:
        Отчёт о применённых, пропущенных и неудавшихся категориях.

    Raises:
        RuntimeError: Ошибка применения cookies или User-Agent в строгом режиме.
    """
    items: list[ProfileApplicationItem] = []
    warnings: list[str] = []
    if profile.cookies:
        cdp_cookies: list[dict[str, Any]] = []
        for c in profile.cookies:
            cookie_dict: dict[str, Any] = {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
            }
            if c.expires is not None:
                cookie_dict["expires"] = c.expires
            if c.http_only:
                cookie_dict["httpOnly"] = c.http_only
            if c.secure:
                cookie_dict["secure"] = c.secure
            if c.same_site:
                cookie_dict["sameSite"] = c.same_site
            cdp_cookies.append(cookie_dict)

        cookie_error = None
        try:
            await tab.send("Network.setCookies", {"cookies": cdp_cookies})
        except Exception as exc:
            cookie_error = _safe_profile_error(profile, exc)
        if cookie_error is None:
            items.append(ProfileApplicationItem(category="cookies", status="applied"))
        else:
            items.append(
                ProfileApplicationItem(category="cookies", status="failed", reason=cookie_error)
            )
            message = f"Не удалось применить cookies в nodriver: {cookie_error}"
            warnings.append(message)
            logger.warning("%s", message)
            if strict:
                raise _ProfileApplicationError(
                    message,
                    report=_interrupted_profile_report("nodriver", tuple(items), tuple(warnings)),
                )
    else:
        items.append(
            ProfileApplicationItem(
                category="cookies",
                status="skipped",
                reason="В профиле нет cookies",
            )
        )

    if profile.headers.user_agent:
        user_agent_error = None
        try:
            from browser_stealth.antidetect.core import _build_user_agent_metadata_payload

            cdp_platform, ua_meta_dict = _build_user_agent_metadata_payload(
                profile.headers.user_agent
            )
            await tab.send(
                "Network.setUserAgentOverride",
                {
                    "userAgent": profile.headers.user_agent,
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
            message = f"Не удалось установить User-Agent в nodriver: {user_agent_error}"
            warnings.append(message)
            logger.warning("%s", message)
            if strict:
                raise _ProfileApplicationError(
                    message,
                    report=_interrupted_profile_report("nodriver", tuple(items), tuple(warnings)),
                )
    else:
        items.append(
            ProfileApplicationItem(
                category="user_agent",
                status="skipped",
                reason="В профиле не задан User-Agent",
            )
        )

    items.extend(
        (
            ProfileApplicationItem(
                category="local_storage",
                status="skipped",
                reason="nodriver не поддерживает импорт LocalStorage",
            ),
            ProfileApplicationItem(
                category="session_storage",
                status="skipped",
                reason="nodriver не поддерживает импорт SessionStorage",
            ),
            ProfileApplicationItem(
                category="indexed_db",
                status="skipped",
                reason="nodriver не поддерживает импорт IndexedDB",
            ),
            ProfileApplicationItem(
                category="headers",
                status="skipped",
                reason="nodriver не поддерживает импорт пользовательских заголовков",
            ),
        )
    )
    return ProfileApplicationReport(
        provider="nodriver", items=tuple(items), warnings=tuple(warnings)
    )
