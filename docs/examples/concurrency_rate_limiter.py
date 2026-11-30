"""Ограничение частоты без выполнения сетевого запроса."""

import asyncio

from browser_stealth.concurrency import DomainRateLimiter


async def process_page() -> None:
    """Локальная заглушка вместо HTTP-запроса."""


async def main() -> None:
    limiter = DomainRateLimiter(
        default_delay=0.0,
        domain_rules={"*.wikipedia.org": 0.0},
        max_domain_concurrency={"example.com": 2},
    )
    url = "https://example.com/page"
    await limiter.acquire(url)
    try:
        await process_page()
    finally:
        limiter.release(url)


asyncio.run(main())
