"""Безопасный отчёт о поддержке операций WebDriver BiDi."""

from browser_stealth.bidi import bidi_session, get_bidi_capability_report


async def main(driver: object) -> None:
    async with bidi_session(driver) as session:
        report = await get_bidi_capability_report(session)
        print(report.model_dump_json(indent=2))
        for operation in report.operations:
            print(operation.method, operation.status)
