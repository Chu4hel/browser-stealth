"""Модуль выравнивания географических параметров, часовых поясов и локалей прокси."""

from __future__ import annotations

import json
import time
import urllib.request
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from browser_stealth.logging import get_logger

if TYPE_CHECKING:
    from browser_stealth.antidetect.config import AntidetectConfig
    from browser_stealth.proxy.models import ProxyConfig

logger = get_logger(__name__)

_PROXY_GEO_CACHE: dict[tuple[str, int, str | None], tuple[float, dict[str, str | None]]] = {}

COUNTRY_GEO_MAP: dict[str, dict[str, Any]] = {
    "US": {"timezone": "America/New_York", "locale": "en-US", "languages": ["en-US", "en"]},
    "GB": {"timezone": "Europe/London", "locale": "en-GB", "languages": ["en-GB", "en"]},
    "DE": {"timezone": "Europe/Berlin", "locale": "de-DE", "languages": ["de-DE", "de", "en"]},
    "FR": {"timezone": "Europe/Paris", "locale": "fr-FR", "languages": ["fr-FR", "fr", "en"]},
    "NL": {"timezone": "Europe/Amsterdam", "locale": "nl-NL", "languages": ["nl-NL", "nl", "en"]},
    "RU": {"timezone": "Europe/Moscow", "locale": "ru-RU", "languages": ["ru-RU", "ru", "en"]},
    "JP": {"timezone": "Asia/Tokyo", "locale": "ja-JP", "languages": ["ja-JP", "ja", "en"]},
    "CN": {"timezone": "Asia/Shanghai", "locale": "zh-CN", "languages": ["zh-CN", "zh", "en"]},
    "SG": {"timezone": "Asia/Singapore", "locale": "en-SG", "languages": ["en-SG", "en"]},
    "CA": {"timezone": "America/Toronto", "locale": "en-CA", "languages": ["en-CA", "en"]},
    "AU": {"timezone": "Australia/Sydney", "locale": "en-AU", "languages": ["en-AU", "en"]},
    "UA": {"timezone": "Europe/Kyiv", "locale": "uk-UA", "languages": ["uk-UA", "uk", "en"]},
    "PL": {"timezone": "Europe/Warsaw", "locale": "pl-PL", "languages": ["pl-PL", "pl", "en"]},
    "TR": {"timezone": "Europe/Istanbul", "locale": "tr-TR", "languages": ["tr-TR", "tr", "en"]},
    "BR": {"timezone": "America/Sao_Paulo", "locale": "pt-BR", "languages": ["pt-BR", "pt", "en"]},
    "IN": {"timezone": "Asia/Kolkata", "locale": "en-IN", "languages": ["en-IN", "en"]},
    "ES": {"timezone": "Europe/Madrid", "locale": "es-ES", "languages": ["es-ES", "es", "en"]},
    "IT": {"timezone": "Europe/Rome", "locale": "it-IT", "languages": ["it-IT", "it", "en"]},
    "CH": {"timezone": "Europe/Zurich", "locale": "de-CH", "languages": ["de-CH", "de", "en"]},
    "SE": {"timezone": "Europe/Stockholm", "locale": "sv-SE", "languages": ["sv-SE", "sv", "en"]},
}
"""Справочник сопоставления ISO-кодов стран с IANA-часовыми поясами и локалями."""


