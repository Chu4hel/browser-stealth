# chutils: ignore[CodeDecompositionRule]
"""Pydantic-модели профиля цифрового отпечатка (Fingerprint Profile)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from browser_stealth.fs import atomic_write, ensure_dir

from ._chrome_versions import DEFAULT_CHROME_VERSION

if TYPE_CHECKING:
    from browser_stealth.antidetect.config import AntidetectConfig


class WebGLFingerprint(BaseModel):
    """Параметры графического стека WebGL."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    vendor: str = Field(
        default="Google Inc. (NVIDIA)",
        description="Вендор WebGL (UNMASKED_VENDOR_WEBGL).",
    )
    renderer: str = Field(
        default="ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Direct3D11 vs_5_0 ps_5_0, D3D11-31.0.15.5186)",
        description="Строка рендерера WebGL (UNMASKED_RENDERER_WEBGL).",
    )


class ScreenFingerprint(BaseModel):
    """Геометрия и характеристики дисплея."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    width: int = Field(default=1920, description="Полная ширина экрана в пикселях.")
    height: int = Field(default=1080, description="Полная высота экрана в пикселях.")
    avail_width: int = Field(
        default=1920, description="Доступная ширина экрана за вычетом панели задач."
    )
    avail_height: int = Field(
        default=1040, description="Доступная высота экрана за вычетом панели задач."
    )
    avail_top: int = Field(
        default=0, description="Отступ доступной области экрана сверху (меню/панель задач)."
    )
    avail_left: int = Field(
        default=0, description="Отступ доступной области экрана слева (панель/док)."
    )
    device_pixel_ratio: float = Field(
        default=1.0, description="Масштабирование дисплея (window.devicePixelRatio)."
    )
    color_depth: int = Field(default=24, description="Глубина цвета дисплея (screen.colorDepth).")


class HardwareFingerprint(BaseModel):
    """Аппаратные ресурсы процессора и оперативной памяти."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    concurrency: int = Field(
        default=8,
        ge=1,
        le=128,
        description="Количество логических ядер процессора (navigator.hardwareConcurrency).",
    )
    memory_gb: int = Field(
        default=16,
        ge=1,
        le=128,
        description="Объем оперативной памяти устройства в ГБ (navigator.deviceMemory).",
    )


class AudioFingerprint(BaseModel):
    """Параметры аудиоподсистемы и микрошум дискретизации ЦАП."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    channel_count: int = Field(default=2, description="Количество аудиоканалов (стерео).")
    sample_rate: int = Field(default=44100, description="Частота дискретизации аудио (Гц).")
    noise_factor: float = Field(
        default=1e-7,
        description="Детерминированный субпиксельный аналоговый шум порядка 10^-7.",
    )


class MediaDeviceItem(BaseModel):
    """Элемент списка медиа-устройств (микрофон, динамики, камера)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    kind: str = Field(description="Тип устройства: 'audioinput', 'audiooutput' или 'videoinput'.")
    label: str = Field(description="Человекочитаемое имя устройства.")
    device_id: str = Field(description="Уникальный идентификатор устройства.")
    group_id: str = Field(description="Идентификатор группы устройства.")


