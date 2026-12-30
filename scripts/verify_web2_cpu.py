"""Web 2 真实 CPU OCR 手动门禁；只使用 .tmp 内的新合成库与合成图片。"""
from pathlib import Path
import json
import tempfile
import time
from gui.desktop_service import DesktopService
from gui.tasks import TaskManager

def wait(tasks,timeout=600):
    end=time.monotonic()+timeout
    while tasks.active and time.monotonic()<end:time.sleep(.1)
    if tasks.active:
        tasks.cancel_and_wait(30)
        raise RuntimeError('CPU smoke 超时；已请求安全停止')
    result=tasks.snapshot()
    if result.state!='done':raise RuntimeError(result.error or result.message)
    return result

def main():
    import fitz
    root=Path(__file__).resolve().parents[1];temp=root/'.tmp';temp.mkdir(exist_ok=True)
    workspace=Path(tempfile.mkdtemp(prefix='web2-cpu-',dir=temp))
    source=workspace/'合成史料.png';pdf=fitz.open();page=pdf.new_page(width=700,height=220)
    page.insert_text((35,100),'民國二十五年史料驗收',fontname='china-t',fontsize=34)
    page.get_pixmap(dpi=200).save(source);pdf.close()
    tasks=TaskManager();desktop=DesktopService(tasks);desktop.create(str(workspace),'中文验收库')
    print(f'CPU OCR smoke workspace: {workspace}',flush=True)
    desktop.plan_start([{'path':str(source),'kind':'file'}],desktop.generation)
    preview=wait(tasks).result['plan'];desktop.import_start(preview['id'],desktop.generation,[{'id':preview['units'][0]['id'],'title':'合成CPU史料'}],'cpu')
    result=wait(tasks)
    import sqlite3
    with sqlite3.connect(desktop.root/'library.sqlite3') as conn:row=conn.execute('SELECT ocr_text,ocr_conf,ocr_engine,ocr_status FROM pages').fetchone()
    assert row and row[3]=='done' and '史料' in row[0],row
    report={'passed':True,'engine':row[2],'text':row[0],'confidence':row[1],'source_preserved':source.is_file(),'library':desktop.snapshot(),'job_id':result.job_id}
    report_file=workspace/'cpu-smoke.json';report_file.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False),flush=True)
    return 0

if __name__=='__main__':raise SystemExit(main())
