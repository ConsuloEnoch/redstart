from __future__ import annotations

import sys
from pathlib import Path

from src.ocr.external import ExternalOCREngine,worker_command


def test_external_ocr_jsonl_protocol(tmp_path: Path):
    worker = tmp_path / "fake_worker.py"
    worker.write_text(
        "import json,sys\n"
        "sys.stderr.buffer.write(b'\\xd0\\xff native log\\n'); sys.stderr.flush()\n"
        "for line in sys.stdin:\n"
        " r=json.loads(line); op=r['op']; base={'id':r['id'],'ok':True}\n"
        " if op=='ping': base.update(protocol=1,engine='fake-external')\n"
        " elif op=='ocr': base.update(text='外部识别',conf=0.88)\n"
        " print(json.dumps(base,ensure_ascii=False),flush=True)\n"
        " if op=='shutdown': break\n",
        encoding="utf-8")
    engine = ExternalOCREngine(command=[sys.executable, "-X", "utf8", str(worker)])
    try:
        result = engine.ocr_image(str(tmp_path / "page.png"))
        assert engine.name == "fake-external"
        assert result.text == "外部识别" and result.conf == 0.88
    finally:
        engine.close()

def test_explicit_windows_worker_removes_argument_quotes(monkeypatch):
    monkeypatch.setenv('SK_OCR_WORKER','"D:\\Chinese Path\\python.exe" -m src.ocr.worker --device cpu')
    assert worker_command('cpu')==['D:\\Chinese Path\\python.exe','-m','src.ocr.worker','--device','cpu']
