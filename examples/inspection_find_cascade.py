"""Атомарный поиск по каскаду CSS-селекторов и текстовым маркерам."""

from browser_stealth import inspect


async def find_submit(tab: object) -> None:
    """Проверяет весь список селекторов одним JavaScript-вызовом."""
    element, matched = await inspect.async_find_cascade(
        tab,
        ["[data-qa='submit']", "button[type='submit']"],
        text_markers=["Отправить"],
    )
    print(matched, element is not None)
