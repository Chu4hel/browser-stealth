"""Ротация прокси в пуле без обращения к сетевым адресам."""

from browser_stealth import ProxyPool

pool = ProxyPool(
    proxies=[
        "http://proxy1.example:8080",
        "http://proxy2.example:8080",
    ],
    strategy="round_robin",
)

first = pool.get_next()
second = pool.get_next()
assert first is not None
assert second is not None
print(first.host, second.host)
