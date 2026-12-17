"""Снимок экрана, MHTML и сырые байты MHTML."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth import inspect


async def save_artifacts(tab: object) -> None:
    """Записывает артефакты только во временный каталог."""
    with TemporaryDirectory() as tmp_dir:
        artifacts = Path(tmp_dir)
        png_path = await inspect.screenshot(tab, artifacts / "login.png")
        jpeg_path = await inspect.screenshot(
            tab,
            artifacts / "full.jpeg",
            full_page=True,
            image_format="jpeg",
        )
        archive = await inspect.save_mhtml(tab, artifacts / "page.mhtml")
        raw = await inspect.capture_page_snapshot_mhtml(tab)
        print(png_path, jpeg_path, archive, len(raw))
