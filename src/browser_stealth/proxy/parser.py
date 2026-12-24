"""Парсер строковых представлений и параметров прокси."""

from collections.abc import Mapping
from typing import Literal, cast
from urllib.parse import unquote, urlsplit

from chutils.logger import register_secret_mask

from browser_stealth.proxy.models import ProxyConfig

ProxyProtocol = Literal["http", "https", "socks5", "socks4", "socks5h", "socks4a"]
_ALLOWED_PROTOCOLS: frozenset[str] = frozenset(
    {"http", "https", "socks5", "socks4", "socks5h", "socks4a"}
)


def _normalize_protocol(value: str) -> ProxyProtocol | None:
    """Возвращает допустимый протокол прокси в нижнем регистре.

    Args:
        value: Схема протокола из строки прокси.

    Returns:
        Нормализованный протокол или None, если схема не поддерживается.
    """
    normalized = value.lower()
    if normalized in _ALLOWED_PROTOCOLS:
        return cast(ProxyProtocol, normalized)
    return None


def _register_password_mask(password: str | None) -> None:
    if password:
        try:
            register_secret_mask(password)
        except Exception:
            pass


def parse_proxy(
    proxy: str | ProxyConfig | Mapping[str, object],
    default_protocol: ProxyProtocol = "http",
) -> ProxyConfig:
    """Парсит строку, словарь или существующий объект в экземпляр ProxyConfig.

    Поддерживает распространенные форматы:
    - URL: `http://user:pass@host:port`, `socks5://host:port`
    - Без схемы с @: `user:pass@host:port`
    - Колоночные: `host:port`, `host:port:user:pass`, `user:pass:host:port`

    Args:
        proxy: Строка прокси, словарь параметров или экземпляр ProxyConfig.
        default_protocol: Протокол по умолчанию, если схема не указана.

    Returns:
        Экземпляр ProxyConfig с валидированными полями.

    Raises:
        TypeError: Если передан неподдерживаемый тип данных.
        ValueError: Если строку прокси не удалось распознать или порт некорректен.
    """
    if isinstance(proxy, ProxyConfig):
        config = proxy.model_copy()
        _register_password_mask(config.password)
        return config

    if isinstance(proxy, Mapping):
        try:
            config = ProxyConfig.model_validate(proxy)
        except Exception:
            pass
        else:
            _register_password_mask(config.password)
            return config
        raise ValueError("Не удалось распознать формат прокси: некорректные параметры")

    if not isinstance(proxy, str):
        raise TypeError(
            f"Недопустимый тип для прокси: {type(proxy).__name__}, ожидается str, dict или ProxyConfig"
        )

    clean_str = proxy.strip().strip("'\"")
    if not clean_str:
        raise ValueError("Не удалось распознать формат прокси: пустая строка")

    protocol: str = default_protocol
    host: str = ""
    port: int = 0
    username: str | None = None
    password: str | None = None
    error: ValueError | None = None

    try:
        if "://" in clean_str:
            parsed = urlsplit(clean_str)
            if not parsed.scheme or not parsed.hostname or parsed.port is None:
                raise ValueError("Некорректный URL прокси")
            normalized_protocol = _normalize_protocol(parsed.scheme)
            if normalized_protocol is None:
                raise ValueError("Неподдерживаемый протокол прокси")
            protocol = normalized_protocol
            host = parsed.hostname
            port = parsed.port
            if parsed.username is not None:
                username = unquote(parsed.username)
            if parsed.password is not None:
                password = unquote(parsed.password)
        elif "@" in clean_str:
            auth_part, host_part = clean_str.rsplit("@", 1)
            if ":" in auth_part:
                u_part, p_part = auth_part.split(":", 1)
                username = unquote(u_part)
                password = unquote(p_part)
            else:
                username = unquote(auth_part)

            if ":" not in host_part:
                raise ValueError("Отсутствует порт в прокси")
            h_part, port_str = host_part.rsplit(":", 1)
            host = h_part.strip("[]")
            port = int(port_str)
        else:
            parts = clean_str.split(":")
            if len(parts) == 2:
                host = parts[0]
                port = int(parts[1])
            elif len(parts) == 4:
                if parts[1].isdigit():
                    host = parts[0]
                    port = int(parts[1])
                    username = unquote(parts[2])
                    password = unquote(parts[3])
                elif parts[3].isdigit():
                    username = unquote(parts[0])
                    password = unquote(parts[1])
                    host = parts[2]
                    port = int(parts[3])
                else:
                    raise ValueError("Не удалось распознать формат прокси")
            elif len(parts) == 3 and parts[1].isdigit():
                host = parts[0]
                port = int(parts[1])
                username = unquote(parts[2])
            else:
                raise ValueError("Не удалось распознать формат прокси")

        normalized_protocol = _normalize_protocol(protocol)
        if normalized_protocol is None:
            raise ValueError("Неподдерживаемый протокол прокси")
        config = ProxyConfig(
            protocol=normalized_protocol,
            host=host,
            port=port,
            username=username,
            password=password,
        )
    except Exception:
        error = ValueError(
            "Не удалось распознать формат прокси: проверьте схему, хост, порт и учетные данные"
        )

    if error is not None:
        raise error

    _register_password_mask(config.password)
    return config
