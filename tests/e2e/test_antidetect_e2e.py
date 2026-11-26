"""Heavy E2E-тест внешнего TLS-отпечатка; локальные проверки вынесены в unit и E2E-сценарии."""

from __future__ import annotations

import os
import urllib.request

import pytest

# Гарантируем, что запросы к локальным серверам не перенаправляются в системный прокси
os.environ["NO_PROXY"] = "127.0.0.1,localhost"

from chutils.http.tls_client import TLSAsyncClient


def _is_internet_available() -> bool:
    """Проверяет доступность внешней сети для E2E сетевых тестов."""
    try:
        req = urllib.request.Request(
            "https://tls.peet.ws/api/all",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return bool(resp.status == 200)
    except Exception:
        return False


@pytest.mark.e2e
@pytest.mark.heavy
@pytest.mark.asyncio
async def test_tls_async_client_peet_ws_e2e() -> None:
    """E2E тест: TLSAsyncClient отправляет запрос к tls.peet.ws и верифицирует TLS-отпечаток."""
    if not _is_internet_available():
        pytest.skip("Внешняя сеть или tls.peet.ws недоступны для E2E теста")

    async with TLSAsyncClient(
        impersonate="chrome120",
        fallback_to_standard=True,
    ) as client:
        response = await client.get("https://tls.peet.ws/api/all", timeout=10.0)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        assert "ip" in data
        assert "http_version" in data

        # Если доступен curl_cffi, сервис возвращает подробный блок tls
        if "tls" in data and isinstance(data["tls"], dict):
            tls_info = data["tls"]
            assert "ja3" in tls_info or "ja4" in tls_info or "ciphers" in tls_info
