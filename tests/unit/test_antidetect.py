from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from browser_stealth.exceptions import OptionalDependencyError


@pytest.mark.parametrize(
    ("ensure_name", "dependency", "extra"),
    [
        ("_ensure_playwright", "playwright", "playwright"),
        ("_ensure_selenium", "selenium", "selenium"),
        ("_ensure_nodriver", "nodriver", "nodriver"),
    ],
)
def test_missing_browser_dependency_uses_package_extra(
    ensure_name: str,
    dependency: str,
    extra: str,
) -> None:
    """Подсказка отсутствующего браузерного пакета ведет на extra browser-stealth."""
    from browser_stealth.antidetect import core

    ensure = getattr(core, ensure_name)
    with (
        patch("browser_stealth.antidetect._deps.sys.modules", {}),
        patch("browser_stealth.antidetect._deps.importlib.util.find_spec", return_value=None),
        pytest.raises(OptionalDependencyError) as exc_info,
    ):
        ensure()

    expected_hint = f'pip install "browser-stealth[{extra}]"'
    assert exc_info.value.dependency == dependency
    assert exc_info.value.hint == f"Выполните {expected_hint}"
    assert expected_hint in str(exc_info.value)
    assert "chutils" not in str(exc_info.value)


# Создаем фиктивный playwright-контекст и selenium-драйвер для тестов
# Потребуется mock_ensure, чтобы исключить ошибки импорта библиотек
@patch("browser_stealth.antidetect._ensure_playwright")
@patch("browser_stealth.antidetect._ensure_selenium")
def test_antidetect_helpers(mock_ensure_sel: MagicMock, mock_ensure_pw: MagicMock) -> None:
    from browser_stealth.antidetect import (
        apply_antidetect_playwright,
        apply_antidetect_selenium,
        get_browser_launch_args,
    )

    # 1. Тестируем аргументы запуска
    args = get_browser_launch_args()
    assert isinstance(args, list)
    assert "--disable-blink-features=AutomationControlled" not in args
    assert "--no-first-run" in args

    # 2. Тестируем Playwright-интеграцию
    pw_context = MagicMock()
    pw_context.add_init_script = AsyncMock()

    import asyncio

    asyncio.run(apply_antidetect_playwright(pw_context))
    pw_context.add_init_script.assert_called_once()

    # Проверяем, что JS скрипт переопределяет webdriver
    script_source = pw_context.add_init_script.call_args[0][0]
    assert "navigator.webdriver" in script_source
    assert "getImageData" in script_source

    # 3. Тестируем Selenium-интеграцию (Chromium с поддержкой CDP)
    sel_driver = MagicMock()
    sel_driver.execute_cdp_cmd = MagicMock()

    apply_antidetect_selenium(sel_driver)
    sel_driver.execute_cdp_cmd.assert_called_once_with(
        "Page.addScriptToEvaluateOnNewDocument", {"source": script_source}
    )


@patch("browser_stealth.antidetect._ensure_playwright")
@patch("browser_stealth.antidetect._ensure_selenium")
def test_antidetect_custom_params(mock_ensure_sel: MagicMock, mock_ensure_pw: MagicMock) -> None:
    import asyncio

    from browser_stealth.antidetect import (
        apply_antidetect_playwright,
        apply_antidetect_selenium,
    )

    # Тестируем кастомные параметры для Playwright
    pw_context = MagicMock()
    pw_context.add_init_script = AsyncMock()

    asyncio.run(
        apply_antidetect_playwright(
            pw_context,
            webgl_vendor="AMD Inc.",
            webgl_renderer="Radeon RX 6800",
            hardware_concurrency=16,
            device_memory=32,
        )
    )
    pw_context.add_init_script.assert_called_once()
    script_source = pw_context.add_init_script.call_args[0][0]

    assert '"AMD Inc."' in script_source
    assert '"Radeon RX 6800"' in script_source
    assert "hardwareConcurrency" in script_source
    assert "16" in script_source
    assert "deviceMemory" in script_source
    assert "32" in script_source

    # Тестируем кастомные параметры для Selenium
    sel_driver = MagicMock()
    sel_driver.execute_cdp_cmd = MagicMock()

    apply_antidetect_selenium(
        sel_driver,
        webgl_vendor="Intel",
        webgl_renderer="Intel UHD Graphics",
        hardware_concurrency=4,
        device_memory=16,
    )
    sel_driver.execute_cdp_cmd.assert_called_once()
    sel_script = sel_driver.execute_cdp_cmd.call_args[0][1]["source"]

    assert '"Intel"' in sel_script
    assert '"Intel UHD Graphics"' in sel_script
    assert "4" in sel_script
    assert "16" in sel_script


