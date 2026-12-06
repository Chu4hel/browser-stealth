"""Контракт полноты извлечённого товара."""

from browser_stealth.testing import assert_extraction_complete

extracted_item = {
    "title": "Ноутбук",
    "price": 75000,
    "currency": "RUB",
}

assert_extraction_complete(
    extracted_item,
    required_keys=["title", "price", "currency"],
)
