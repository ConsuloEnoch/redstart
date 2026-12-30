from pathlib import Path

from src.backup import backup
from src.db import init_library
from src.doctor import doctor
from src.ingest import ingest
from src.ocr.mock import MockEngine


def test_doctor_reports_healthy_library_and_verified_backup(tmp_path: Path):
    root = tmp_path / "library"
    conn, _ = init_library(root)
    conn.close()
    (root / "consume" / "a.txt").write_text("关键史料", encoding="utf-8")
    ingest(root, MockEngine())
    backup(root)
    result = doctor(root)
    assert result["ok"] is True
    assert result["checks"]["integrity"] == "ok"
    assert result["checks"]["counts"]["pages"] == 1
    assert result["checks"]["latest_backup"]["valid"] is True