@patch("browser_stealth.antidetect._ensure_nodriver")
def test_antidetect_nodriver(mock_ensure: MagicMock) -> None:
    import sys

    mock_page = MagicMock()
    mock_page.add_script_to_evaluate_on_new_document = MagicMock(return_value="mock_cdp_command")

    mock_cdp = MagicMock()
    mock_cdp.page = mock_page

    modules = {
        "nodriver": MagicMock(),
        "nodriver.cdp": mock_cdp,
        "nodriver.cdp.page": mock_page,
    }

    with patch.dict(sys.modules, modules):
        import asyncio

        from browser_stealth.antidetect import apply_antidetect_nodriver

        tab = MagicMock()
        tab.send = AsyncMock()
        tab.evaluate = AsyncMock()

        asyncio.run(
            apply_antidetect_nodriver(
                tab,
                webgl_vendor="NVIDIA Corporation",
                webgl_renderer="NVIDIA GeForce RTX 4090",
                hardware_concurrency=24,
                device_memory=64,
            )
        )

        # Проверяем, что CDP-метод вызван с правильным JS-кодом
        mock_page.add_script_to_evaluate_on_new_document.assert_called_once()
        js_code = mock_page.add_script_to_evaluate_on_new_document.call_args[1]["source"]
        assert '"NVIDIA Corporation"' in js_code
        assert '"NVIDIA GeForce RTX 4090"' in js_code
        assert "24" in js_code
        assert "64" in js_code

        # Проверяем, что команда отправлена вкладке для новых документов
        send_calls = [c[0][0] for c in tab.send.call_args_list]
        assert "mock_cdp_command" in send_calls

        # Проверяем мгновенную инъекцию на текущую страницу через evaluate
        tab.evaluate.assert_called_once_with(js_code)


def test_antidetect_js_tampering_protection() -> None:
    from browser_stealth.antidetect import _get_antidetect_js

    js = _get_antidetect_js("Custom Vendor", "Custom Renderer", 8, 16)

    # 1. Проверка маскировки [native code] для Function.prototype.toString
    assert "[native code]" in js
    assert "makeNative" in js or "toString" in js

    # 2. Проверка одновременного патчинга WebGL1 и WebGL2
    assert "WebGLRenderingContext" in js
    assert "WebGL2RenderingContext" in js
    assert "37445" in js  # UNMASKED_VENDOR_WEBGL
    assert "37446" in js  # UNMASKED_RENDERER_WEBGL
    assert '"Custom Vendor"' in js
    assert '"Custom Renderer"' in js

    # 3. Проверка синхронизации Permissions API и Notification
    assert "permissions.query" in js
    assert "Notification.permission" in js

    # 4. Проверка корректного удаления / маскировки navigator.webdriver
    assert "webdriver" in js
    assert "Navigator.prototype" in js or "Object.getPrototypeOf(navigator)" in js


