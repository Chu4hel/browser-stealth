"""Тесты автоопределения гео-данных прокси и синхронизации с AntidetectConfig (Issue #04)."""

from __future__ import annotations

from browser_stealth.antidetect.config import AntidetectConfig
from browser_stealth.proxy.geo import align_proxy_with_antidetect, infer_proxy_geo
from browser_stealth.proxy.models import ProxyConfig


def test_infer_proxy_geo_by_country_field() -> None:
    """Проверяет определение таймзоны и локали по явному полю country."""
    proxy = ProxyConfig(
        host="1.2.3.4",
        port=8080,
        country="DE",
    )
    geo = infer_proxy_geo(proxy)
    assert geo["country"] == "DE"
    assert geo["timezone"] == "Europe/Berlin"
    assert geo["locale"] == "de-DE"


def test_infer_proxy_geo_by_metadata() -> None:
    """Проверяет извлечение метаданных о геопозиции из словаря metadata."""
    proxy = ProxyConfig(
        host="5.6.7.8",
        port=1080,
        metadata={"country": "JP"},
    )
    geo = infer_proxy_geo(proxy)
    assert geo["country"] == "JP"
    assert geo["timezone"] == "Asia/Tokyo"
    assert geo["locale"] == "ja-JP"


def test_infer_proxy_geo_explicit_overrides() -> None:
    """Проверяет приоритет явных параметров таймзоны и локали над справочником страны."""
    proxy = ProxyConfig(
        host="9.10.11.12",
        port=3128,
        country="US",
        timezone="America/Los_Angeles",
        locale="en-CA",
    )
    geo = infer_proxy_geo(proxy)
    assert geo["timezone"] == "America/Los_Angeles"
    assert geo["locale"] == "en-CA"


def test_align_proxy_with_antidetect_updates_timezone_and_locale() -> None:
    """Проверяет выравнивание таймзоны и локали в AntidetectConfig."""
    proxy = ProxyConfig(
        host="45.145.57.203",
        port=11847,
        country="NL",
    )
    config = AntidetectConfig()
    assert config.timezone is None
    assert config.locale == "en-US"

    aligned = align_proxy_with_antidetect(proxy, config)
    assert aligned.timezone == "Europe/Amsterdam"
    assert aligned.locale == "nl-NL"


def test_proxy_to_antidetect_config_helper() -> None:
    """Проверяет вызов вспомогательного метода ProxyConfig.to_antidetect_config()."""
    proxy = ProxyConfig(
        host="185.190.140.1",
        port=8000,
        country="FR",
    )
    cfg = proxy.to_antidetect_config()
    assert cfg.timezone == "Europe/Paris"
    assert cfg.locale == "fr-FR"


def test_align_proxy_preserves_user_explicit_timezone() -> None:
    """Проверяет, что явно заданная пользователем таймзона в конфиге не перезаписывается."""
    proxy = ProxyConfig(host="1.1.1.1", port=80, country="RU")
    custom_cfg = AntidetectConfig(timezone="Asia/Vladivostok", locale="ru-RU")

    aligned = align_proxy_with_antidetect(proxy, custom_cfg)
    assert aligned.timezone == "Asia/Vladivostok"
    assert aligned.locale == "ru-RU"


def test_align_proxy_without_default_fallback_keeps_timezone_none() -> None:
    """При allow_default_fallback=False и неизвестной стране не подставляется America/New_York."""
    proxy = ProxyConfig(host="1.2.3.4", port=8080, country=None)
    cfg = AntidetectConfig(timezone=None, locale="en-US")

    aligned = align_proxy_with_antidetect(proxy, cfg, allow_default_fallback=False)
    assert aligned.timezone is None
    assert aligned.locale == "en-US"


