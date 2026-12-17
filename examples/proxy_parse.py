"""Разбор строкового прокси без сетевых подключений."""

from browser_stealth import parse_proxy

config = parse_proxy("1.2.3.4:8080:myuser:mypass")

print(config.protocol)
print(config.host)
print(config.port)
print(config.url)
