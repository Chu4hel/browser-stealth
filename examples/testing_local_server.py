"""Локальный HTTP-сервер со статической страницей для E2E-теста."""

from browser_stealth.testing import LocalTestServer

with LocalTestServer() as server:
    url = server.serve_html(
        "/login",
        "<h1>Вход в систему</h1><button id='btn'>OK</button>",
    )
    print("Адрес тестовой страницы:", url)
