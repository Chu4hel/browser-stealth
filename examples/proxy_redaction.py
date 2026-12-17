"""Маскирование секретов в диагностике без сетевых подключений."""

from browser_stealth import parse_proxy, safe_message, safe_url

config = parse_proxy("http://user:password@1.2.3.4:8080")
error = ValueError("Не удалось подключиться к http://user:password@1.2.3.4:8080")

print(safe_url(config.url))
print(safe_message(error))
