"""Использование HTML-снапшота как raw, nodriver или Playwright мока."""

import asyncio
from tempfile import TemporaryDirectory

from browser_stealth.testing import SnapshotRecorder, use_html_snapshot


async def fetch_page() -> str:
    """Заглушка загрузчика: замените её вызовом вашего HTTP-клиента."""
    return "<html><body><h1>Вход</h1></body></html>"


async def main() -> None:
    with TemporaryDirectory() as tmp_dir:
        SnapshotRecorder(tmp_dir).save("login", await fetch_page())
        with use_html_snapshot(
            "login",
            snapshot_dir=tmp_dir,
            as_mock="raw",
        ) as html:
            print("Вход" in html)

        with use_html_snapshot(
            "login",
            snapshot_dir=tmp_dir,
            as_mock="playwright",
            record=True,
            fetcher=fetch_page,
        ) as page:
            print(await page.locator("h1").inner_text())


asyncio.run(main())
