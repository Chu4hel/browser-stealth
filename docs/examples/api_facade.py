"""Импорт наиболее распространённых имён через корневой фасад."""

from browser_stealth import (
    AntidetectConfig,
    BrowserProfile,
    InspectionError,
    ProfileManager,
    ProxyPool,
    apply_antidetect_playwright,
    launch_nodriver,
    parse_proxy,
)

print(AntidetectConfig.__name__, InspectionError.__name__)
print(BrowserProfile.__name__, ProfileManager.__name__, ProxyPool.__name__)
print(apply_antidetect_playwright.__name__, launch_nodriver.__name__)
print(parse_proxy("127.0.0.1:8080").host)
