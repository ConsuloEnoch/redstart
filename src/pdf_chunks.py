"""仅本地 PDF 切块：页数与实际字节双限，永不上传或修改原件。"""
from pathlib import Path
import pymupdf
from .ocr.pdf import PDF_IO_LOCK

def split_pdf(source,folder,max_pages=50,max_bytes=100_000_000,should_cancel=None,on_chunk=None):
    if type(max_pages) is not int or not 1<=max_pages<=200 or type(max_bytes) is not int or not 1<=max_bytes<=200_000_000:raise ValueError('切块限制必须为 1–200 页且不超过 200 MB。')
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);result=[]
    with PDF_IO_LOCK,pymupdf.open(source) as doc:
        if doc.page_count<1:raise ValueError('空 PDF 无法切块。')
        def save(start,end):
            if should_cancel and should_cancel():return
            target=folder/f'chunk-{start+1}-{end}.pdf'
            if target.exists():raise ValueError('切块目标已存在；不会覆盖已有文件。')
            with pymupdf.open() as part:part.insert_pdf(doc,from_page=start,to_page=end-1);part.save(target,deflate=True,garbage=4)
            if target.stat().st_size>max_bytes:
                target.unlink() # 仅删除本次生成且超限的副本。
                if end-start==1:raise ValueError('单页 PDF 超过所选大小上限；不伪造符合服务端要求的文件。')
                middle=(start+end)//2;save(start,middle);save(middle,end)
            else:
                item={'path':str(target),'start_page':start+1,'end_page':end,'pages':end-start,'bytes':target.stat().st_size};result.append(item)
                if on_chunk:on_chunk(item,doc.page_count)
        for start in range(0,doc.page_count,max_pages):
            if should_cancel and should_cancel():break
            save(start,min(start+max_pages,doc.page_count))
    return result
