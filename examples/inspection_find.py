"""Поиск элемента по роли, тексту и CSS-селектору."""

from browser_stealth import async_click, inspect


async def open_catalog(tab: object) -> None:
    """Находит кнопку и ссылку, затем нажимает кнопку человеко-подобно."""
    buttons = await inspect.find(tab, role="button", text="Войти")
    if buttons:
        await async_click(tab, selector=buttons[0]["selector"])

    links = await inspect.find(tab, selector="nav", text="Каталог", limit=5)
    print(len(links))