@patch("browser_stealth.antidetect._ensure_nodriver")
def test_antidetect_nodriver_stealth_minimal(mock_ensure: MagicMock) -> None:
    import asyncio
    import sys

    mock_page = MagicMock()
    mock_page.add_script_to_evaluate_on_new_document = MagicMock(return_value="mock_cdp_command")

    mock_cdp = MagicMock()
    mock_cdp.page = mock_page

    modules = {
        "nodriver": MagicMock(),
        "nodriver.cdp": mock_cdp,
        "nodriver.cdp.page": mock_page,
    }

    with patch.dict(sys.modules, modules):
        from browser_stealth.antidetect import apply_antidetect_nodriver

        tab = MagicMock()
        tab.send = AsyncMock()

        asyncio.run(apply_antidetect_nodriver(tab, stealth_minimal=True))

        mock_page.add_script_to_evaluate_on_new_document.assert_called_once()
        js_code = mock_page.add_script_to_evaluate_on_new_document.call_args[1]["source"]

        # В минимальном режиме не шумится Canvas/Audio, но WebGL из профиля подменяется всегда
        assert "isMinimal = true" in js_code
        assert "37445" in js_code
        assert "37446" in js_code
        assert "webdriver" in js_code
        assert "permissions.query" in js_code


def test_antidetect_canvas_to_data_url_noise() -> None:
    from browser_stealth.antidetect import _get_antidetect_js

    js = _get_antidetect_js("Custom Vendor", "Custom Renderer", 8, 16, stealth_minimal=False)

    assert "isMinimal = false" in js
    assert "HTMLCanvasElement.prototype.toDataURL" in js
    assert "HTMLCanvasElement.prototype.toBlob" in js
    assert "getImageData" in js

    js_min = _get_antidetect_js("Custom Vendor", "Custom Renderer", 8, 16, stealth_minimal=True)
    assert "isMinimal = true" in js_min
    assert '"Custom Renderer"' in js_min


def test_browser_launch_args_enhanced() -> None:
    from browser_stealth.antidetect import get_browser_launch_args

    args = get_browser_launch_args()
    assert "--disable-blink-features=AutomationControlled" not in args
    assert "--no-first-run" in args
    assert "--no-default-browser-check" in args
    assert "--password-store=basic" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--enforce-webrtc-ip-permission-check" in args


@patch("browser_stealth.antidetect._ensure_nodriver")
def test_antidetect_nodriver_device_metrics_override(mock_ensure: MagicMock) -> None:
    """Проверяет отправку emulation.set_device_metrics_override при наличии screen_width/screen_height."""
    import asyncio
    import sys

    from browser_stealth.antidetect.config import AntidetectConfig

    mock_page = MagicMock()
    mock_page.add_script_to_evaluate_on_new_document = MagicMock(return_value="mock_page_cmd")

    mock_emulation = MagicMock()
    mock_emulation.set_device_metrics_override = MagicMock(return_value="mock_metrics_cmd")
    mock_emulation.set_user_agent_override = MagicMock(return_value="mock_ua_cmd")

    mock_cdp = MagicMock()
    mock_cdp.page = mock_page
    mock_cdp.emulation = mock_emulation

    modules = {
        "nodriver": MagicMock(),
        "nodriver.cdp": mock_cdp,
        "nodriver.cdp.page": mock_page,
        "nodriver.cdp.emulation": mock_emulation,
    }

    with patch.dict(sys.modules, modules):
        from browser_stealth.antidetect import apply_antidetect_nodriver

        tab = MagicMock()
        tab.send = AsyncMock()
        tab.evaluate = AsyncMock()

        config = AntidetectConfig(
            screen_width=1920,
            screen_height=1080,
            device_pixel_ratio=1.25,
            user_agent="CustomTestUA/1.0",
        )

        asyncio.run(apply_antidetect_nodriver(tab, config=config))

        mock_emulation.set_device_metrics_override.assert_called_once_with(
            width=1920,
            height=1080,
            device_scale_factor=1.25,
            mobile=False,
        )
        mock_emulation.set_user_agent_override.assert_called_once()
        ua_kwargs = mock_emulation.set_user_agent_override.call_args.kwargs
        assert ua_kwargs["user_agent"] == "CustomTestUA/1.0"
        assert ua_kwargs["platform"] == "Win32"
        assert ua_kwargs["user_agent_metadata"] is not None
        tab.send.assert_any_call("mock_metrics_cmd")
        tab.send.assert_any_call("mock_ua_cmd")
        tab.send.assert_any_call("mock_page_cmd")


