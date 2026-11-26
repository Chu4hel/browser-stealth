"""Адаптер экспорта и импорта профилей для Playwright."""

from typing import Any

from browser_stealth.exceptions import OptionalDependencyError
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
from browser_stealth.redaction import safe_url

logger = setup_logger(__name__)


async def export_playwright_profile(context: Any) -> BrowserProfile:
    """Экспортировать профиль сессии из Playwright BrowserContext.

    Args:
        context: Объект playwright.async_api.BrowserContext.

    Returns:
        Экземпляр BrowserProfile.
    """
    try:
        storage_state = await context.storage_state()
    except AttributeError:
        raise OptionalDependencyError("Переданный объект не является Playwright BrowserContext")

    cookies_list: list[CookieData] = []
    for c in storage_state.get("cookies", []):
        cookies_list.append(
            CookieData(
                name=c.get("name", ""),
                value=c.get("value", ""),
                domain=c.get("domain", ""),
                path=c.get("path", "/"),
                expires=c.get("expires"),
                http_only=c.get("httpOnly", False),
                secure=c.get("secure", False),
                same_site=c.get("sameSite"),
            )
        )

    local_storage: dict[str, dict[str, str]] = {}
    for origin_entry in storage_state.get("origins", []):
        origin = origin_entry.get("origin", "")
        ls_dict: dict[str, str] = {}
        for item in origin_entry.get("localStorage", []):
            ls_dict[item["name"]] = item["value"]
        if ls_dict:
            local_storage[origin] = ls_dict

    return BrowserProfile(
        engine_origin="playwright",
        cookies=cookies_list,
        storage=StorageData(local_storage=local_storage),
        headers=HeaderData(),
    )


async def import_playwright_profile(
    context: Any,
    profile: BrowserProfile,
    *,
    strict: bool = False,
    provider: str = "playwright",
) -> ProfileApplicationReport:
    """Импортировать переносимые данные профиля в Playwright BrowserContext.

    Args:
        context: Объект playwright.async_api.BrowserContext.
        profile: Экземпляр BrowserProfile.
        strict: Прерывать применение при первой ошибке.
        provider: Имя провайдера в отчёте.

    Returns:
        Отчёт о применённых, пропущенных и неудавшихся категориях.

    Raises:
        RuntimeError: Ошибка применения cookies или localStorage в строгом режиме.
    """
    items: list[ProfileApplicationItem] = []
    warnings: list[str] = []
    pw_cookies: list[dict[str, Any]] = []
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
        pw_cookies.append(cookie_dict)

    if pw_cookies:
        cookie_error = None
        try:
            await context.add_cookies(pw_cookies)
        except Exception as exc:
            cookie_error = _safe_profile_error(profile, exc)
        if cookie_error is None:
            items.append(ProfileApplicationItem(category="cookies", status="applied"))
        else:
            items.append(
                ProfileApplicationItem(category="cookies", status="failed", reason=cookie_error)
            )
            message = f"Не удалось применить cookies в Playwright: {cookie_error}"
            warnings.append(message)
            logger.warning("%s", message)
            if strict:
                raise _ProfileApplicationError(
                    message,
                    report=_interrupted_profile_report(provider, tuple(items), tuple(warnings)),
                )
    else:
        items.append(
            ProfileApplicationItem(
                category="cookies",
                status="skipped",
                reason="В профиле нет cookies",
            )
        )

    if profile.storage.local_storage:
        # Восстановление LocalStorage для страниц
        for origin, values in profile.storage.local_storage.items():
            safe_origin = safe_url(origin)
            page = None
            storage_error = None
            try:
                page = await context.new_page()
                await page.goto(origin)
                for key, value in values.items():
                    await page.evaluate(
                        "(args) => localStorage.setItem(args.key, args.val)",
                        {"key": key, "val": value},
                    )
            except Exception as exc:
                storage_error = _safe_profile_error(profile, exc)
            finally:
                if page is not None:
                    try:
                        await page.close()
                    except Exception as exc:
                        close_message = (
                            f"Не удалось закрыть страницу localStorage для origin {safe_origin}: "
                            f"{_safe_profile_error(profile, exc)}"
                        )
                        warnings.append(close_message)
                        logger.warning("%s", close_message)

            if storage_error is None:
                items.append(
                    ProfileApplicationItem(
                        category="local_storage",
                        status="applied",
                        reason=safe_origin or None,
                    )
                )
            else:
                reason = f"{safe_origin}: {storage_error}" if safe_origin else storage_error
                items.append(
                    ProfileApplicationItem(
                        category="local_storage",
                        status="failed",
                        reason=reason,
                    )
                )
                message = (
                    f"Не удалось применить localStorage для origin {safe_origin}: {storage_error}"
                )
                warnings.append(message)
                logger.warning("%s", message)
                if strict:
                    raise _ProfileApplicationError(
                        message,
                        report=_interrupted_profile_report(provider, tuple(items), tuple(warnings)),
                    )
    else:
        items.append(
            ProfileApplicationItem(
                category="local_storage",
                status="skipped",
                reason="В профиле нет LocalStorage",
            )
        )

    user_agent_reason = (
        "Playwright не поддерживает импорт User-Agent в существующий контекст"
        if profile.headers.user_agent
        else "В профиле не задан User-Agent"
    )
    items.append(
        ProfileApplicationItem(category="user_agent", status="skipped", reason=user_agent_reason)
    )

    items.extend(
        (
            ProfileApplicationItem(
                category="session_storage",
                status="skipped",
                reason="Playwright не поддерживает импорт SessionStorage",
            ),
            ProfileApplicationItem(
                category="indexed_db",
                status="skipped",
                reason="Playwright не поддерживает импорт IndexedDB",
            ),
            ProfileApplicationItem(
                category="headers",
                status="skipped",
                reason="Playwright не поддерживает импорт заголовков профиля",
            ),
        )
    )
    return ProfileApplicationReport(provider=provider, items=tuple(items), warnings=tuple(warnings))