def infer_proxy_geo(
    proxy: ProxyConfig,
    *,
    allow_default_fallback: bool = True,
) -> dict[str, str | None]:
    """Определяет страну, часовой пояс и локаль прокси-сервера.

    Args:
        proxy: Экземпляр ProxyConfig.
        allow_default_fallback: Если True, при отсутствии страны используется fallback 'US'.

    Returns:
        Словарь с ключами 'country', 'timezone', 'locale'.
    """
    raw_country = (
        proxy.country or proxy.metadata.get("country") or proxy.metadata.get("country_code")
    )
    if not raw_country and not allow_default_fallback:
        explicit_tz = (
            proxy.timezone or proxy.metadata.get("timezone") or proxy.metadata.get("time_zone")
        )
        explicit_loc = proxy.locale or proxy.metadata.get("locale")
        return {
            "country": None,
            "timezone": str(explicit_tz) if explicit_tz else None,
            "locale": str(explicit_loc) if explicit_loc else None,
        }

    country = (raw_country or "US").upper()

    geo_data = COUNTRY_GEO_MAP.get(country, COUNTRY_GEO_MAP["US"])

    timezone = (
        proxy.timezone
        or proxy.metadata.get("timezone")
        or proxy.metadata.get("time_zone")
        or geo_data["timezone"]
    )

    locale = proxy.locale or proxy.metadata.get("locale") or geo_data["locale"]

    return {
        "country": country,
        "timezone": timezone,
        "locale": locale,
    }


def align_proxy_with_antidetect(
    proxy: ProxyConfig,
    config: AntidetectConfig,
    *,
    allow_default_fallback: bool = True,
) -> AntidetectConfig:
    """Выравнивает параметры часового пояса и локали AntidetectConfig в соответствии с прокси.

    Args:
        proxy: Конфигурация используемого прокси.
        config: Целевая конфигурация антидетекта.
        allow_default_fallback: Если False, при неизвестной стране прокси таймзона/локаль
            не переопределяются дефолтом 'US'.

    Returns:
        Сконфигурированный экземпляр AntidetectConfig с непротиворечивыми таймзоной и локалью.
    """
    geo = infer_proxy_geo(proxy, allow_default_fallback=allow_default_fallback)

    # Устанавливаем таймзону прокси, если в конфигурации она не была задана явно
    if geo["timezone"] and not config.timezone:
        config.timezone = geo["timezone"]

    # Синхронизируем локаль, если она оставалась дефолтной или не была изменена пользователем
    if geo["locale"] and config.locale == "en-US" and geo["locale"] != "en-US":
        config.locale = geo["locale"]

    return config


@dataclass(frozen=True, slots=True)
class _GeoIPProvider:
    """Описание онлайн-провайдера GeoIP и функции разбора его ответа."""

    name: str
    url: str
    parser: Callable[[dict[str, Any]], tuple[str | None, str | None]]


def _normalize_country_code(raw: Any) -> str | None:
    """Нормализует ISO-код страны (2 буквы в верхнем регистре)."""
    if not isinstance(raw, str):
        return None
    code = raw.strip().upper()
    return code if len(code) == 2 and code.isalpha() else None


def _normalize_timezone(raw: Any) -> str | None:
    """Нормализует IANA-идентификатор часового пояса."""
    if not isinstance(raw, str):
        return None
    tz = raw.strip()
    return tz or None


