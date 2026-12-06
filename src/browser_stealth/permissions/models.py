"""Модели разрешений браузера и декларативная политика их выдачи.

Разрешения управляются заранее, до запроса сайта: нативная подсказка Chrome
(«Разрешить, когда я на сайте», «Разрешить в этот раз», «Запретить») не
является частью DOM, поэтому закрывается не кликом, а состоянием разрешения
через CDP-команду ``Browser.setPermission`` или prefs профиля.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PermissionSetting = Literal["granted", "denied", "prompt"]
"""Состояние разрешения: ``granted`` — разрешено, ``denied`` — запрещено,
``prompt`` — спрашивать (значение по умолчанию в Chrome)."""


class Permission(StrEnum):
    """Разрешения браузера, которые умеет выдавать и запрещать библиотека.

    Значения совпадают с именами разрешений Playwright и JavaScript API.
    """

    GEOLOCATION = "geolocation"
    NOTIFICATIONS = "notifications"
    CAMERA = "camera"
    MICROPHONE = "microphone"
    CLIPBOARD_READ = "clipboard-read"
    CLIPBOARD_WRITE = "clipboard-write"
    MIDI = "midi"
    MIDI_SYSEX = "midi-sysex"
    BACKGROUND_SYNC = "background-sync"
    PERSISTENT_STORAGE = "persistent-storage"
    PAYMENT_HANDLER = "payment-handler"
    STORAGE_ACCESS = "storage-access"
    IDLE_DETECTION = "idle-detection"
    SENSORS = "sensors"
    WINDOW_MANAGEMENT = "window-management"
    FULLSCREEN = "fullscreen"
    LOCAL_FONTS = "local-fonts"
    SPEAKER_SELECTION = "speaker-selection"


CDP_NAMES: dict[Permission, str] = {
    Permission.GEOLOCATION: "geolocation",
    Permission.NOTIFICATIONS: "notifications",
    Permission.CAMERA: "videoCapture",
    Permission.MICROPHONE: "audioCapture",
    Permission.CLIPBOARD_READ: "clipboardReadWrite",
    Permission.CLIPBOARD_WRITE: "clipboardSanitizedWrite",
    Permission.MIDI: "midi",
    Permission.MIDI_SYSEX: "midiSysex",
    Permission.BACKGROUND_SYNC: "backgroundSync",
    Permission.PERSISTENT_STORAGE: "durableStorage",
    Permission.PAYMENT_HANDLER: "paymentHandler",
    Permission.STORAGE_ACCESS: "storageAccess",
    Permission.IDLE_DETECTION: "idleDetection",
    Permission.SENSORS: "sensors",
    Permission.WINDOW_MANAGEMENT: "windowManagement",
    Permission.FULLSCREEN: "automaticFullscreen",
    Permission.LOCAL_FONTS: "localFonts",
    Permission.SPEAKER_SELECTION: "speakerSelection",
}
"""Соответствие разрешений библиотеки именам ``Browser.PermissionType``."""

PREF_KEYS: dict[Permission, str] = {
    Permission.GEOLOCATION: "geolocation",
    Permission.NOTIFICATIONS: "notifications",
    Permission.CAMERA: "media_stream_camera",
    Permission.MICROPHONE: "media_stream_mic",
    Permission.CLIPBOARD_READ: "clipboard",
    Permission.CLIPBOARD_WRITE: "clipboard",
    Permission.MIDI: "midi",
    Permission.MIDI_SYSEX: "midi_sysex",
    Permission.BACKGROUND_SYNC: "background_sync",
    Permission.PERSISTENT_STORAGE: "persistent_storage",
    Permission.PAYMENT_HANDLER: "payment_handler",
    Permission.STORAGE_ACCESS: "storage_access",
    Permission.IDLE_DETECTION: "idle_detection",
    Permission.SENSORS: "sensors",
    Permission.WINDOW_MANAGEMENT: "window_placement",
    Permission.FULLSCREEN: "automatic_fullscreen",
    Permission.LOCAL_FONTS: "fonts",
    Permission.SPEAKER_SELECTION: "speaker_selection",
}
"""Соответствие разрешений ключам ``profile.default_content_setting_values``."""

SETTING_CODES: dict[PermissionSetting, int] = {
    "granted": 1,
    "denied": 2,
    "prompt": 3,
}
"""Коды разрешений в Chrome prefs: 1 — разрешить, 2 — запретить, 3 — спрашивать."""


class PermissionPolicy(BaseModel):
    """Политика выдачи разрешений для origin.

    Args:
        allow: Разрешения, выдаваемые без запроса.
        deny: Разрешения, запрещаемые без запроса.
        origin: Origin, для которого действует политика
            (например, ``https://www.dns-shop.ru``). ``None`` — для всех сайтов.

    Raises:
        ValueError: Если разрешение указано одновременно в ``allow`` и ``deny``.
    """

    model_config = ConfigDict(frozen=True)

    allow: frozenset[Permission] = Field(
        default_factory=frozenset,
        description="Разрешения, которые выдаются без запроса.",
    )
    deny: frozenset[Permission] = Field(
        default_factory=frozenset,
        description="Разрешения, которые запрещаются без запроса.",
    )
    origin: str | None = Field(
        default=None,
        description="Origin для политики; None — для всех сайтов.",
    )

    @model_validator(mode="after")
    def _check_no_conflicts(self) -> PermissionPolicy:
        """Не разрешает указывать одно разрешение и в allow, и в deny."""
        overlap = self.allow & self.deny
        if overlap:
            names = ", ".join(sorted(permission.value for permission in overlap))
            raise ValueError(f"Разрешение одновременно в allow и deny: {names}")
        return self

    def setting_for(self, permission: Permission) -> PermissionSetting | None:
        """Возвращает состояние разрешения по политике.

        Args:
            permission: Проверяемое разрешение.

        Returns:
            ``granted`` для ``allow``, ``denied`` для ``deny``,
            ``None`` — если разрешение политика не задаёт.
        """
        if permission in self.allow:
            return "granted"
        if permission in self.deny:
            return "denied"
        return None

    def settings(self) -> dict[Permission, PermissionSetting]:
        """Возвращает все состояния разрешений политики.

        Returns:
            Словарь «разрешение → состояние», отсортированный по имени.
        """
        result: dict[Permission, PermissionSetting] = {}
        for permission in sorted(self.allow | self.deny, key=lambda item: item.value):
            setting = self.setting_for(permission)
            if setting is not None:
                result[permission] = setting
        return result
