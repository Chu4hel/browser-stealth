"""Политики редактирования секретов в значениях полей."""

from browser_stealth import RedactionPolicy, inspect


async def compare_redaction(tab: object) -> None:
    """Сравнивает безопасный режим и opt-in режим с маскированием секретов."""
    safe = await inspect.snapshot(tab)
    visible = await inspect.snapshot(
        tab,
        redaction_policy=RedactionPolicy(field_mode="redacted"),
    )
    print(len(safe["nodes"]), len(visible["nodes"]))
