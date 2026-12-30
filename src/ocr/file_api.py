"""通用同步文件约定：multipart(file,model) -> pages[{page_no,text}]。

只在本次运行获明确授权后创建；不猜测专有服务协议、不自动重放上传。
"""
import json
from pathlib import Path
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import uuid
import requests
from .base import PageResult
from ..model_access.normalizers import normalize_result
from ..model_access.registry import capabilities_for
from ..pdf_chunks import split_pdf
from ..runtime_paths import temp_dir

class MultipartBody:
    def __init__(self,file,model):
        self.file=Path(file);self.boundary=uuid.uuid4().hex
        self.prefix=(f'--{self.boundary}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{model}\r\n--{self.boundary}\r\nContent-Disposition: form-data; name="file"; filename="input{self.file.suffix.lower()}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()
        self.suffix=f'\r\n--{self.boundary}--\r\n'.encode()
    def __len__(self):return len(self.prefix)+self.file.stat().st_size+len(self.suffix)
    def __iter__(self):
        yield self.prefix
        with self.file.open('rb') as file:
            for chunk in iter(lambda:file.read(65536),b''):yield chunk
        yield self.suffix

class FileAPIVision:
    retry_safe=False
    capabilities=capabilities_for('file-vision', 'vision')
    def __init__(self,settings,*,authorized=False):
        from ..processing import ModelError
        if authorized is not True:raise ModelError('本次文件上传没有明确授权；不会读取或发送原件。')
        self.s=settings;self.name='cloud-file:'+settings['model'];self.device='remote';self._lock=threading.Lock();self._files={};self._wanted={};self._control=None
        self._temp=tempfile.TemporaryDirectory(dir=temp_dir(),prefix='file-ocr-');self.pool=ThreadPoolExecutor(max_workers=settings.get('concurrency',1),thread_name_prefix='file-ocr')
    def set_control(self,callback):self._control=callback
    def configure_file(self,file,pages):self._wanted[str(file)]=set(pages)
    def request(self,original,part):
        from ..processing import ModelError,secret
        if self._control and not self._control(original):raise ModelError('文件任务已取消，未发送新请求。')
        body=MultipartBody(part['path'],self.s['model']);headers={'Content-Type':f'multipart/form-data; boundary={body.boundary}'}
        key=secret(self.s)
        if key:headers['Authorization']='Bearer '+key
        try:
            with requests.post(self.s['base_url'],data=body,headers=headers,timeout=(10,self.s['timeout']),allow_redirects=False,stream=True) as response:
                if response.status_code!=200:raise ModelError(f'文件 OCR 请求失败（HTTP {response.status_code}）；不会自动重发上传。')
                data=bytearray()
                for chunk in response.iter_content(65536):
                    data.extend(chunk)
                    if len(data)>4*1024**2:raise ModelError('单块结果超过 4 MiB，请减小页块。')
                result=json.loads(data);pages=result.get('pages')
                if not isinstance(pages,list) or len(pages)!=part['pages']:raise ModelError('接口须返回 pages 数组，每个原始页一项；专有格式需适配器。')
                mapped={}
                for page in pages:
                    n=page.get('page_no');text=page.get('text')
                    if type(n) is not int or not 1<=n<=part['pages'] or n in mapped or not isinstance(text,str):raise ModelError('页号/文本无效，未写入正文。')
                    mapped[n]=normalize_result(page,engine=self.name).to_dict()
                target=Path(self._temp.name)/(uuid.uuid4().hex+'.json');target.write_text(json.dumps(mapped,ensure_ascii=False),encoding='utf-8')
                return target
        except requests.RequestException:raise ModelError('上传/响应失败或超时，服务端状态不确定；不自动重放，手动重试可能再次计费。') from None
        except (ValueError,KeyError,TypeError):raise ModelError('结果不符合通用同步约定。') from None
    def ocr_file_page(self,file,page):
        from ..processing import ModelError
        file=Path(file);key=str(file)
        with self._lock:
            if key not in self._files:
                folder=Path(self._temp.name)/uuid.uuid4().hex
                if file.suffix.lower()=='.pdf':parts=split_pdf(file,folder,self.s.get('chunk_pages',50),self.s.get('chunk_mb',10)*1_000_000)
                else:
                    if file.stat().st_size>self.s.get('chunk_mb',10)*1_000_000:raise ModelError('单张图片超出文件块上限，请调整设置或使用图片接口。')
                    parts=[{'path':str(file),'start_page':1,'end_page':1,'pages':1}]
                wanted=self._wanted.get(key)
                if wanted is not None:parts=[p for p in parts if any(p['start_page']<=n<=p['end_page'] for n in wanted)]
                self._files[key]=[(part,self.pool.submit(self.request,key,part)) for part in parts]
            futures=self._files[key]
        for part,future in futures:
            if part['start_page']<=page<=part['end_page']:
                values=json.loads(future.result().read_text('utf-8'))
                value=values[str(page-part['start_page']+1)]
                # Older cached responses contained only text; retain that compatibility.
                return normalize_result({'text':value} if isinstance(value,str) else value,engine=self.name)
        raise ModelError('返回页无法映射到原始页。')
    def ocr_image(self,file):return self.ocr_file_page(file,1)
    def close(self):self.pool.shutdown(wait=True,cancel_futures=True);self._temp.cleanup()
