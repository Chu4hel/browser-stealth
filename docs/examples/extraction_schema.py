"""Проверка извлечённого товара против Pydantic-схемы."""

from pydantic import BaseModel

from browser_stealth.testing import assert_schema_match


class ProductModel(BaseModel):
    title: str
    price: int


extracted_item = {"title": "Ноутбук", "price": 75000}
assert_schema_match(extracted_item, ProductModel)
