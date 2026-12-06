"""Выдача и запрет разрешений браузера до запроса сайта."""

from browser_stealth.permissions import (
    Permission,
    PermissionPolicy,
    apply_permissions,
    async_apply_permissions,
    build_permission_prefs,
)

policy = PermissionPolicy(
    allow={Permission.GEOLOCATION, Permission.CLIPBOARD_READ},
    deny={Permission.NOTIFICATIONS, Permission.CAMERA, Permission.MICROPHONE},
    origin="https://www.dns-shop.ru",
)


async def prepare_nodriver(tab):
    """Разрешает геолокацию и запрещает уведомления, камеру и микрофон."""
    await async_apply_permissions(tab, policy)


async def prepare_playwright(context):
    """То же для асинхронного Playwright: BrowserContext или Page."""
    await async_apply_permissions(context, policy)


def prepare_selenium(driver):
    """То же для синхронного Selenium WebDriver."""
    apply_permissions(driver, policy)


def chrome_prefs():
    """Разрешения на старте браузера без CDP-команд."""
    return build_permission_prefs(policy)
