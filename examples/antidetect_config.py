"""Декларативная конфигурация антидетекта без запуска браузера."""

from browser_stealth import AntidetectConfig

config = AntidetectConfig(
    stealth_minimal=False,
    hardware_concurrency=12,
    device_memory=16,
    session_seed="account-42",
    webgl_vendor="Google Inc. (NVIDIA)",
    webgl_renderer="ANGLE (NVIDIA, GeForce RTX 4080 Direct3D11)",
    screen_width=1920,
    screen_height=1080,
    screen_avail_width=1920,
    screen_avail_height=1040,
    device_pixel_ratio=1.0,
    locale="ru-RU",
    timezone="Europe/Moscow",
    is_mobile=False,
    has_touch=False,
)

print(config.screen_width, config.screen_height, config.locale, config.timezone)
