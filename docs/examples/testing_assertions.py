"""Проверки полноты и формата извлечённых данных без сети."""

from browser_stealth.testing import assert_extraction_complete, assert_valid_url

data = {"title": "Товар", "price": 1200, "url": "https://example.com/p1"}

assert_extraction_complete(data, required_keys=["title", "price", "url"])
assert_valid_url(data["url"])
