"""可信本地 Python 环境中的常驻模型 worker；固定模块入口，不执行配置脚本。"""
from __future__ import annotations
import json
from pathlib import Path
import queue
import subprocess
import os
import threading
import re
import uuid
from .ocr.base import PageResult
from .processing import ModelError
from .model_access.contracts import Capabilities
from .model_access.normalizers import normalize_result


def worker_repository():
    """Locate a fixed application-owned worker package in source or installation."""
    repository=Path(os.environ.get('SK_REPOSITORY_ROOT') or Path(__file__).resolve().parents[1])
    candidates=[Path(os.environ['SK_MODEL_WORKER_ROOT'])] if os.environ.get('SK_MODEL_WORKER_ROOT') else []
    candidates.extend([repository/'model-worker',repository,Path(__file__).resolve().parents[1]/'model-worker',Path(os.sys.executable).parent/'model-worker',Path(os.sys.executable).parent.parent/'model-worker'])
    for candidate in candidates:
        if (candidate/'src'/'model_worker.py').is_file():return candidate
    raise ModelError('未找到应用自带的共用模型 worker 包，请修复安装或配置源码运行目录。')

class ModelWorker:
    def __init__(self,role,settings):
        python=Path(settings.get('python',''))
        if not python.is_file():raise ModelError('本地模型 Python 环境不存在，请在导入设置中登记已有环境。')
        if not re.fullmatch(r'python(?:\d+(?:\.\d+)*)?(?:\.exe)?',python.name.lower()):raise ModelError('本地运行环境必须是 Python 可执行文件。')
        repository=worker_repository()
        self._messages=queue.Queue();self._lock=threading.Lock();self._timeout=float(settings.get('timeout',120));self._proc=None
        try:
            env=dict(os.environ);env['PYTHONUTF8']='1';env['PYTHONPATH']=str(repository);env['SK_REPOSITORY_ROOT']=str(repository)
            self._proc=subprocess.Popen([str(python),'-X','utf8','-m','src.model_worker'],cwd=repository,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,encoding='utf-8',creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
            threading.Thread(target=self._read,name='sk-model-wire',daemon=True).start()
            threading.Thread(target=self._drain,name='sk-model-stderr',daemon=True).start()
            hello=self._request('init',timeout=300,role=role,settings=settings)
            self.name=hello['engine'];self.device=hello.get('device',settings.get('device','auto'))
            self.render_dpi=settings.get('render_dpi',300)
            self.capabilities=Capabilities.from_dict(hello.get('capabilities'))
            self.diagnostics=hello.get('diagnostics',{})
            self.max_tokens=hello.get('max_tokens') or settings.get('max_tokens',512)
            self.prompt_bytes=hello.get('prompt_bytes',{})
            self.weight_fingerprint=hello.get('weight_fingerprint')
        except BaseException:
            self.close();raise
    def _read(self):
        try:
            while True:
                line=self._proc.stdout.readline(4*1024**2+1)
                if not line:break
                if len(line.encode('utf-8'))>4*1024**2:raise ModelError('本地 worker 响应超限。')
                self._messages.put(json.loads(line))
        except Exception:self._messages.put({'error':'本地 worker 返回无效协议。'})
        finally:self._messages.put({'error':'本地模型 worker 已退出。'})
    def _drain(self):
        # 原生库日志可能包含任意编码；持续排空，不把原始内容转入作业日志。
        for _ in self._proc.stderr.buffer:pass
    def _request(self,op,timeout=None,**params):
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:raise ModelError('本地模型 worker 不可用。')
            id=uuid.uuid4().hex;self._proc.stdin.write(json.dumps({'v':1,'id':id,'op':op,**params},ensure_ascii=False)+'\n');self._proc.stdin.flush()
            try:response=self._messages.get(timeout=timeout or self._timeout)
            except queue.Empty:
                self._terminate_tree();raise ModelError('本地模型调用超时，worker 已停止；不会静默换用其他模型。') from None
            if response.get('v')!=1 or response.get('id')!=id or not response.get('ok'):raise ModelError(str(response.get('error') or '本地模型协议失败。'))
            return response['result']
    def ocr_image(self,path):
        result=self._request('ocr',path=str(path));return normalize_result(result,engine=self.name)
    def raw(self,texts,query=False):return self._request('embed',texts=texts,query=query)['vectors']
    def close(self):
        proc=self._proc
        if proc is None:return
        if proc.poll() is None:
            try:self._request('shutdown',timeout=2)
            except Exception:self._terminate_tree()
            try:proc.wait(timeout=5)
            except subprocess.TimeoutExpired:self._terminate_tree();proc.wait(timeout=5)
        for stream in (proc.stdin,proc.stdout,proc.stderr):
            if stream:
                try:stream.close()
                except Exception:pass
        self._proc=None
    def _terminate_tree(self):
        if self._proc is None or self._proc.poll() is not None:return
        if os.name=='nt':
            # 只针对本实例创建的 PID，包含 Windows venv launcher 的模型子进程。
            taskkill=Path(os.environ.get('SystemRoot',r'C:\Windows'))/'System32'/'taskkill.exe'
            subprocess.run([str(taskkill),'/PID',str(self._proc.pid),'/T','/F'],capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=10)
        else:self._proc.kill()
