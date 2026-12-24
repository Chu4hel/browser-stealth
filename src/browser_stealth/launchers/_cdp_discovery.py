"""Поиск и проверка CDP-эндпоинтов Chromium."""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from browser_stealth.logging import get_logger
from browser_stealth.profiles.hygiene import is_profile_locked

logger = get_logger(__name__)

_DEFAULT_HOST = "127.0.0.1"
_PROCESS_SCAN_TIMEOUT = 3.0

_DEBUG_PORT_RE = re.compile(
    r"--remote-debugging-port(?:=|\s+)(?P<port>\d{1,5})",
)
_USER_DATA_RE = re.compile(
    r"--user-data-dir(?:=|\s+)(?P<path>\"[^\"]+\"|'[^']+'|.+?)(?=\s+--[A-Za-z]|$)",
)
_DEBUG_ADDRESS_RE = re.compile(
    r"--remote-debugging-address(?:=|\s+)(?P<host>[^\s]+)",
)

_WINDOWS_PROCESS_SCRIPT = (
    "$OutputEncoding = [Console]::OutputEncoding = [Text.Encoding]::UTF8; "
    "Get-CimInstance Win32_Process | "
    "Where-Object { $_.CommandLine -like '*--remote-debugging-port*' } | "
    "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress"
)


@dataclass(frozen=True, slots=True)
class CDPEndpoint:
    """Проверенный CDP-эндпоинт."""

    host: str
    port: int
    websocket_url: str | None = field(default=None, repr=False)
    profile_dir: Path | None = None
    source: Literal["explicit", "devtools_active_port", "process_scan"] = "explicit"
    verified: bool = False
    profile_verified: bool = False
    browser_name: str | None = None
    browser_version: str | None = None
    scheme: Literal["http", "https"] = "http"

    @property
    def url(self) -> str:
        """Возвращает URL для подключения."""
        if self.websocket_url is not None:
            return self.websocket_url
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}:{self.port}"


@dataclass(frozen=True, slots=True)
class CDPDiscoveryResult:
    """Результат discovery для managed session."""

    status: Literal["found", "not_found", "uncertain"]
    endpoint: CDPEndpoint | None = None
    profile_locked: bool = False
    reason: str | None = None


def parse_cdp_endpoint(
    endpoint: str | CDPEndpoint,
    *,
    profile_dir: str | Path | None = None,
    timeout: float = 1.0,
) -> CDPEndpoint:
    """Разбирает и проверяет явный CDP endpoint.

    Args:
        endpoint: ``host:port``, HTTP(S) URL, WS(S) URL или готовый объект.
        profile_dir: Каталог профиля для диагностики.
        timeout: Таймаут проверки.

    Returns:
        Проверенный endpoint.

    Raises:
        ValueError: Если адрес некорректен или CDP не отвечает.
    """
    resolved_profile = _resolve_path(profile_dir) if profile_dir is not None else None
    if isinstance(endpoint, CDPEndpoint):
        candidate = replace(endpoint, profile_dir=resolved_profile)
        if candidate.verified:
            return candidate
        inspected = inspect_cdp_endpoint(
            candidate.host,
            candidate.port,
            timeout=timeout,
            scheme=candidate.scheme,
        )
        if inspected is None:
            raise ValueError("CDP endpoint не отвечает на /json/version")
        return replace(
            inspected,
            websocket_url=candidate.websocket_url,
            profile_dir=resolved_profile,
            source=candidate.source,
            profile_verified=candidate.profile_verified,
        )

    raw = endpoint.strip()
    if not raw:
        raise ValueError("CDP endpoint не может быть пустым")

    scheme: Literal["http", "https"] = "http"
    websocket_url: str | None = None
    if "://" in raw:
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https", "ws", "wss"}:
            raise ValueError("CDP endpoint должен использовать http, https, ws или wss")
        if not parsed.hostname:
            raise ValueError("CDP endpoint не содержит hostname")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("CDP endpoint имеет неверный порт") from exc
        if port is None:
            port = 443 if parsed.scheme in {"https", "wss"} else 80
        host = _normalize_host(parsed.hostname)
        scheme = "https" if parsed.scheme in {"https", "wss"} else "http"
        if parsed.scheme in {"ws", "wss"}:
            websocket_url = raw
    else:
        parsed = urlsplit(f"//{raw}")
        if not parsed.hostname:
            raise ValueError("CDP endpoint не содержит hostname")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError("CDP endpoint имеет неверный порт") from exc
        if port is None:
            raise ValueError("CDP endpoint не содержит порт")
        host = _normalize_host(parsed.hostname)

    inspected = inspect_cdp_endpoint(host, port, timeout=timeout, scheme=scheme)
    if inspected is None:
        raise ValueError(f"CDP endpoint {host}:{port} не отвечает на /json/version")
    return replace(
        inspected,
        websocket_url=websocket_url,
        profile_dir=resolved_profile,
        source="explicit",
    )


