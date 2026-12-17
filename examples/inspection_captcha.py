"""Снимок и ручное разрешение графической капчи hh.ru."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth import captcha, inspect


async def resolve_captcha(tab: object) -> None:
    """Снимает уже загруженный img и ждёт ручного решения."""
    state = await captcha.detect_hh_captcha(tab)
    if state["found"]:
        snapshot = await captcha.captcha_snapshot(tab)
        with TemporaryDirectory() as tmp_dir:
            path = await captcha.save_captcha_snapshot(tab, Path(tmp_dir) / "captcha.png")
        solved = await captcha.wait_for_manual_captcha_resolution(tab, timeout=180)
        print(path, snapshot is not None, solved)
        if not solved:
            print(await inspect.collect_page_failure_context(tab))
