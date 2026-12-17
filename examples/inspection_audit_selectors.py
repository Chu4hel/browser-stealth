"""Selector Doctor проверяет primary и fallback варианты на живой странице."""

from browser_stealth import inspect


async def audit_form(tab: object) -> None:
    """Возвращает статус и задержку каждого каскада селекторов."""
    report = await inspect.audit_selectors(
        tab,
        {
            "submit": ["[data-qa='submit']", "button[type='submit']"],
            "search": ["[data-qa='search-input']", "input[type='search']"],
        },
    )
    for name, result in report.items():
        print(name, result["status"], result["latency_ms"])
