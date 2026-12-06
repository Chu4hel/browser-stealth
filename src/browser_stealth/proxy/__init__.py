"""Модуль управления прокси-серверами и аутентификацией."""

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .adapters import async_nodriver_proxy as async_nodriver_proxy
    from .adapters import get_nodriver_proxy_args as get_nodriver_proxy_args
    from .adapters import get_playwright_proxy as get_playwright_proxy
    from .adapters import get_selenium_proxy as get_selenium_proxy
    from .adapters import nodriver_proxy as nodriver_proxy
    from .cache import BoundedMemoryCacheBackend as BoundedMemoryCacheBackend
    from .cache import FileCacheBackend as FileCacheBackend
    from .extension import ChromeProxyExtension as ChromeProxyExtension
    from .geo import COUNTRY_GEO_MAP as COUNTRY_GEO_MAP
    from .geo import align_proxy_with_antidetect as align_proxy_with_antidetect
    from .geo import infer_proxy_geo as infer_proxy_geo
    from .geo import resolve_proxy_geo_online as resolve_proxy_geo_online
    from .models import ProxyConfig as ProxyConfig
    from .models import ProxyHealthResult as ProxyHealthResult
    from .parser import parse_proxy as parse_proxy
    from .pool import ProxyPool as ProxyPool
    from .pool import check_proxy as check_proxy
    from .pool import check_proxy_async as check_proxy_async
    from .resolver import ProxyCandidate as ProxyCandidate
    from .resolver import SmartProxyResolver as SmartProxyResolver
    from .storage import KeyringProxyStorage as KeyringProxyStorage
    from .storage import ProxySecretStorage as ProxySecretStorage
    from .tunnel import AsyncProxyTunnel as AsyncProxyTunnel
    from .tunnel import setup_browser_proxy as setup_browser_proxy

_LAZY_MAPPING = {
    "AsyncProxyTunnel": (".tunnel", "AsyncProxyTunnel"),
    "BoundedMemoryCacheBackend": (".cache", "BoundedMemoryCacheBackend"),
    "ChromeProxyExtension": (".extension", "ChromeProxyExtension"),
    "COUNTRY_GEO_MAP": (".geo", "COUNTRY_GEO_MAP"),
    "FileCacheBackend": (".cache", "FileCacheBackend"),
    "KeyringProxyStorage": (".storage", "KeyringProxyStorage"),
    "ProxyCandidate": (".resolver", "ProxyCandidate"),
    "ProxyConfig": (".models", "ProxyConfig"),
    "ProxyHealthResult": (".models", "ProxyHealthResult"),
    "ProxyPool": (".pool", "ProxyPool"),
    "ProxySecretStorage": (".storage", "ProxySecretStorage"),
    "SmartProxyResolver": (".resolver", "SmartProxyResolver"),
    "align_proxy_with_antidetect": (".geo", "align_proxy_with_antidetect"),
    "async_nodriver_proxy": (".adapters", "async_nodriver_proxy"),
    "check_proxy": (".pool", "check_proxy"),
    "check_proxy_async": (".pool", "check_proxy_async"),
    "get_nodriver_proxy_args": (".adapters", "get_nodriver_proxy_args"),
    "get_playwright_proxy": (".adapters", "get_playwright_proxy"),
    "get_selenium_proxy": (".adapters", "get_selenium_proxy"),
    "infer_proxy_geo": (".geo", "infer_proxy_geo"),
    "nodriver_proxy": (".adapters", "nodriver_proxy"),
    "parse_proxy": (".parser", "parse_proxy"),
    "resolve_proxy_geo_online": (".geo", "resolve_proxy_geo_online"),
    "setup_browser_proxy": (".tunnel", "setup_browser_proxy"),
}


def __getattr__(name: str) -> Any:
    if name in _LAZY_MAPPING:
        mod_path, attr_name = _LAZY_MAPPING[name]
        module = importlib.import_module(mod_path, __name__)
        return getattr(module, attr_name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(list(_LAZY_MAPPING.keys()) + ["__all__", "__doc__"])


__all__ = [
    "COUNTRY_GEO_MAP",
    "AsyncProxyTunnel",
    "BoundedMemoryCacheBackend",
    "ChromeProxyExtension",
    "FileCacheBackend",
    "KeyringProxyStorage",
    "ProxyCandidate",
    "ProxyConfig",
    "ProxyHealthResult",
    "ProxyPool",
    "ProxySecretStorage",
    "SmartProxyResolver",
    "align_proxy_with_antidetect",
    "async_nodriver_proxy",
    "check_proxy",
    "check_proxy_async",
    "get_nodriver_proxy_args",
    "get_playwright_proxy",
    "get_selenium_proxy",
    "infer_proxy_geo",
    "nodriver_proxy",
    "parse_proxy",
    "resolve_proxy_geo_online",
    "setup_browser_proxy",
]
