"""Запуск nodriver с нативным C++ спуфингом через fingerprint-chromium."""

import asyncio

from browser_stealth import AntidetectConfig, launch_nodriver
from browser_stealth.fingerprint import (
    build_fingerprint_chromium_args,
    discover_fingerprint_chromium_executable,
    install_fingerprint_chromium,
)


async def main() -> None:
    exe_path = discover_fingerprint_chromium_executable() or install_fingerprint_chromium()
    fp_args = build_fingerprint_chromium_args(
        seed="account_42",
        platform="windows",
        hardware_concurrency=8,
        timezone="Europe/Berlin",
        locale="de-DE",
    )

    # Используем stealth_minimal=True, чтобы не дублировать JS-патчи поверх C++ спуфинга.
    config = AntidetectConfig.preset_stealth_nodriver(session_seed="account_42")
    async with launch_nodriver(
        config=config,
        browser_executable_path=exe_path,
        browser_args=fp_args,
        headless=False,
    ) as browser:
        page = await browser.get("https://example.com")
        print(await page.evaluate("document.title"))


asyncio.run(main())