def inspect_cdp_endpoint(
    host: str,
    port: int,
    *,
    timeout: float = 1.0,
    scheme: Literal["http", "https"] = "http",
    profile_dir: str | Path | None = None,
    source: Literal["explicit", "devtools_active_port", "process_scan"] = "explicit",
    profile_verified: bool = False,
) -> CDPEndpoint | None:
    """Проверяет CDP и возвращает metadata браузера.

    Args:
        host: Хост CDP-эндпоинта.
        port: Порт CDP-эндпоинта.
        timeout: Таймаут HTTP-запроса в секундах.
        scheme: Схема подключения (``http`` или ``https``).
        profile_dir: Каталог профиля Chromium, если известен.
        source: Источник обнаружения эндпоинта.
        profile_verified: Подтверждена ли принадлежность эндпоинта профилю.

    Returns:
        Объект ``CDPEndpoint`` с метаданными браузера или ``None``, если
        эндпоинт не отвечает.
    """
    payload = _fetch_version(host, port, timeout=timeout, scheme=scheme)
    if payload is None:
        return None
    websocket_url = payload.get("webSocketDebuggerUrl")
    browser_name = payload.get("Browser")
    browser_version = payload.get("Protocol-Version")
    return CDPEndpoint(
        host=_normalize_host(host),
        port=port,
        websocket_url=websocket_url if isinstance(websocket_url, str) else None,
        profile_dir=_resolve_path(profile_dir) if profile_dir is not None else None,
        source=source,
        verified=True,
        profile_verified=profile_verified,
        browser_name=browser_name if isinstance(browser_name, str) else None,
        browser_version=browser_version if isinstance(browser_version, str) else None,
        scheme=scheme,
    )


def discover_cdp_connection(profile_dir: str | Path) -> CDPDiscoveryResult:
    """Ищет CDP с проверкой принадлежности профилю.

    Args:
        profile_dir: Каталог ``user-data-dir`` Chromium.

    Returns:
        ``found`` только для подтверждённого endpoint; ``uncertain`` при
        недостаточных доказательствах, чтобы ``auto`` не запустил второй браузер.
    """
    root = _resolve_path(profile_dir)
    if not root.exists():
        return CDPDiscoveryResult(status="not_found", reason="Профиль не существует")

    commands: list[str] | None = None
    uncertain_endpoint: CDPEndpoint | None = None
    for candidate in (root / "DevToolsActivePort", root / "Default" / "DevToolsActivePort"):
        raw_endpoint = _read_active_port_raw(candidate)
        if raw_endpoint is None:
            continue
        endpoint = inspect_cdp_endpoint(
            raw_endpoint[0],
            raw_endpoint[1],
            profile_dir=root,
            source="devtools_active_port",
        )
        if endpoint is None:
            continue
        if commands is None:
            commands = _iter_process_command_lines()
        if _endpoint_matches_process(root, endpoint, commands):
            return CDPDiscoveryResult(
                status="found",
                endpoint=replace(endpoint, profile_verified=True),
                profile_locked=is_profile_locked(root),
            )
        if uncertain_endpoint is None:
            uncertain_endpoint = replace(endpoint, profile_verified=False)

    locked = is_profile_locked(root)
    if not locked:
        if uncertain_endpoint is not None:
            return CDPDiscoveryResult(
                status="uncertain",
                endpoint=uncertain_endpoint,
                profile_locked=False,
                reason="Живой порт найден, но принадлежность профилю не подтверждена",
            )
        return CDPDiscoveryResult(status="not_found", profile_locked=False)

    if commands is None:
        commands = _iter_process_command_lines()
    if not commands:
        if uncertain_endpoint is not None:
            return CDPDiscoveryResult(
                status="uncertain",
                endpoint=uncertain_endpoint,
                profile_locked=True,
                reason="Живой порт найден, но принадлежность профилю не подтверждена",
            )
        return CDPDiscoveryResult(
            status="uncertain",
            profile_locked=True,
            reason="Профиль заблокирован, но список процессов недоступен",
        )

    for command_line in commands:
        parsed = _parse_process_command_line(command_line)
        if parsed is None:
            continue
        host, port, process_profile = parsed
        if not _same_profile(root, process_profile):
            continue
        endpoint = inspect_cdp_endpoint(
            host,
            port,
            profile_dir=root,
            source="process_scan",
            profile_verified=True,
        )
        if endpoint is not None:
            return CDPDiscoveryResult(status="found", endpoint=endpoint, profile_locked=True)

    if uncertain_endpoint is not None:
        return CDPDiscoveryResult(
            status="uncertain",
            endpoint=uncertain_endpoint,
            profile_locked=True,
            reason="Живой порт найден, но принадлежность профилю не подтверждена",
        )
    return CDPDiscoveryResult(
        status="uncertain",
        profile_locked=True,
        reason="Профиль заблокирован, но CDP процесса не найден",
    )