def _parse_ipwho_is(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    if payload.get("success") is not True:
        return None, None
    tz_raw = payload.get("timezone")
    tz_id = tz_raw.get("id") if isinstance(tz_raw, dict) else tz_raw
    return _normalize_country_code(payload.get("country_code")), _normalize_timezone(tz_id)


def _parse_ipinfo_io(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    return _normalize_country_code(payload.get("country")), _normalize_timezone(
        payload.get("timezone")
    )


def _parse_geojs_io(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    return _normalize_country_code(payload.get("country_code")), _normalize_timezone(
        payload.get("timezone")
    )


def _parse_freeipapi_com(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    return _normalize_country_code(payload.get("countryCode")), None


def _parse_country_is(payload: dict[str, Any]) -> tuple[str | None, str | None]:
    return _normalize_country_code(payload.get("country")), None


_GEOIP_PROVIDERS: tuple[_GeoIPProvider, ...] = (
    _GeoIPProvider("ipwho.is", "https://ipwho.is/", _parse_ipwho_is),
    _GeoIPProvider("ipinfo.io", "https://ipinfo.io/json", _parse_ipinfo_io),
    _GeoIPProvider("geojs.io", "https://get.geojs.io/v1/ip/geo.json", _parse_geojs_io),
    _GeoIPProvider("freeipapi.com", "https://free.freeipapi.com/api/json", _parse_freeipapi_com),
    _GeoIPProvider("country.is", "https://api.country.is/", _parse_country_is),
)


def _query_geoip_provider(
    opener: urllib.request.OpenerDirector,
    provider: _GeoIPProvider,
    timeout: float,
) -> tuple[str, str | None, str | None]:
    """Опрашивает один GeoIP-провайдер через переданный opener."""
    try:
        req = urllib.request.Request(
            provider.url,
            headers={"User-Agent": "browser-stealth-geo/1.0"},
        )
        with opener.open(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if isinstance(payload, dict):
            cc, tz = provider.parser(payload)
            return provider.name, cc, tz
    except Exception as exc:
        logger.debug("GeoIP-провайдер %s не ответил: %s", provider.name, exc)
    return provider.name, None, None


def _aggregate_geoip_results(
    responses: Sequence[tuple[str, str | None, str | None]],
) -> tuple[str | None, str | None]:
    """Выбирает страну большинством голосов провайдеров (при ничьей — по приоритету)."""
    votes = Counter(cc for _, cc, _ in responses if cc)
    if not votes:
        return None, None
    best_country = max(votes, key=lambda cc: votes[cc])
    best_tz = next(
        (tz for _, cc, tz in responses if cc == best_country and tz),
        None,
    )
    return best_country, best_tz


def resolve_proxy_geo_online(
    proxy: ProxyConfig,
    *,
    timeout: float = 3.0,
    cache_ttl: float = 3600.0,
) -> dict[str, str | None]:
    """Определяет страну, часовой пояс и локаль прокси с онлайн-GeoIP и кэшированием.

    Опрашивает параллельно несколько GeoIP-провайдеров и выбирает страну большинством
    голосов (при равенстве — по приоритету провайдера). Если страна и таймзона уже
    заданы в метаданных прокси, сетевые запросы не выполняются.

    Args:
        proxy: Конфигурация прокси.
        timeout: Таймаут каждого GeoIP-запроса в секундах.
        cache_ttl: Время жизни записи в кэше (сек).

    Returns:
        Словарь с ключами ``country``, ``timezone``, ``locale``.
    """
    offline = infer_proxy_geo(proxy, allow_default_fallback=False)
    if offline["timezone"] and offline["locale"]:
        return offline

    cache_key = (proxy.host, int(proxy.port), proxy.username)
    now = time.monotonic()
    cached = _PROXY_GEO_CACHE.get(cache_key)
    if cached and (now - cached[0]) < cache_ttl:
        return dict(cached[1])

    proxy_url = proxy.url if hasattr(proxy, "url") else None
    if not proxy_url:
        auth = f"{proxy.username}:{proxy.password}@" if proxy.username and proxy.password else ""
        scheme = getattr(proxy, "scheme", None) or getattr(proxy, "protocol", "http")
        proxy_url = f"{scheme}://{auth}{proxy.host}:{proxy.port}"

    result = dict(offline)
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
        with ThreadPoolExecutor(max_workers=len(_GEOIP_PROVIDERS)) as pool:
            responses = list(
                pool.map(
                    lambda p: _query_geoip_provider(opener, p, timeout),
                    _GEOIP_PROVIDERS,
                )
            )
        cc, tz = _aggregate_geoip_results(responses)
        if cc:
            geo_data = COUNTRY_GEO_MAP.get(cc, {})
            result["country"] = result["country"] or cc
            result["timezone"] = result["timezone"] or tz or geo_data.get("timezone")
            result["locale"] = result["locale"] or geo_data.get("locale")
            _PROXY_GEO_CACHE[cache_key] = (now, dict(result))
            logger.debug(
                "Онлайн GeoIP для прокси %s:%s -> %s (ответы: %s)",
                proxy.host,
                proxy.port,
                result,
                [(name, c) for name, c, _ in responses if c],
            )
    except Exception as exc:
        logger.debug("Онлайн GeoIP для прокси %s:%s не удался: %s", proxy.host, proxy.port, exc)

    return result