def test_resolve_proxy_geo_online_caches_result(mocker) -> None:
    """Проверяет онлайн-определение GeoIP прокси и кэширование повторных вызовов."""
    import json
    from unittest.mock import MagicMock

    from browser_stealth.proxy.geo import (
        _GEOIP_PROVIDERS,
        _PROXY_GEO_CACHE,
        resolve_proxy_geo_online,
    )

    _PROXY_GEO_CACHE.clear()
    proxy = ProxyConfig(host="203.0.113.10", port=3071, country=None)

    fake_resp = MagicMock()
    fake_resp.read.return_value = json.dumps(
        {
            "success": True,
            "country_code": "JP",
            "timezone": {"id": "Asia/Tokyo"},
        }
    ).encode("utf-8")
    fake_ctx = MagicMock()
    fake_ctx.__enter__.return_value = fake_resp

    fake_opener = MagicMock()
    fake_opener.open.return_value = fake_ctx
    mocker.patch("browser_stealth.proxy.geo.urllib.request.build_opener", return_value=fake_opener)

    res1 = resolve_proxy_geo_online(proxy)
    assert res1 == {"country": "JP", "timezone": "Asia/Tokyo", "locale": "ja-JP"}
    assert fake_opener.open.call_count == len(_GEOIP_PROVIDERS)

    res2 = resolve_proxy_geo_online(proxy)
    assert res2 == res1
    assert fake_opener.open.call_count == len(_GEOIP_PROVIDERS)


def test_resolve_proxy_geo_online_majority_vote_across_providers(mocker) -> None:
    """Проверяет выбор страны большинством голосов при расхождении GeoIP-баз."""
    import json
    from unittest.mock import MagicMock

    from browser_stealth.proxy.geo import _PROXY_GEO_CACHE, resolve_proxy_geo_online

    _PROXY_GEO_CACHE.clear()
    proxy = ProxyConfig(host="82.26.78.236", port=8080, country=None)

    payloads = {
        "ipwho.is": {"success": True, "country_code": "US", "timezone": {"id": "America/New_York"}},
        "ipinfo.io": {"country": "US", "timezone": "America/New_York"},
        "get.geojs.io": {"country_code": "JP", "timezone": "Asia/Tokyo"},
        "free.freeipapi.com": {"countryCode": "JP"},
        "api.country.is": {"country": "US"},
    }

    def fake_open(req, timeout=3.0):
        url = req.full_url
        for host, body in payloads.items():
            if host in url:
                resp = MagicMock()
                resp.read.return_value = json.dumps(body).encode("utf-8")
                ctx = MagicMock()
                ctx.__enter__.return_value = resp
                return ctx
        raise TimeoutError("unexpected url")

    fake_opener = MagicMock()
    fake_opener.open.side_effect = fake_open
    mocker.patch("browser_stealth.proxy.geo.urllib.request.build_opener", return_value=fake_opener)

    res = resolve_proxy_geo_online(proxy)
    assert res == {"country": "US", "timezone": "America/New_York", "locale": "en-US"}


def test_resolve_proxy_geo_online_partial_failures_and_tie_priority(mocker) -> None:
    """Проверяет устойчивость к отказам провайдеров и приоритет при равенстве голосов."""
    import json
    from unittest.mock import MagicMock

    from browser_stealth.proxy.geo import _PROXY_GEO_CACHE, resolve_proxy_geo_online

    _PROXY_GEO_CACHE.clear()
    proxy = ProxyConfig(host="198.51.100.42", port=9000, country=None)

    def fake_open(req, timeout=3.0):
        url = req.full_url
        if "ipwho.is" in url:
            body = {"success": True, "country_code": "US", "timezone": {"id": "America/Chicago"}}
        elif "get.geojs.io" in url:
            body = {"country_code": "JP", "timezone": "Asia/Tokyo"}
        else:
            raise TimeoutError("provider timeout")

        resp = MagicMock()
        resp.read.return_value = json.dumps(body).encode("utf-8")
        ctx = MagicMock()
        ctx.__enter__.return_value = resp
        return ctx

    fake_opener = MagicMock()
    fake_opener.open.side_effect = fake_open
    mocker.patch("browser_stealth.proxy.geo.urllib.request.build_opener", return_value=fake_opener)

    res = resolve_proxy_geo_online(proxy)
    assert res == {"country": "US", "timezone": "America/Chicago", "locale": "en-US"}