def verify_cdp_endpoint(host: str, port: int, *, timeout: float = 1.0) -> bool:
    """Проверяет, отвечает ли CDP-эндпоинт по HTTP.

    Args:
        host: Хост CDP-эндпоинта.
        port: Порт CDP-эндпоинта.
        timeout: Таймаут HTTP-запроса в секундах.

    Returns:
        ``True``, если эндпоинт отвечает и содержит ``webSocketDebuggerUrl``.
    """
    if not 0 < port <= 65535:
        return False
    payload = _fetch_version(host, port, timeout=timeout, scheme="http")
    return payload is not None and bool(payload.get("webSocketDebuggerUrl"))


def discover_active_cdp_endpoint(profile_dir: str | Path) -> tuple[str, int] | None:
    """Находит активный CDP-эндпоинт Chromium для указанного профиля.

    Сохраняет прежнюю совместимую семантику: сначала читает
    ``DevToolsActivePort``, затем сканирует процессы для заблокированного профиля.

    Args:
        profile_dir: Каталог ``user-data-dir`` профиля Chromium.

    Returns:
        Кортеж ``(host, port)`` активного CDP-эндпоинта или ``None``, если
        эндпоинт не найден.
    """
    root = _resolve_path(profile_dir)
    if not root.exists():
        return None

    commands: list[str] | None = None
    for candidate in (root / "DevToolsActivePort", root / "Default" / "DevToolsActivePort"):
        endpoint = _read_active_port(candidate)
        if endpoint is None:
            continue
        if commands is None:
            commands = _iter_process_command_lines()
        if not _endpoint_matches_profile(root, endpoint[0], endpoint[1], commands):
            logger.debug(
                "CDP-эндпоинт из DevToolsActivePort %s:%d не принадлежит профилю %s",
                endpoint[0],
                endpoint[1],
                root,
            )
            continue
        logger.info(
            "Найден CDP-эндпоинт из DevToolsActivePort: %s:%d (профиль: %s)",
            endpoint[0],
            endpoint[1],
            root,
        )
        return endpoint

    if not is_profile_locked(root):
        return None

    if commands is None:
        commands = _iter_process_command_lines()
    for command_line in commands:
        parsed = _parse_process_command_line(command_line)
        if parsed is None:
            continue
        host, port, process_profile = parsed
        if not _same_profile(root, process_profile):
            continue
        if not verify_cdp_endpoint(host, port):
            continue
        logger.info(
            "Найден CDP-эндпоинт в процессе Chromium: %s:%d (профиль: %s)",
            host,
            port,
            root,
        )
        return host, port

    return None


def _fetch_version(
    host: str,
    port: int,
    *,
    timeout: float,
    scheme: Literal["http", "https"],
) -> dict[str, object] | None:
    normalized_host = _normalize_host(host)
    host_header = (
        f"[{normalized_host}]:{port}" if ":" in normalized_host else f"{normalized_host}:{port}"
    )
    connection: http.client.HTTPConnection
    if scheme == "https":
        connection = http.client.HTTPSConnection(
            normalized_host,
            port,
            timeout=timeout,
            context=ssl.create_default_context(),
        )
    else:
        connection = http.client.HTTPConnection(normalized_host, port, timeout=timeout)
    try:
        connection.request(
            "GET",
            "/json/version",
            headers={"Host": host_header, "Connection": "close"},
        )
        response = connection.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read())
        if not isinstance(data, dict) or not data.get("webSocketDebuggerUrl"):
            return None
        return data
    except (OSError, http.client.HTTPException, ValueError):
        return None
    finally:
        connection.close()


