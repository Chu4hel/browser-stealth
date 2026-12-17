"""Сбор контекста сбоя без маскировки исходного исключения."""

from browser_stealth import inspect


async def inspect_failure(tab: object) -> None:
    """Сохраняет URL, капчу и модальные окна при ошибке действия."""
    try:
        await tab.evaluate("document.querySelector('#missing').click()")
    except Exception:
        context = await inspect.collect_page_failure_context(tab)
        print(context["page_url"], context["has_captcha"])
        print(context["visible_modals"])