def test_antidetect_selenium_device_metrics_override() -> None:
    """Проверяет отправку Emulation.setDeviceMetricsOverride в Selenium CDP."""
    from browser_stealth.antidetect import apply_antidetect_selenium
    from browser_stealth.antidetect.config import AntidetectConfig

    driver = MagicMock()
    driver.execute_cdp_cmd = MagicMock()

    config = AntidetectConfig(
        screen_width=1440,
        screen_height=900,
        device_pixel_ratio=2.0,
        user_agent="SeleniumUA/2.0",
    )

    apply_antidetect_selenium(driver, config=config)

    driver.execute_cdp_cmd.assert_any_call(
        "Emulation.setDeviceMetricsOverride",
        {
            "width": 1440,
            "height": 900,
            "deviceScaleFactor": 2.0,
            "mobile": False,
        },
    )
    ua_calls = [
        call.args[1]
        for call in driver.execute_cdp_cmd.call_args_list
        if call.args and call.args[0] == "Emulation.setUserAgentOverride"
    ]
    assert len(ua_calls) == 1
    assert ua_calls[0]["userAgent"] == "SeleniumUA/2.0"
    assert ua_calls[0]["platform"] == "Win32"
    assert isinstance(ua_calls[0].get("userAgentMetadata"), dict)


def test_antidetect_media_devices_emulation() -> None:
    """Проверяет эмуляцию navigator.mediaDevices.enumerateDevices в сгенерированном JS."""
    from browser_stealth.antidetect.scripts import _get_antidetect_js

    # 1. По умолчанию (когда media_devices не заданы явно) подставляются дефолтные аудиоустройства
    js_default = _get_antidetect_js()
    assert "navigator.mediaDevices" in js_default
    assert "enumerateDevices" in js_default
    assert "audioinput" in js_default
    assert "audiooutput" in js_default
    assert "Realtek Audio" in js_default

    # 2. Кастомный список устройств
    custom_devices = [
        {
            "deviceId": "mic_123",
            "kind": "audioinput",
            "label": "HyperX QuadCast",
            "groupId": "group_hyperx",
        },
        {
            "deviceId": "cam_456",
            "kind": "videoinput",
            "label": "Logitech Brio",
            "groupId": "group_logi",
        },
    ]
    js_custom = _get_antidetect_js(media_devices=custom_devices)
    assert "HyperX QuadCast" in js_custom
    assert "Logitech Brio" in js_custom
    assert "mic_123" in js_custom


def test_fingerprint_profile_media_devices_to_antidetect_config() -> None:
    """Проверяет проброс media_devices из FingerprintProfile в AntidetectConfig."""
    from browser_stealth.fingerprint.models import FingerprintProfile, MediaDeviceItem

    profile = FingerprintProfile(
        media_devices=[
            MediaDeviceItem(
                kind="audioinput",
                label="Studio Mic",
                device_id="id_mic",
                group_id="grp_1",
            ),
            MediaDeviceItem(
                kind="audiooutput",
                label="Studio Headphones",
                device_id="id_out",
                group_id="grp_1",
            ),
        ]
    )

    cfg = profile.to_antidetect_config()
    assert cfg.media_devices is not None
    assert len(cfg.media_devices) == 2
    assert cfg.media_devices[0]["label"] == "Studio Mic"
    assert cfg.media_devices[1]["label"] == "Studio Headphones"

    init_script = cfg.get_init_script()
    assert "Studio Mic" in init_script
    assert "Studio Headphones" in init_script