class FingerprintProfile(BaseModel):
    """Полный синтезированный профиль цифровой личности браузера."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    seed: str | int | None = Field(
        default=None,
        description="Исходный сид сессии для детерминированной генерации.",
    )
    os: str = Field(default="windows", description="Целевая операционная система.")
    browser: str = Field(default="chrome", description="Эмулируемый браузер.")
    locale: str = Field(default="en-US", description="Локаль операционной системы.")
    user_agent: str = Field(
        default=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            f"(KHTML, like Gecko) Chrome/{DEFAULT_CHROME_VERSION} Safari/537.36"
        ),
        description="Строка User-Agent.",
    )
    webgl: WebGLFingerprint = Field(
        default_factory=WebGLFingerprint, description="Отпечаток WebGL."
    )
    screen: ScreenFingerprint = Field(
        default_factory=ScreenFingerprint, description="Отпечаток экрана."
    )
    hardware: HardwareFingerprint = Field(
        default_factory=HardwareFingerprint, description="Отпечаток процессора и RAM."
    )
    audio: AudioFingerprint = Field(
        default_factory=AudioFingerprint, description="Отпечаток аудио."
    )
    media_devices: list[MediaDeviceItem] = Field(
        default_factory=list, description="Список эмулируемых медиаустройств."
    )
    fonts: list[str] = Field(
        default_factory=list, description="Список системных шрифтов, согласованный с ОС профиля."
    )
    client_hints: dict[str, Any] = Field(
        default_factory=dict, description="Словарь согласованных Client Hints."
    )
    source: str = Field(
        default="procedural",
        description="Источник генерации: 'procedural', 'browserforge' или 'fpgen'.",
    )

    @model_validator(mode="after")
    def validate_os_gpu_consistency(self) -> FingerprintProfile:
        """Проверяет непротиворечивость операционной системы и рендерера WebGL/Client Hints.

        Returns:
            Проверенный экземпляр профиля (self).

        Raises:
            ValueError: Если ОС, рендерер или Client Hints противоречат друг другу.
        """
        os_lower = self.os.lower()
        renderer = self.webgl.renderer if self.webgl else ""
        platform_ch = (self.client_hints or {}).get("platform", "")

        if os_lower in ("macos", "darwin", "mac"):
            if "Direct3D" in renderer or "D3D" in renderer:
                raise ValueError(
                    f"Неконсистентный профиль: на платформе macOS рендерер WebGL не может использовать Direct3D ({renderer})."
                )
            if platform_ch and platform_ch != "macOS":
                raise ValueError(
                    f"Неконсистентный профиль: для ОС {self.os} ожидается platform 'macOS' в client_hints, получено '{platform_ch}'."
                )
        elif os_lower in ("linux",):
            if "Direct3D" in renderer or "D3D" in renderer:
                raise ValueError(
                    f"Неконсистентный профиль: на платформе Linux рендерер WebGL не может использовать Direct3D ({renderer})."
                )
            if platform_ch and platform_ch != "Linux":
                raise ValueError(
                    f"Неконсистентный профиль: для ОС {self.os} ожидается platform 'Linux' в client_hints, получено '{platform_ch}'."
                )
        elif os_lower in ("windows", "win") and platform_ch and platform_ch != "Windows":
            raise ValueError(
                f"Неконсистентный профиль: для ОС {self.os} ожидается platform 'Windows' в client_hints, получено '{platform_ch}'."
            )

        self._validate_fonts_consistency(os_lower)
        return self

    def _validate_fonts_consistency(self, os_lower: str) -> None:
        """Проверяет, что системные шрифты профиля соответствуют заявленной ОС.

        Args:
            os_lower: Операционная система профиля в нижнем регистре.

        Raises:
            ValueError: Если список шрифтов содержит шрифты чужой платформы.
        """
        if not self.fonts:
            return

        from .database import LINUX_ONLY_FONTS, MACOS_ONLY_FONTS, WINDOWS_ONLY_FONTS

        if os_lower in ("macos", "darwin", "mac"):
            foreign = WINDOWS_ONLY_FONTS | LINUX_ONLY_FONTS
        elif os_lower in ("linux",):
            foreign = WINDOWS_ONLY_FONTS | MACOS_ONLY_FONTS
        elif os_lower in ("windows", "win"):
            foreign = MACOS_ONLY_FONTS | LINUX_ONLY_FONTS
        else:
            return

        incompatible = sorted({font for font in self.fonts if font in foreign})
        if incompatible:
            raise ValueError(
                f"Неконсистентный профиль: для ОС {self.os} список шрифтов содержит "
                f"шрифты чужой платформы: {', '.join(incompatible)}."
            )

    def to_antidetect_config(self, stealth_minimal: bool = True) -> AntidetectConfig:
        """Конвертирует профиль в AntidetectConfig для браузерных движков.

        Args:
            stealth_minimal: Если True, не накладывать синтетический шум на Canvas
                и AudioContext. WebGL vendor/renderer из профиля подменяются всегда.

        Returns:
            Экземпляр AntidetectConfig с параметрами профиля.
        """
        from browser_stealth.antidetect.config import AntidetectConfig

        seed_val = self.seed if self.seed is not None else 1337

        return AntidetectConfig(
            webgl_vendor=self.webgl.vendor,
            webgl_renderer=self.webgl.renderer,
            hardware_concurrency=self.hardware.concurrency,
            device_memory=self.hardware.memory_gb,
            stealth_minimal=stealth_minimal,
            session_seed=seed_val,
            client_hints=self.client_hints,
            user_agent=self.user_agent,
            screen_width=self.screen.width,
            screen_height=self.screen.height,
            screen_avail_width=self.screen.avail_width,
            screen_avail_height=self.screen.avail_height,
            screen_avail_top=self.screen.avail_top,
            screen_avail_left=self.screen.avail_left,
            device_pixel_ratio=self.screen.device_pixel_ratio,
            color_depth=self.screen.color_depth,
            media_devices=[d.model_dump() for d in self.media_devices]
            if self.media_devices
            else None,
            locale=self.locale,
        )

    def to_dict(self) -> dict[str, Any]:
        """Возвращает профиль в виде словаря.

        Returns:
            Словарь со всеми полями профиля.
        """
        return self.model_dump()

    def to_json(self, indent: int = 2) -> str:
        """Сериализует профиль в строку JSON.

        Args:
            indent: Размер отступа для форматирования.

        Returns:
            Строка профиля в формате JSON.
        """
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def save_to_file(self, path: str | Path) -> None:
        """Сохраняет профиль в JSON файл на диске.

        Args:
            path: Путь к целевому файлу.
        """
        target = Path(path)
        ensure_dir(target.parent)
        atomic_write(target, self.to_json(), encoding="utf-8")

    @classmethod
    def from_file(cls, path: str | Path) -> FingerprintProfile:
        """Загружает профиль из сохраненного JSON файла.

        Args:
            path: Путь к файлу профиля.

        Returns:
            Восстановленный экземпляр FingerprintProfile.
        """
        target = Path(path)
        data = json.loads(target.read_text(encoding="utf-8"))
        return cls.model_validate(data)

    async def apply_to_tab(self, tab: Any) -> None:
        """Применяет параметры отпечатка к вкладке nodriver Tab.

        Args:
            tab: Вкладка nodriver (Tab).
        """
        config = self.to_antidetect_config()
        await config.apply_to_nodriver(tab)

    async def apply_to_page(self, page: Any) -> None:
        """Применяет параметры отпечатка к странице Playwright Page.

        Args:
            page: Страница Playwright (Page).
        """
        config = self.to_antidetect_config()
        await config.apply_to_playwright(page)
