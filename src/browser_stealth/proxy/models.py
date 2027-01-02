"""Модели данных конфигурации прокси-серверов."""

from __future__ import annotations

import base64
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, Field, field_serializer


def _bracketed_host(host: str) -> str:
    """Оборачивает IPv6-хост в квадратные скобки для URL.

    Args:
        host: Хост в виде имени, IPv4 или IPv6.

    Returns:
        Хост, пригодный для подстановки в URL.
    """
    if ":" in host and not (host.startswith("[") and host.endswith("]")):
        return f"[{host}]"
    return host


class ProxyConfig(BaseModel):
    """Конфигурация прокси-сервера с поддержкой аутентификации."""

    protocol: Literal["http", "https", "socks5", "socks4", "socks5h", "socks4a"] = "http"
    host: str
    port: int = Field(ge=1, le=65535)
    username: str | None = None
    password: str | None = Field(default=None, repr=False)
    country: str | None = None
    timezone: str | None = None
    locale: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)

    @field_serializer("password")
    def _serialize_password(self, value: str | None) -> str | None:
        """Маскирует пароль при сериализации модели."""
        return "***" if value is not None else None

    def __repr__(self) -> str:
        """Не раскрывает пароль в repr."""
        return (
            f"ProxyConfig(protocol={self.protocol!r}, host={self.host!r}, port={self.port!r}, "
            f"username={self.username!r}, password={'***' if self.password is not None else None!r})"
        )

    def __str__(self) -> str:
        """Не раскрывает пароль в str."""
        return self.__repr__()

    @property
    def has_auth(self) -> bool:
        """Проверяет наличие учетных данных аутентификации."""
        return bool(self.username is not None and self.password is not None)

    @property
    def auth_str(self) -> str | None:
        """Возвращает строку аутентификации user:password или None."""
        if self.username is not None and self.password is not None:
            return f"{self.username}:{self.password}"
        return None

    @property
    def _netloc_host(self) -> str:
        """Возвращает хост с корректными скобками для IPv6."""
        return _bracketed_host(self.host)

    @property
    def server_url(self) -> str:
        """Возвращает базовый URL прокси-сервера без учетных данных."""
        return f"{self.protocol}://{self._netloc_host}:{self.port}"

    @property
    def url(self) -> str:
        """Возвращает полный URL прокси с учетными данными, если они есть."""
        if self.has_auth and self.username is not None and self.password is not None:
            user = quote(self.username, safe="")
            pwd = quote(self.password, safe="")
            return f"{self.protocol}://{user}:{pwd}@{self._netloc_host}:{self.port}"
        return self.server_url

    @property
    def masked_url(self) -> str:
        """Возвращает безопасный URL для логирования со скрытым паролем."""
        if self.has_auth and self.username is not None:
            user = quote(self.username, safe="")
            return f"{self.protocol}://{user}:***@{self._netloc_host}:{self.port}"
        return self.server_url

    @property
    def basic_auth_header(self) -> str | None:
        """Возвращает значение заголовка Proxy-Authorization Basic или None."""
        if not self.has_auth or self.username is None or self.password is None:
            return None
        creds = f"{self.username}:{self.password}".encode()
        return f"Basic {base64.b64encode(creds).decode('utf-8')}"

    def to_playwright(self) -> dict[str, str]:
        """Преобразует конфигурацию в словарь параметров прокси для Playwright.

        Returns:
            Словарь с ключами server и, при наличии, username/password.
        """
        cfg: dict[str, str] = {"server": self.server_url}
        if self.username is not None:
            cfg["username"] = self.username
        if self.password is not None:
            cfg["password"] = self.password
        return cfg

    def to_chrome_arg(self) -> str:
        """Возвращает CLI аргумент --proxy-server для Chromium.

        Returns:
            Строка вида '--proxy-server=host:port'.
        """
        return f"--proxy-server={self.server_url}"

    def to_selenium(self) -> dict[str, str]:
        """Преобразует конфигурацию в словарь capabilities прокси для Selenium.

        Returns:
            Словарь с proxyType=MANUAL и host:port для http/ssl прокси.
        """
        host_port = f"{self._netloc_host}:{self.port}"
        return {
            "proxyType": "MANUAL",
            "httpProxy": host_port,
            "sslProxy": host_port,
        }

    def to_string(self, format: str = "url") -> str:
        """Форматирует прокси в строковое представление по заданному шаблону.

        Args:
            format: Шаблон вывода: 'url', 'host:port', 'host:port:user:pass' или 'server'.

        Returns:
            Строковое представление прокси в выбранном формате.
        """
        match format:
            case "url":
                return self.url
            case "host:port":
                return f"{self._netloc_host}:{self.port}"
            case "host:port:user:pass":
                u = self.username or ""
                p = self.password or ""
                return f"{self._netloc_host}:{self.port}:{u}:{p}"
            case "server":
                return self.server_url
            case _:
                return self.url

    def to_antidetect_config(self, base_config: Any = None) -> Any:
        """Синхронизирует прокси с AntidetectConfig, выравнивая таймзону и локаль.

        Args:
            base_config: Исходная конфигурация AntidetectConfig; если None, создается новая.

        Returns:
            Копия AntidetectConfig с таймзоной и локалью, согласованными с прокси.
        """
        from browser_stealth.antidetect.config import AntidetectConfig
        from browser_stealth.proxy.geo import align_proxy_with_antidetect

        cfg = base_config.model_copy() if base_config else AntidetectConfig()
        return align_proxy_with_antidetect(self, cfg)


class ProxyHealthResult(BaseModel):
    """Результат проверки работоспособности (Health Check) прокси-сервера."""

    is_alive: bool
    latency_ms: float = 0.0
    external_ip: str | None = None
    error: str | None = None


__all__ = ["ProxyConfig", "ProxyHealthResult"]
