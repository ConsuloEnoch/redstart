"""本轮仅验证冷启动参考估时，不加载模型或访问个人库。"""
import pytest
from src.estimate import workload_range
from test_desktop_service import service, plan, finish


def test_workload_range_counts_load_once_and_uses_all_bytes():
    first=workload_range(copy_bytes=20*1024**2,text_pages=3,ocr_pages=10)
    second=workload_range(copy_bytes=40*1024**2,text_pages=6,ocr_pages=20)
    no_load=workload_range(copy_bytes=20*1024**2,text_pages=3,ocr_pages=10,include_load=False)
    assert first['min_seconds']==pytest.approx(no_load['min_seconds']+17)
    assert second['max_seconds']==pytest.approx(2*no_load['max_seconds']+195)
    assert first['calibrated'] is False
    with pytest.raises(ValueError):workload_range(copy_bytes=-1,text_pages=0,ocr_pages=0)


def test_estimate_selection_merge_and_text_attachment_reclassification(tmp_path):
    desktop,tasks=service(tmp_path)
    text=tmp_path/'正文.txt';text.write_text('正文\f第二页',encoding='utf-8')
    image=tmp_path/'附件.png';image.write_bytes(b'synthetic image fixture')
    preview=plan(desktop,tasks,[text,image]);units=preview['units']
    selected=[{'id':unit['id'],'title':'归并文献'} for unit in units]
    before=(desktop.root/'library.sqlite3').read_bytes()
    result=desktop.plan_estimate(preview['id'],desktop.generation,selected,'text')
    assert result['files']==2 and result['documents']==1 and result['pages']==2
    assert result['blocked'] is None and result['calibrated'] is False
    assert result['min_seconds']<=result['max_seconds']
    assert not desktop.ocr_loaded
    assert (desktop.root/'library.sqlite3').read_bytes()==before
    only_image=desktop.plan_estimate(preview['id'],desktop.generation,[selected[1]],'text')
    assert only_image['pages']==1 and only_image['min_seconds'] is None
    assert '视觉解析器' in only_image['blocked']
    empty=desktop.plan_estimate(preview['id'],desktop.generation,[],'text')
    assert empty['files']==empty['pages']==empty['documents']==0
    desktop.import_start(preview['id'],desktop.generation,list(reversed(selected)),'text')
    assert finish(tasks).state=='done'
    counts=desktop.snapshot()['counts']
    assert tuple(counts[name] for name in ('documents','files','pages'))==(1,2,2)
    assert text.exists() and image.exists()


def test_merged_sources_preserve_same_named_files(tmp_path):
    desktop,tasks=service(tmp_path);files=[]
    for index in range(2):
        folder=tmp_path/f'来源{index}';folder.mkdir();source=folder/'正文.txt';source.write_text(f'合成正文{index}',encoding='utf-8');files.append(source)
    preview=plan(desktop,tasks,files);selected=[{'id':unit['id'],'title':'同题名'} for unit in preview['units']]
    desktop.import_start(preview['id'],desktop.generation,selected,'text')
    assert finish(tasks).state=='done'
    assert desktop.snapshot()['counts']['files']==2 and desktop.snapshot()['counts']['pages']==2
    assert all(file.exists() for file in files)


def test_estimate_cpu_load_once_invalid_selection_and_stale_generation(tmp_path,monkeypatch):
    desktop,tasks=service(tmp_path)
    files=[tmp_path/'甲.png',tmp_path/'乙.png']
    for index,file in enumerate(files):file.write_bytes(f'synthetic image {index}'.encode())
    preview=plan(desktop,tasks,files)
    selected=[{'id':unit['id'],'title':unit['title']} for unit in preview['units']]
    monkeypatch.setattr(desktop,'ocr_status',lambda:{'cpu_available':True})
    result=desktop.plan_estimate(preview['id'],desktop.generation,selected,'cpu')
    assert result['min_seconds']==pytest.approx(sum(row['min_seconds'] for row in result['rows'])+17)
    assert result['max_seconds']==pytest.approx(sum(row['max_seconds'] for row in result['rows'])+195)
    assert not desktop.ocr_loaded
    with pytest.raises(ValueError):desktop.plan_estimate(preview['id'],desktop.generation,selected+[selected[0]],'cpu')
    with pytest.raises(ValueError):desktop.plan_estimate(preview['id'],'stale',selected,'cpu')
