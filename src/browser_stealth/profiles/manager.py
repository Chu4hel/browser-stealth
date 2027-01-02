"""Единый фасад управления профилями браузеров."""

from pathlib import Path
from typing import Any

from browser_stealth.crypto import KdfName
from browser_stealth.logging import get_logger as setup_logger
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
from browser_stealth.profiles.hygiene import clean_profile_cache, sanitize_profile
from browser_stealth.profiles.models import BrowserProfile, ProfileApplicationReport
from browser_stealth.profiles.storage import (
    ProfileCompatibilityReport,
    ProfileMigrationResult,
    check_profile_compatibility,
    load_profile_from_file,
    migrate_profile_file,
    save_profile_to_file,
)

logger = setup_logger(__name__)


class ProfileManager:
    """Менеджер для универсального экспорта, конвертации и импорта браузерных профилей."""

    @staticmethod
    def sanitize_profile(
        profile_path: str | Path,
        *,
        reset_crash_flags: bool = True,
        clear_sessions: bool = True,
        profile_dir_name: str = "Default",
        restore_on_startup: int = 1,
    ) -> bool:
        """Очищает профиль Chromium от артефактов падений и сбрасывает флаги некорректного завершения.

        Предотвращает появление инфобара "Восстановить страницы? Chromium завершился некорректно",
        меняющего геометрию viewport и детектируемого антифрод-системами.

        Args:
            profile_path: Путь к корневой директории пользовательских данных (user_data_dir) или профиля.
            reset_crash_flags: Сбросить exit_type в "Normal" и exited_cleanly в True в Preferences.
            clear_sessions: Очистить Sessions/Session_* и Tabs_*.
            profile_dir_name: Имя поддиректории профиля (по умолчанию "Default").
            restore_on_startup: Значение restore_on_startup (1 = открывать новую вкладку).

        Returns:
            True, если очистка выполнена успешно; False в случае ошибки.
        """
        return sanitize_profile(
            profile_path=profile_path,
            reset_crash_flags=reset_crash_flags,
            clear_sessions=clear_sessions,
            profile_dir_name=profile_dir_name,
            restore_on_startup=restore_on_startup,
        )

    @staticmethod
    def clean_cache(
        profile_path: str | Path,
        *,
        extra_subdirs: list[str] | None = None,
    ) -> int:
        """Очищает временные кэши Chromium (Cache, Code Cache, GPUCache, Crashpad).

        Args:
            profile_path: Путь к директории профиля Chromium.
            extra_subdirs: Дополнительные поддиректории для очистки.

        Returns:
            Количество освобожденных байт.
        """
        return clean_profile_cache(profile_path, extra_subdirs=extra_subdirs)

    @staticmethod
    async def export_from_playwright(context: Any) -> BrowserProfile:
        """Экспортировать профиль сессии из Playwright BrowserContext.

        Args:
            context: Объект playwright.async_api.BrowserContext.

        Returns:
            Экземпляр BrowserProfile.
        """
        return await export_playwright_profile(context)

    @staticmethod
    async def import_to_playwright(context: Any, profile: BrowserProfile) -> None:
        """Импортировать профиль сессии в Playwright BrowserContext.

        Args:
            context: Объект playwright.async_api.BrowserContext.
            profile: Экземпляр BrowserProfile.
        """
        await ProfileManager.import_to_playwright_report(context, profile)

    @staticmethod
    async def import_to_playwright_report(
        context: Any,
        profile: BrowserProfile,
        *,
        strict: bool = False,
        provider: str = "playwright",
    ) -> ProfileApplicationReport:
        """Импортировать профиль в Playwright и вернуть отчёт.

        Args:
            context: Объект playwright.async_api.BrowserContext.
            profile: Экземпляр BrowserProfile.
            strict: Прерывать применение при первой ошибке.
            provider: Имя провайдера в отчёте.

        Returns:
            Отчёт о применении переносимых данных профиля.
        """
        return await import_playwright_profile(
            context,
            profile,
            strict=strict,
            provider=provider,
        )

    @staticmethod
    async def export_from_nodriver(tab: Any) -> BrowserProfile:
        """Экспортировать профиль сессии из nodriver Tab.

        Args:
            tab: Объект nodriver.Tab.

        Returns:
            Экземпляр BrowserProfile.
        """
        return await export_nodriver_profile(tab)

    @staticmethod
    async def import_to_nodriver(tab: Any, profile: BrowserProfile) -> None:
        """Импортировать профиль сессии в nodriver Tab.

        Args:
            tab: Объект nodriver.Tab.
            profile: Экземпляр BrowserProfile.
        """
        await ProfileManager.import_to_nodriver_report(tab, profile)

    @staticmethod
    async def import_to_nodriver_report(
        tab: Any,
        profile: BrowserProfile,
        *,
        strict: bool = False,
    ) -> ProfileApplicationReport:
        """Импортировать профиль в nodriver и вернуть отчёт.

        Args:
            tab: Объект nodriver.Tab.
            profile: Экземпляр BrowserProfile.
            strict: Прерывать применение при первой ошибке.

        Returns:
            Отчёт о применении переносимых данных профиля.
        """
        return await import_nodriver_profile(tab, profile, strict=strict)

    @staticmethod
    def export_from_selenium(driver: Any) -> BrowserProfile:
        """Экспортировать профиль сессии из Selenium WebDriver.

        Args:
            driver: Объект selenium.webdriver.

        Returns:
            Экземпляр BrowserProfile.
        """
        return export_selenium_profile(driver)

    @staticmethod
    def import_to_selenium(driver: Any, profile: BrowserProfile) -> None:
        """Импортировать профиль сессии в Selenium WebDriver.

        Args:
            driver: Объект selenium.webdriver.
            profile: Экземпляр BrowserProfile.
        """
        ProfileManager.import_to_selenium_report(driver, profile)

    @staticmethod
    def import_to_selenium_report(
        driver: Any,
        profile: BrowserProfile,
        *,
        strict: bool = False,
    ) -> ProfileApplicationReport:
        """Импортировать профиль в Selenium и вернуть отчёт.

        Args:
            driver: Объект selenium.webdriver.
            profile: Экземпляр BrowserProfile.
            strict: Прерывать применение при ошибке добавления отдельной cookie.

        Returns:
            Отчёт о применении переносимых данных профиля.
        """
        return import_selenium_profile(driver, profile, strict=strict)

    @staticmethod
    def save(
        profile: BrowserProfile,
        filepath: str | Path,
        password: str | None = None,
        *,
        kdf: KdfName = "scrypt",
    ) -> Path:
        """Атомарно сохранить профиль в `.chprofile` с опциональным шифрованием.

        Args:
            profile: Экземпляр BrowserProfile.
            filepath: Путь к сохраняемому файлу.
            password: Пароль для шифрования; пустая строка оставляет профиль открытым.
            kdf: KDF для нового шифрования.

        Returns:
            Path к сохраненному файлу.
        """
        return save_profile_to_file(profile, filepath, password=password, kdf=kdf)

    @staticmethod
    def load(
        filepath: str | Path,
        password: str | None = None,
    ) -> BrowserProfile:
        """Загрузить профиль из `.chprofile` файла с опциональной расшифровкой.

        Args:
            filepath: Путь к файлу .chprofile.
            password: Пароль для расшифровки.

        Returns:
            Экземпляр BrowserProfile.
        """
        return load_profile_from_file(filepath, password=password)

    @staticmethod
    def check_compatibility(
        filepath: str | Path,
        password: str | None = None,
    ) -> ProfileCompatibilityReport:
        """Проверить совместимость `.chprofile` без изменения файла.

        Args:
            filepath: Путь к файлу .chprofile.
            password: Необязательный пароль для проверки.

        Returns:
            Отчёт о формате, читаемости и необходимости миграции.
        """
        return check_profile_compatibility(filepath, password=password)

    @staticmethod
    def migrate(
        filepath: str | Path,
        password: str | None = None,
        *,
        kdf: KdfName = "scrypt",
    ) -> ProfileMigrationResult:
        """Явно мигрировать legacy-профиль в текущий формат.

        Args:
            filepath: Путь к файлу .chprofile.
            password: Пароль legacy-профиля.
            kdf: KDF для нового шифрования.

        Returns:
            Результат миграции и итоговый отчёт.
        """
        return migrate_profile_file(filepath, password=password, kdf=kdf)

    @staticmethod
    def _has_configured_attr(obj: Any, name: str) -> bool:
        """Проверяет наличие явно заданного или классового атрибута без обхода mock-ов.

        ``MagicMock`` генерирует любой атрибут при обращении, поэтому для
        mock-подобных объектов проверяется только реальный ``__dict__``.
        """
        instance_dict = getattr(obj, "__dict__", None)
        if isinstance(instance_dict, dict) and name in instance_dict:
            return True
        cls = type(obj)
        if cls.__module__ == "unittest.mock":
            return False
        return any(name in base.__dict__ for base in cls.__mro__)

    @classmethod
    async def save_profile_after_warmup(
        cls,
        browser_obj: Any,
        filepath: str | Path,
        password: str | None = None,
        metadata: dict[str, str] | None = None,
        driver_type: str | None = None,
        *,
        kdf: KdfName = "scrypt",
    ) -> BrowserProfile:
        """Экспортирует состояние сессии после прогрева и сохраняет в `.chprofile` файл.

        Поддерживает Playwright (BrowserContext или Page), nodriver (Tab) и Selenium WebDriver.

        Args:
            browser_obj: Сессия (Playwright BrowserContext/Page, nodriver Tab или Selenium WebDriver).
            filepath: Путь к сохраняемому файлу (.chprofile).
            password: Опциональный пароль для шифрования данных профиля.
            metadata: Дополнительные метаданные для сохранения в профиле.
            driver_type: Необязательный тип драйвера ('playwright', 'nodriver', 'selenium'). Если None, определяется автоматически.
            kdf: KDF для нового шифрования.

        Returns:
            Экземпляр сохраненного BrowserProfile.
        """
        import datetime

        from browser_stealth.humanize._deps import _is_nodriver

        normalized_driver = (
            driver_type.strip().lower() if isinstance(driver_type, str) else driver_type
        )
        if normalized_driver not in (None, "playwright", "nodriver", "selenium"):
            raise ValueError(
                f"Недопустимый driver_type: {driver_type!r}. "
                "Ожидается 'playwright', 'nodriver' или 'selenium'."
            )

        if normalized_driver == "selenium":
            profile = cls.export_from_selenium(browser_obj)
        elif normalized_driver == "nodriver":
            profile = await cls.export_from_nodriver(browser_obj)
        elif normalized_driver == "playwright":
            context = getattr(browser_obj, "context", browser_obj)
            profile = await cls.export_from_playwright(context)
        elif _is_nodriver(browser_obj):
            profile = await cls.export_from_nodriver(browser_obj)
        elif cls._has_configured_attr(browser_obj, "context"):
            context = getattr(browser_obj, "context", browser_obj)
            profile = await cls.export_from_playwright(context)
        elif (
            cls._has_configured_attr(browser_obj, "storage_state")
            or cls._has_configured_attr(browser_obj, "new_page")
            or cls._has_configured_attr(browser_obj, "add_cookies")
        ):
            profile = await cls.export_from_playwright(browser_obj)
        elif callable(getattr(browser_obj, "get_cookies", None)):
            profile = cls.export_from_selenium(browser_obj)
        else:
            context = getattr(browser_obj, "context", browser_obj)
            profile = await cls.export_from_playwright(context)

        profile.metadata["warmed_up"] = "true"
        profile.metadata["last_warmed_up_at"] = datetime.datetime.now(datetime.UTC).isoformat()
        if metadata:
            profile.metadata.update(metadata)

        cls.save(profile, filepath, password=password, kdf=kdf)
        return profile
