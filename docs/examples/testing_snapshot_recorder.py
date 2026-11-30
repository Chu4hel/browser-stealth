"""Сохранение и чтение HTML-снапшота во временном каталоге."""

from pathlib import Path
from tempfile import TemporaryDirectory

from browser_stealth.testing import SnapshotRecorder

with TemporaryDirectory() as tmp_dir:
    recorder = SnapshotRecorder(Path(tmp_dir))
    path = recorder.save("login", "<html><body><h1>Вход</h1></body></html>")
    html = recorder.load("login")
    assert path.is_file()
    assert "Вход" in html