def _read_active_port_raw(path: Path) -> tuple[str, int] | None:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    try:
        port = int(lines[0].strip())
    except ValueError:
        return None
    if not 0 < port <= 65535:
        return None
    return _DEFAULT_HOST, port


def _read_active_port(path: Path) -> tuple[str, int] | None:
    endpoint = _read_active_port_raw(path)
    if endpoint is None:
        return None
    if not verify_cdp_endpoint(endpoint[0], endpoint[1]):
        return None
    return endpoint


def _endpoint_matches_process(
    root: Path,
    endpoint: CDPEndpoint,
    commands: list[str],
) -> bool:
    return _endpoint_matches_profile(root, endpoint.host, endpoint.port, commands)


def _endpoint_matches_profile(
    root: Path,
    host: str,
    port: int,
    commands: list[str],
) -> bool:
    normalized_host = _normalize_host(host)
    for command_line in commands:
        parsed = _parse_process_command_line(command_line)
        if parsed is None:
            continue
        process_host, process_port, process_profile = parsed
        if (process_port not in {0, port}) or not _same_profile(root, process_profile):
            continue
        if _normalize_host(process_host) == normalized_host:
            return True
    return False


def _parse_process_command_line(command_line: str) -> tuple[str, int, str] | None:
    """Извлекает хост, порт и путь профиля из командной строки процесса."""
    port_match = _DEBUG_PORT_RE.search(command_line)
    profile_match = _USER_DATA_RE.search(command_line)
    if port_match is None or profile_match is None:
        return None

    try:
        port = int(port_match.group("port"))
    except ValueError:
        return None
    if not 0 <= port <= 65535:
        return None

    profile = profile_match.group("path").strip().strip('"').strip("'")
    if not profile:
        return None

    address_match = _DEBUG_ADDRESS_RE.search(command_line)
    host = _normalize_host(address_match.group("host") if address_match else _DEFAULT_HOST)
    return host, port, profile


def _same_profile(root: Path, candidate: str) -> bool:
    """Сравнивает путь из командной строки с корнем профиля."""
    candidate_path = _resolve_path(candidate)
    root_path = _resolve_path(root)
    normalized_candidate = os.path.normcase(str(candidate_path))
    normalized_root = os.path.normcase(str(root_path))
    if normalized_candidate == normalized_root:
        return True
    return normalized_candidate == os.path.normcase(str(root_path / "Default"))


def _resolve_path(path: str | Path) -> Path:
    """Разрешает путь, не требуя его существования."""
    try:
        return Path(path).expanduser().resolve(strict=False)
    except (OSError, RuntimeError):
        return Path(path).expanduser().absolute()


def _normalize_host(host: str) -> str:
    """Приводит адрес прослушивания к хосту, доступному для подключения."""
    normalized = host.strip().strip("[]")
    if normalized in {"", "*", "0.0.0.0", "::"}:
        return _DEFAULT_HOST
    return normalized


def _iter_process_command_lines() -> list[str]:
    """Возвращает командные строки процессов с включённым remote debugging."""
    if sys.platform.startswith("win"):
        return _windows_process_command_lines()
    return _posix_process_command_lines()


def _windows_process_command_lines() -> list[str]:
    """Сканирует процессы через Win32_Process и PowerShell."""
    powershell = shutil.which("pwsh") or shutil.which("powershell")
    if powershell is None:
        return []

    try:
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _WINDOWS_PROCESS_SCRIPT,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PROCESS_SCAN_TIMEOUT,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []

    raw = (result.stdout or "").lstrip("\ufeff").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []

    records = data if isinstance(data, list) else [data]
    commands: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        command_line = record.get("CommandLine")
        if isinstance(command_line, str) and command_line.strip():
            commands.append(command_line)
    return commands


def _posix_process_command_lines() -> list[str]:
    """Сканирует процессы через ps на POSIX-системах."""
    for args in (
        ["ps", "-eo", "pid=,args="],
        ["ps", "-axo", "pid=,args="],
    ):
        try:
            result = subprocess.run(
                args,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=_PROCESS_SCAN_TIMEOUT,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode != 0:
            continue
        return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    return []


__all__ = [
    "CDPDiscoveryResult",
    "CDPEndpoint",
    "discover_active_cdp_endpoint",
    "discover_cdp_connection",
    "inspect_cdp_endpoint",
    "parse_cdp_endpoint",
    "verify_cdp_endpoint",
]
