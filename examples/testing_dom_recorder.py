"""Интерактивный HUD собирает действия и мутации DOM."""

from browser_stealth.testing import DOMActionRecorder


async def record_user_scenario(tab: object) -> None:
    """tab должен быть живой вкладкой с ручным управлением сценарием."""
    recorder = DOMActionRecorder(
        checklist_items=[{"id": "login", "label": "Войти в аккаунт"}],
        widget_title="Запись сценария",
    )
    injected = await recorder.inject(tab)
    print(injected)
    report = await recorder.wait_for_finish(tab, timeout=120)
    print(report.actions)
