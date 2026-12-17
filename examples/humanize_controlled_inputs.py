"""Корректный ввод в controlled inputs React/Vue."""

from browser_stealth import async_safe_insert_text, async_type_text


async def fill_controlled_form(tab: object) -> None:
    """Вставляет ответ через нативный setter и вводит email посимвольно."""
    await async_safe_insert_text(tab, "textarea[name='answer']", "Текст ответа")
    await async_type_text(tab, "input[name='email']", "user@example.com")
