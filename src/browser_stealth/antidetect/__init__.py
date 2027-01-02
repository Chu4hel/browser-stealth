"""Подсистема антидетекта и маскировки браузерных сред."""

from __future__ import annotations

from .clipboard import (
    COPY_TO_SYSTEM_CLIPBOARD_JS,
    ENABLE_SYSTEM_COPY_MENU_JS,
    GET_COPIED_CLIPBOARD_JS,
    INSTALL_CLIPBOARD_HOOK_JS,
    SET_COPIED_CLIPBOARD_JS,
    apply_clipboard_isolation,
    copy_to_system_clipboard,
    enable_system_copy_menu,
    get_isolated_clipboard_text,
    set_isolated_clipboard_text,
)
from .config import AntidetectConfig
from .context_menu_extension import (
    NATIVE_COPY_MENU_ID,
    NATIVE_COPY_MENU_TITLE,
    get_context_menu_extension_dir,
    get_context_menu_launch_args,
)
from .core import (
    ANTIDETECT_JS_SCRIPT,
    _ensure_nodriver,
    _ensure_playwright,
    _ensure_selenium,
    apply_antidetect_nodriver,
    apply_antidetect_playwright,
    apply_antidetect_selenium,
    extract_clearance_cookies,
    get_browser_launch_args,
    get_client_hints,
)
from .flags import (
    UNSUPPORTED_CHROMIUM_FLAGS,
    FlagPolicy,
    UnsupportedFlag,
    UnsupportedFlagRule,
    find_unsupported_flags,
    raise_for_unsupported_flags,
    sanitize_browser_args,
)
from .plan import AntidetectApplyReport, AntidetectPlan, build_antidetect_plan
from .scripts import (
    DEFAULT_DEVICE_MEMORY,
    DEFAULT_HARDWARE_CONCURRENCY,
    DEFAULT_WEBGL_RENDERER,
    DEFAULT_WEBGL_VENDOR,
    _get_antidetect_js,
)

__all__ = [
    "ANTIDETECT_JS_SCRIPT",
    "COPY_TO_SYSTEM_CLIPBOARD_JS",
    "DEFAULT_DEVICE_MEMORY",
    "DEFAULT_HARDWARE_CONCURRENCY",
    "DEFAULT_WEBGL_RENDERER",
    "DEFAULT_WEBGL_VENDOR",
    "ENABLE_SYSTEM_COPY_MENU_JS",
    "GET_COPIED_CLIPBOARD_JS",
    "INSTALL_CLIPBOARD_HOOK_JS",
    "NATIVE_COPY_MENU_ID",
    "NATIVE_COPY_MENU_TITLE",
    "SET_COPIED_CLIPBOARD_JS",
    "UNSUPPORTED_CHROMIUM_FLAGS",
    "AntidetectApplyReport",
    "AntidetectConfig",
    "AntidetectPlan",
    "FlagPolicy",
    "UnsupportedFlag",
    "UnsupportedFlagRule",
    "_ensure_nodriver",
    "_ensure_playwright",
    "_ensure_selenium",
    "_get_antidetect_js",
    "apply_antidetect_nodriver",
    "apply_antidetect_playwright",
    "apply_antidetect_selenium",
    "apply_clipboard_isolation",
    "build_antidetect_plan",
    "copy_to_system_clipboard",
    "enable_system_copy_menu",
    "extract_clearance_cookies",
    "find_unsupported_flags",
    "get_browser_launch_args",
    "get_client_hints",
    "get_context_menu_extension_dir",
    "get_context_menu_launch_args",
    "get_isolated_clipboard_text",
    "raise_for_unsupported_flags",
    "sanitize_browser_args",
    "set_isolated_clipboard_text",
]
