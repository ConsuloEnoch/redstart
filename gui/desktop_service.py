"""Electron 的无 Qt 应用服务：库会话、只读预检、复制入库及任务历史。"""
from __future__ import annotations

from contextlib import contextmanager,closing,nullcontext
from dataclasses import dataclass, replace, field
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import threading
import time
import uuid

from src.maintenance_gate import access
from .tasks import TaskBusyError, TaskManager


class DesktopError(ValueError):
    pass


class ReaderCancelled(DesktopError):
    """A superseded read is a normal terminal state, not a backend failure."""


@contextmanager
def readonly(root: Path, *, cancel=None, timeout=3):
    with access(root, timeout=timeout), _read_connection(root, cancel=cancel, timeout=timeout) as conn:
        yield conn


@contextmanager
def _read_connection(root: Path, *, cancel=None, timeout=3):
    db=root/'library.sqlite3'
    if not db.is_file():
        raise DesktopError('该目录不是资料库：未找到 library.sqlite3；打开不会自动建库。')
    conn=sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=timeout)
    conn.row_factory=sqlite3.Row
    try:
        from src.edition_scope import read_scope
        read_scope(conn)
        conn.execute('PRAGMA query_only=ON')
        if cancel is not None:
            if cancel.is_set():raise ReaderCancelled('读取已取消。')
            conn.set_progress_handler(lambda: int(cancel.is_set()), 1000)
        yield conn
    except sqlite3.OperationalError:
        if cancel is not None and cancel.is_set():raise ReaderCancelled('读取已取消。') from None
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.close()


def within(root: Path, path: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def reparse(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0))


def _library_counts(conn, *, require_pending=False):
    counts={name:conn.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0] for name in ('documents','files','pages')}
    # A legacy database can store gigabytes of inline OCR before ocr_status.
    # Opening the maintenance UI must not depend on reading that column first.
    # The two pending counts are never inferred from the document status.
    if not require_pending:
        if _large_database(conn) and not conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='index' AND name='idx_pages_meta' AND tbl_name='pages'"
        ).fetchone():
            return counts
    counts['pending_pages'],counts['pending_ocr_pages']=conn.execute("""
        SELECT count(*),count(CASE WHEN document_id NOT IN (
            SELECT document_id FROM files WHERE file_ext IN ('.md','.txt','.docx')
        ) THEN 1 END) FROM pages WHERE ocr_status!='done'""").fetchone()
    return counts


def _summary_counts(conn, *, require_pending=False):
    counts = _library_counts(conn, require_pending=require_pending)
    deferred = [] if 'pending_pages' in counts else ['pending_pages', 'pending_ocr_pages']
    return {'counts': counts, 'deferredCounts': deferred}


def _check_storage_folders(root):
    for name in ('storage','consume','failed'):
        folder=root/name
        if folder.exists() and (reparse(folder) or not within(root,folder)):
            raise DesktopError('库的存储／暂存目录使用了越界链接，拒绝打开。')


# Full B-tree quick_check scans the entire SQLite file; skip on multi-hundred-MB
# libraries during interactive open (dedicated integrity verification lives in doctor).
_OPEN_QUICK_CHECK_MAX_BYTES = 512 * 1024 * 1024


def _large_database(conn):
    # Include the logical pages in a live WAL, even before checkpointing.
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    return pages * conn.execute("PRAGMA page_size").fetchone()[0] >= _OPEN_QUICK_CHECK_MAX_BYTES


def inspect_library(root: str | Path) -> dict:
    from src.library_inspection import count_missing_references, latest_schema, validate_schema
    root=Path(root).resolve()
    _check_storage_folders(root)
    with readonly(root) as conn:
        conn.execute("BEGIN")
        tables={row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'documents','files','pages','schema_migrations'}.issubset(tables):
            raise DesktopError('数据库缺少文献表或迁移记录，无法打开此资料库。')
        if not _large_database(conn):
            if conn.execute('PRAGMA quick_check(1)').fetchone()[0]!='ok':
                raise DesktopError('SQLite 完整性检查未通过，请先恢复有效备份。')
        try:
            schema=validate_schema(conn)
        except ValueError as exc:
            raise DesktopError(str(exc)) from exc
        target=latest_schema()
        try:
            missing = count_missing_references(root, conn.execute('SELECT file_path FROM files'))
        except ValueError as exc:
            raise DesktopError(f'库中的原件引用越过资料库边界或路径无效，拒绝打开。{exc}') from exc
        summary=_summary_counts(conn)
        pending=list(range(schema+1,target+1))
        identity = conn.execute('SELECT library_uuid FROM library_identity WHERE singleton=1').fetchone() if 'library_identity' in tables else None
        warnings = [f'缺少 {missing} 个原件'] if missing else []
        index_warnings = []
        if not pending:
            from src.db import missing_performance_indexes, has_legacy_segments
            if missing_performance_indexes(conn):
                index_warnings.append('该库缺少大库索引。')
            if summary['counts']['pages'] and has_legacy_segments(conn):
                index_warnings.append('可能含旧分词，请先检查索引。')
        return {'path':str(root),'name':root.name,'schema_version':schema,'target_schema':target,
                'pending_migrations':pending,'mode':'needs_upgrade' if pending else 'ready', **summary,
                'libraryUuid': identity[0] if identity else None,
                'warnings':warnings + index_warnings, 'indexWarnings':index_warnings}


class TextOnlyEngine:
    name='text-only-1'
    def ocr_image(self,image_path):
        raise DesktopError('当前只支持文本直接入库；图片和 PDF 需要 CPU OCR。')

class StoreOnlyEngine(TextOnlyEngine):
    name='source-store-only-1'
    skip_ocr=True


class Progress:
    def __init__(self,tasks:TaskManager):self.tasks=tasks
    def start(self,total_units,total_pages=None):self.tasks.update(phase='processing',completed=0,total=int(total_pages or 0))
    def unit(self,index,title):self.tasks.note(f'文献 {index}：{title}')
    def doc_pages(self,title,total):self.tasks.note(f'{title}：待处理 {total} 页')
    def page_done(self):self.tasks.update(completed=self.tasks.snapshot().completed+1)
    def note(self,text):self.tasks.note(text)
    def close(self,*_args):pass


@dataclass
class SourceFile:
    path: Path
    relative: str
    digest: str | None
    pages: int
    size: int
    status: str
    error: str | None = None
    task_file_id: str = ''
    source_id: str = field(default_factory=lambda:uuid.uuid4().hex)
    mtime_ns: int = 0


def _directory_candidates(folder: Path, files: list[Path], mode: str):
    groups = {}
    for file in files:
        relative = file.relative_to(folder)
        key = file
        if mode == 'single_doc':
            key = folder
        elif mode == 'by_subfolder' and len(relative.parts) > 1:
            key = folder / relative.parts[0]
        groups.setdefault(key, []).append(file)
    return [(key.stem if key == members[0] else key.name, members, folder, key)
            for key, members in groups.items()]


class DesktopService:
    def __init__(self,tasks:TaskManager,*,demo=False,engine_factory=None):
        self.tasks=tasks;self.demo=bool(demo);self.root:Path|None=None;self.generation=uuid.uuid4().hex
        self._plans:dict[str,dict]={};self._engine_factory=engine_factory;self._guard=threading.RLock();self.ocr_loaded=False
        self._submission_lock = threading.RLock()
        self._ocr_preview = None
        self._default_model=None;self._deferred_model=None
        self._read_condition=threading.Condition(self._guard)
        self._readers:dict[str,threading.Event]={}
        self._read_ready=False
        self._maintenance=False
        self._read_db_identity=None
        self._checked_library=None
        self.tasks.subscribe(lambda _state:self._flush_model_default())

    def _cache_read_session(self, info):
        self._read_ready=not bool(info['pending_migrations'])
        stat=(self.root/'library.sqlite3').stat()
        self._read_db_identity=(stat.st_dev,stat.st_ino)
        self._checked_library=(self.generation,self.root,self._read_ready,self._read_db_identity,dict(info))

    def cancel_reads(self, *, wait=False, timeout=2):
        """Drain only reader connections; callers retain the existing write gate."""
        with self._read_condition:
            for event in self._readers.values():event.set()
            if wait:
                deadline=time.monotonic()+timeout
                while self._readers:
                    remaining=deadline-time.monotonic()
                    if remaining<=0:raise DesktopError('仍在结束旧正文读取，请稍后重试；资料库未切换。')
                    self._read_condition.wait(remaining)
                if getattr(self,'_reader_monitor',None):
                    from .reader_service import close_monitor
                    close_monitor(self)

    @contextmanager
    def reader_connection(self,generation,*,cancel=None):
        """Capture an opened, checked session and use a private read-only connection."""
        event=cancel if cancel is not None else threading.Event()
        token=uuid.uuid4().hex
        with self._read_condition:
            if self.root is None:raise DesktopError('请先新建或打开资料库。')
            if generation!=self.generation:raise ReaderCancelled('资料库已改变，读取已取消。')
            if not self._read_ready:raise DesktopError('资料库需要显式升级后才能阅览。')
            root=self.root
            stat=(root/'library.sqlite3').stat()
            if (stat.st_dev,stat.st_ino)!=self._read_db_identity:
                raise DesktopError('资料库文件已替换，请重新打开。')
            self._readers[token]=event
        try:
            if event.is_set():raise ReaderCancelled('读取已取消。')
            with readonly(root,cancel=event,timeout=.25) as conn:
                conn.execute('BEGIN')
                yield conn
                if event.is_set():raise ReaderCancelled('读取已取消。')
                with self._guard:
                    if event.is_set() or generation!=self.generation:raise ReaderCancelled('资料库已改变，读取已取消。')
        finally:
            with self._read_condition:
                self._readers.pop(token,None)
                self._read_condition.notify_all()

    def _idle(self):
        if self.tasks.active:raise TaskBusyError('任务进行中，不能切库或启动冲突操作。')

    def _library(self,generation:str|None=None)->Path:
        if self._maintenance:raise DesktopError('资料库正在维护，请等待任务完成。')
        session=self._checked_library
        if session is None:raise DesktopError('请先新建或打开资料库。')
        checked_generation,root,ready,identity,_=session
        if generation!=checked_generation:raise DesktopError('资料库已改变，请刷新后重新操作。')
        if not ready:raise DesktopError('资料库需要显式升级后才能导入。')
        try:stat=(root/'library.sqlite3').stat()
        except OSError as exc:raise DesktopError('资料库文件无法访问，请重新打开。') from exc
        if (stat.st_dev,stat.st_ino)!=identity:raise DesktopError('资料库文件已替换，请重新打开。')
        return root

    def task_library_snapshot(self, *, require_pending=False):
        generation=self.generation
        root=self._library(generation)
        info=self._checked_library[4]
        with readonly(root) as conn:
            conn.execute('BEGIN')
            return info | {'generation': generation} | _summary_counts(conn, require_pending=require_pending)

    def snapshot(self)->dict:
        if self.root is None:
            return {'mode':'demo' if self.demo else 'none','generation':self.generation,'path':None,'name':'合成演示库' if self.demo else '未打开资料库','counts':{},'warnings':[],'schema_version':None,'target_schema':None,'pending_migrations':[]}
        return inspect_library(self.root)|{'generation':self.generation}

    def open(self,path:str)->dict:
        with self._guard:
            self._idle()
            from src.library_lifecycle import resume_open
            root, warning=resume_open(path)
            info=inspect_library(root)
            if warning:
                info["warnings"].append(warning)
            self.cancel_reads(wait=True)
            self.root=root;self.demo=False;self.generation=uuid.uuid4().hex;self._plans.clear()
            self._ocr_preview = None
            self._cache_read_session(info)
            self._default_model=None;self._deferred_model=None
            if hasattr(self,'_vector_session'):self._vector_session=None
            return info|{'generation':self.generation}

    def create(self,parent:str,name:str)->dict:
        from src.db import init_library
        with self._guard:
            self._idle()
            if not isinstance(name,str) or not name.strip() or len(name)>100 or re.search(r'[<>:"/\\|?*\x00-\x1f]',name) or name.strip() in {'.','..'} or name.strip().endswith('.') or re.fullmatch(r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?',name.strip()):
                raise DesktopError('资料库名称不能为空或含路径／控制字符。')
            root=Path(parent).resolve()/name.strip()
            if root.exists():raise DesktopError('目标目录已存在，请选择新名称；不会覆盖现有内容。')
            root.mkdir()
            try:
                conn,_=init_library(root);conn.close()
            except BaseException:
                raise DesktopError(f'建库未完成，已保留目录供检查：{root}')
            return self.open(str(root))

    def upgrade(self,generation:str)->dict:
        from src.db import init_library
        from src.model_access.contracts import ProcessingCancelled
        from src.upgrade_progress import UpgradeProgress
        with self._guard:
            self._idle()
            if not self.root or generation!=self.generation:raise DesktopError('升级目标已改变，请重新打开库。')
            self.cancel_reads(wait=True)
            root=self.root
            identity = self._read_db_identity
            def run(tasks,cancel):
                def check():
                    if cancel.is_set():
                        raise ProcessingCancelled('升级已在写入原库前停止')

                progress = UpgradeProgress(lambda event: tasks.update(**event), check, tasks.begin_commit)
                with progress.live_clock():
                    check()
                    conn, versions = init_library(root, upgrade=progress, expected_identity=identity)
                    conn.close()
                    progress.step("refresh", "刷新资料库状态")
                    with self._guard:
                        self.generation=uuid.uuid4().hex;self._plans.clear()
                        if hasattr(self,'_vector_session'):self._vector_session=None
                        info=self.snapshot();self._cache_read_session(info)
                return {'migrations':versions,'library':info}
            return self.tasks.start_operation('upgrade',run,generation=self.generation).json()

    def ocr_status(self)->dict:
        return {'cpu_available':bool(self._engine_factory),'mode':'paused','loaded':self.ocr_loaded,
                'message':'本地模型已暂停；请配置云端 OCR。文本直接入库可用。'}

    def _source_files(self,path:Path,root:Path)->tuple[list[Path],list[dict[str,str]]]:
        """Filter before grouping or hashing. Explicitly chosen attachments can still be stored."""
        from src.ingest import SUPPORTED
        if path.is_file():return [path],[]
        if not path.is_dir():raise DesktopError('所选资料已不存在，请重新选择。')
        if within(path,root) or within(root,path):raise DesktopError('来源目录不能包含当前资料库或位于库内部。')
        result=[];excluded=[]

        def skip(item, reason):
            label='/'.join((path.name,*item.relative_to(path).parts))
            excluded.append({'path':label,'reason':reason})

        def ordinary(item):
            try:
                if not reparse(item):return True
                skip(item,'不跟随链接或重解析点')
            except OSError:
                skip(item,'无法访问，请检查文件和读取权限')
            return False

        def unreadable(error):
            skip(Path(error.filename) if error.filename else path,'无法读取目录，请检查访问权限')

        for base,dirs,files in os.walk(path,followlinks=False,onerror=unreadable):
            parent=Path(base);dirs[:]=[name for name in dirs if ordinary(parent/name)]
            for name in files:
                candidate=parent/name
                if name.startswith(('~$', '._')) or name.lower().endswith('.lock'):
                    skip(candidate,'临时文件或锁文件')
                elif candidate.suffix.lower() not in SUPPORTED:
                    skip(candidate,'目录导入不支持此格式')
                elif ordinary(candidate):
                    result.append(candidate)
        if not result and not excluded:skip(path,'目录中没有可导入的文件')
        return sorted(result),sorted(excluded,key=lambda row:row['path'])

    def plan_start(self,sources:list[dict],generation:str,reuse_plan_id=None,folder_mode='single_doc',measure_ocr=False)->dict:
        from src.ingest import SUPPORTED,PDF_EXTS,TEXT_EXTS,DOCX_EXTS,read_docx_text,read_text_pages,split_text_pages,sha256_of
        from src.ocr.pdf import page_count
        with self._guard:
            root=self._library(generation)
            if folder_mode not in {'by_file','by_subfolder','single_doc'}:raise DesktopError('目录拆篇方式无效。')
            frozen=[{'path':str(item['path']),'kind':item['kind'],'grant_id':item.get('grant_id')} for item in sources]
            reusable={};prior_exclusions={}
            if reuse_plan_id is not None:
                base=self._plans.get(reuse_plan_id)
                if not base or base['generation']!=generation:raise DesktopError('原预检已失效，请重新检查来源。')
                prior_exclusions=base.get('_excluded_by_source',{})
                for unit in base['units']:
                    if '_source_path' in unit:
                        key=(unit['_source_path'],unit.get('_folder_mode'),unit.get('grant_id'))
                        reusable.setdefault(key,[]).append(unit)
            plan_id=uuid.uuid4().hex
            self._plans[plan_id]={'id':plan_id,'generation':generation,'units':[],'files':0,'duplicate':0,'unsupported':0,'new_bytes':0,'checking':True}
            while len(self._plans)>8:self._plans.pop(next(iter(self._plans)))
            def run(tasks,cancel):
                current=self._plans[plan_id]
                if measure_ocr:
                    current['_local_text'] = {}
                    current['_vector_lengths'] = {}
                with readonly(root) as conn:
                    hashes={row[0] for row in conn.execute('SELECT content_hash FROM files')}
                    titles={row[0] for row in conn.execute('SELECT title FROM documents')}
                    current['_text_titles']={row[0] for row in conn.execute("""SELECT DISTINCT d.title
                        FROM documents d JOIN files f ON f.document_id=d.id WHERE f.file_ext IN ('.md','.txt','.docx')""")}
                current['_free_bytes']=shutil.disk_usage(root).free
                pdf_counts={}
                units=[];total=0;unsupported=0;duplicates=0;new_bytes=0
                excluded=[];excluded_by_source={}
                current.update(_excluded=excluded,_excluded_by_source=excluded_by_source)
                last_update=None
                def publish():
                    nonlocal last_update
                    now=time.monotonic()
                    if last_update is not None and now-last_update<.1:return
                    last_update=now
                    current.update(units=list(units),files=total,duplicate=duplicates,unsupported=unsupported,new_bytes=new_bytes)
                    tasks.update(message=f'正在预检，已检查 {total} 个文件。',result={'plan':self.plan_page(plan_id,generation)})
                for source in frozen:
                    path=Path(source['path']).resolve()
                    if within(root,path):raise DesktopError('请从库外选择源文件；库内暂存内容请使用续传。')
                    if cancel.is_set():return {'cancelled':True}
                    mode=folder_mode if source['kind']=='directory' else None
                    source_key=(path,mode,source['grant_id'])
                    prior=reusable.get(source_key) if not measure_ocr else None
                    if prior:
                        if source_key in prior_exclusions:
                            excluded_by_source[source_key]=prior_exclusions[source_key]
                            excluded.extend(prior_exclusions[source_key])
                        entries=[file for unit in prior for file in unit['files']]
                        total+=len(entries)
                        duplicates+=sum(file.status=='duplicate' for file in entries)
                        unsupported+=sum(file.status=='unsupported' for file in entries)
                        new_bytes+=sum(file.size for file in entries if file.status=='new')
                        units.extend(prior)
                        publish()
                        continue
                    try:
                        if (mode is None and path.is_dir()) or (mode and path.is_file()):
                            raise DesktopError('文件或目录类型已改变，请重新选择。')
                        files,skipped=self._source_files(path,root)
                    except (OSError,ValueError) as exc:
                        units.append({'id':uuid.uuid4().hex,'_source_path':path,'_folder_mode':mode,'grant_id':source['grant_id'],'title':path.stem,'files':[SourceFile(path,path.name,None,0,0,'error',str(exc))],'existing_title':False})
                        publish()
                        continue
                    if mode:
                        candidates=_directory_candidates(path,files,mode)
                        excluded_by_source[source_key]=skipped
                        excluded.extend(skipped)
                    else:
                        candidates=[(path.stem,files,path.parent,path)]
                    for title,group_files,base,key in candidates:
                        grant=source['grant_id']
                        unit_id=uuid.uuid5(uuid.NAMESPACE_URL,f'{generation}:{grant}:{key}').hex if grant else uuid.uuid4().hex
                        entries=[]
                        for file in group_files:
                            if cancel.is_set():return {'cancelled':True}
                            total+=1;ext=file.suffix.lower()
                            size=0;digest=None;pages=0;error=None;status='new';mtime=0
                            try:
                                stat=file.stat();size=stat.st_size;mtime=stat.st_mtime_ns;hasher=hashlib.sha256()
                                with file.open('rb') as stream:
                                    while data:=stream.read(1024*1024):
                                        if cancel.is_set():return {'cancelled':True,'plan':self.plan_page(plan_id,generation)}
                                        hasher.update(data)
                                digest=hasher.hexdigest()
                                if ext not in SUPPORTED:status='unsupported';unsupported+=1
                                else:
                                    if digest in hashes:status='duplicate';duplicates+=1
                                    if ext in PDF_EXTS:
                                        if digest not in pdf_counts:
                                            pdf_counts[digest]=page_count(file)
                                        pages=pdf_counts[digest]
                                        if measure_ocr and status == 'new' and digest not in current['_local_text']:
                                            from src.ocr.pdf import body_text_pages
                                            def selected():
                                                for page in range(1, pages + 1):
                                                    if cancel.is_set():
                                                        return
                                                    yield page
                                            lengths = {n: len(text.strip()) for n, text in body_text_pages(file, selected())}
                                            current['_local_text'][digest] = set(lengths)
                                            current['_vector_lengths'][digest] = lengths
                                    elif ext in DOCX_EXTS | TEXT_EXTS:
                                        texts = split_text_pages(read_docx_text(file)) if ext in DOCX_EXTS else read_text_pages(file)
                                        pages = len(texts)
                                        if measure_ocr and status == 'new':
                                            current['_vector_lengths'][digest] = {n: len(text.strip()) for n, text in enumerate(texts, 1)}
                                        del texts
                                    else:
                                        pages=1
                                    if status=='new':new_bytes+=size
                            except Exception as exc:status='error';error=f'{type(exc).__name__}: {exc}'
                            entry=SourceFile(file,str(file.relative_to(base)),digest,pages,size,status,error,mtime_ns=mtime)
                            if grant:entry.source_id=uuid.uuid5(uuid.NAMESPACE_URL,f'{unit_id}:{file}').hex
                            entries.append(entry)
                        label='/'.join((path.name,*key.relative_to(path).parts)) if mode else None
                        units.append({'id':unit_id,'_source_path':path,'_folder_mode':mode,'source_label':label,'grant_id':grant,'independent':bool(grant),'title':title,'files':entries,'existing_title':title in titles})
                        publish()
                current.update(units=units,files=total,duplicate=duplicates,unsupported=unsupported,new_bytes=new_bytes,checking=False)
                return {'plan':self.plan_page(plan_id,generation)}
            return self.tasks.start_operation('preflight',run,generation=generation,lane='read',queue=True,title='预检 · '+', '.join(Path(p['path']).name for p in frozen)[:100]).json()

    def plan_page(self,plan_id:str,generation:str,offset:int=0,limit:int=50)->dict:
        self._library(generation);plan=self._plans.get(plan_id)
        if not plan or plan['generation']!=generation:raise DesktopError('预检已失效，请重新选择或刷新预检。')
        rows=[]
        page=slice(max(0,offset),max(0,offset)+min(100,max(1,limit)))
        for unit in plan['units'][page]:
            rows.append({'id':unit['id'],'grant_id':unit.get('grant_id'),'title':unit['title'],'existing_title':unit['existing_title'],'files':len(unit['files']),'needs_ocr':self._needs_ocr(unit,text_titles=plan.get('_text_titles')),
                         **({'source_label':unit['source_label']} if unit.get('source_label') else {}),
                         'pages':sum(file.pages for file in unit['files']),'bytes':sum(file.size for file in unit['files']),
                         'duplicate':sum(file.status=='duplicate' for file in unit['files']),
                         'unsupported':sum(file.status=='unsupported' for file in unit['files']),
                         'errors':[f'{file.path.name}: {file.error}' for file in unit['files'] if file.error],
                         'formats':sorted({file.path.suffix.lower() for file in unit['files']})})
        free_bytes=plan.get('_free_bytes')
        if free_bytes is None:free_bytes=shutil.disk_usage(self.root).free
        excluded=plan.get('_excluded',[])
        return {k:v for k,v in plan.items() if k!='units' and not k.startswith('_')}|{'total_units':len(plan['units']),'offset':offset,'units':rows,'free_bytes':free_bytes,
            'excluded_total':len(excluded),'excluded':excluded[page]}

    def import_files(self,plan_id,generation,unit_id,offset=0):
        from .document_imports import files
        return files(self,plan_id,generation,unit_id,offset)

    def import_review(self,plan_id,generation,assignments,engine,processing=None,offset=0,limit=50):
        from .document_imports import review
        return review(self,plan_id,generation,assignments,engine,processing,offset,limit)

    def import_submit(self,plan_id,generation,revision,assignments,engine,processing,submission_id):
        from .document_imports import submit
        return submit(self,plan_id,generation,revision,assignments,engine,processing,submission_id)

    def import_submission(self,generation,submission_id):
        from .document_imports import submission
        return submission(self,generation,submission_id)


    def import_start(self,plan_id:str,generation:str,assignments:list[dict],engine:str,processing:dict|None=None)->dict:
        with self._guard:
            root=self._library(generation);plan=self._plans.get(plan_id)
            if not plan or plan['generation']!=generation:raise DesktopError('预检已失效，请重新预检。')
            selected=[];by_id={unit['id']:unit for unit in plan['units']}
            for item in assignments:
                unit=by_id.get(item.get('id'));title=str(item.get('title','')).strip()
                if not unit or not title or len(title)>500 or re.search(r'[\x00-\x1f]',title):raise DesktopError('文献归并条件无效。')
                if any(old['id']==unit['id'] for old in selected):raise DesktopError('不能重复提交同一个导入单元。')
                if engine!='store' and any(file.status in {'error','unsupported'} for file in unit['files']):raise DesktopError('此文件只能作为原件保存，请选择仅入库、不 OCR。')
                selected.append(unit|{'title':title})
            if not selected:raise DesktopError('请先选择要导入的资料。')
            if sum(file.size for unit in selected for file in unit['files'])>=shutil.disk_usage(root).free:raise DesktopError('资料库所在磁盘剩余空间不足，请释放空间后重试。')
            # 同题名应先归并再判定正文来源，否则先遇到图片单元会拒绝文本模式。
            # 多来源可能有同名文件，用单元前缀保留所有来源，不覆盖暂存副本。
            groups={}
            for unit in selected:groups.setdefault(unit['title'],[]).append(unit)
            merged=[]
            for title,units in groups.items():
                if len(units)==1:merged.append(units[0]);continue
                files=[replace(file,relative=f"unit-{index}/{file.relative}") for index,unit in enumerate(units) for file in unit['files']]
                merged.append(units[0]|{'title':title,'files':files})
            selected=merged
            selected=[unit|{'files':[replace(file,task_file_id=uuid.uuid4().hex) for file in unit['files']]} for unit in selected]
            file_rows=[{'id':file.task_file_id,'name':file.path.name,'title':unit['title'],'digest':file.digest,'bytes':file.size,'bytes_done':0,'total':file.pages,'completed':0,'state':'pending','phase':'queued','file_id':None} for unit in selected for file in unit['files']]
            profile=self._processing(engine,processing,needs_ocr=any(self._needs_ocr(unit) for unit in selected))
            self._validate_engine(engine,selected,profile)
            from src.business_pipeline import is_snapshot,accept_job,validate_source_ranges
            accepted={}
            if is_snapshot(profile):
                validate_source_ranges(profile,[{'name':file.path.name,'pages':file.pages,'status':file.status} for unit in selected for file in unit['files']])
            def on_accept(task_id):
                from src.db import connect,LIB_DB_NAME
                from src.library_lock import library_lock
                with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn:
                    accepted['job_id']=accept_job(conn,'ingest',profile,params={'source':'electron','scope':'selected',
                        'task_id':task_id,'titles':[unit['title'] for unit in selected],
                        'source_hashes':[file.digest for unit in selected for file in unit['files']]})
                return {'job_id':accepted['job_id']}
            def on_cancel_pending(_task_id):
                from src.jobs import finish_job
                finish_job(root,accepted['job_id'],'cancelled',note='排队期间取消，尚未处理来源；已受理的任务快照保留。')
            return self.tasks.start_operation('ingest',lambda tasks,cancel:self._import(root,selected,engine,tasks,cancel,profile,accepted_job_id=accepted.get('job_id')),generation=generation,queue=True,lane='cloud' if is_snapshot(profile) else 'write',title=', '.join(unit['title'] for unit in selected)[:140],files=file_rows,pausable=True,on_accept=on_accept if is_snapshot(profile) else None,on_cancel_pending=on_cancel_pending if is_snapshot(profile) else None).json()

    def _processing(self,engine,options=None,roles=None,*,needs_ocr=None):
        if isinstance(options,dict) and 'ingestion' in options:
            from src.model_access.business import resolve_ingestion_config
            if set(options)-{'ingestion','service_revisions','remote_confirmed','resume_job_id'}:raise DesktopError('业务配置字段无效。')
            parser_needed=needs_ocr if needs_ocr is not None else roles is None or 'vision' in roles
            embedding_needed=None if roles is None else 'embedding' in roles
            snapshot=resolve_ingestion_config(options['ingestion'],needs_parser=parser_needed,needs_embedding=embedding_needed,
                expected_revisions=options.get('service_revisions'))
            if snapshot['services'] and options.get('remote_confirmed') is not True:raise DesktopError('本次会向所选服务发送原件分片／正文，请在摘要中明确授权。')
            return snapshot
        if engine!='profile':return None
        from src.processing import resolve_profile,requires_consent,profile_available
        options=options or {}
        if not isinstance(options,dict) or set(options)-{'profile_id','remote_confirmed','profile_revision'}:raise DesktopError('处理配置引用无效。')
        profile=resolve_profile(options.get('profile_id'),library=self.root)
        if needs_ocr is not None:
            roles=(['vision'] if needs_ocr else [])+(['embedding'] if profile['vectorize'] else [])
        from src.processing import public_profile
        revision=public_profile(profile)['revision']
        if options.get('profile_revision') and options['profile_revision']!=revision:raise DesktopError('模型配置已变化，请检查目的地后重新授权。')
        from src.model_access.registry import descriptor
        file_parser=bool(profile.get('vision') and descriptor(profile['vision']['adapter'],'vision')['capabilities']['file_pages'])
        if file_parser and (roles is None or 'vision' in roles) and options.get('profile_revision')!=revision:raise DesktopError('文件上传必须绑定页面上已查看并授权的模型配置版本。')
        available,message=profile_available(profile,roles)
        if not available:raise DesktopError(message)
        if requires_consent(profile,roles) and options.get('remote_confirmed') is not True:raise DesktopError('该模型会向外部服务发送图片／正文，请在本次导入前明确确认。')
        return profile

    def ingestion_defaults(self,generation):
        from src.model_access.business import load_library_defaults
        root=self._library(generation)
        with readonly(root) as conn:return load_library_defaults(conn)|{'generation':generation}

    def pending_imports(self,generation,offset=0):
        from .recoverable_tasks import pending
        return pending(self,generation,offset)

    def retry_import(self,generation,job_id,options=None):
        from .recoverable_tasks import retry
        return retry(self,generation,job_id,options)

    def dismiss_import(self,generation,job_id):
        from .recoverable_tasks import dismiss
        return dismiss(self,generation,job_id)

    def model_services(self):
        from src.model_access.services import list_services,service_errors,service_presets
        return {'services':list_services(),'errors':service_errors(),'presets':service_presets()}

    def model_service_save(self,value,api_key='',expected_revision=None,clear_key=False):
        from src.model_access.services import save_service
        with self._guard:
            result=save_service(value,api_key,expected_revision=expected_revision,clear_key=clear_key)
            if hasattr(self,'_vector_session'):self._vector_session=None
            return result

    def model_service_import(self,path):
        from src.model_access.services import import_service
        file=Path(path)
        if file.suffix.lower()!='.toml' or file.stat().st_size>1024**2:raise DesktopError('请选择不超过 1 MiB 的 TOML 文件。')
        with self._guard:
            result=import_service(file)
            if hasattr(self,'_vector_session'):self._vector_session=None
            return result

    def model_service_archive(self,reference,expected_revision=None):
        from src.model_access.services import archive_service
        with self._guard:
            archive_service(reference,expected_revision=expected_revision)
            if hasattr(self,'_vector_session'):self._vector_session=None
            return {'id':reference,'archived':True}

    def model_service_test(self,reference):
        from src.model_access.services import get_service,service_capabilities
        from src.model_access.contracts import ProcessingCancelled
        from src.service_test import test_service
        def run(tasks,cancel):
            try:return test_service(service,cancel)
            except ProcessingCancelled as exc:
                return dict(getattr(exc,'public_result',{}) or {},cancelled=True)
        with self._guard:
            self._idle();service=get_service(reference);service['capabilities']=service_capabilities(service)
            return self.tasks.start_operation('model-test',run,
                generation=self.generation if self.root else None).json()

    def models(self):
        from src.processing import profiles,public_profile,profile_available,resolve_profile,PROVIDERS
        items=[]
        for p in profiles():
            available,message=profile_available(p);items.append(public_profile(p)|{'available':available,'message':message})
        from src.runtime_paths import runtime_dir
        from src.model_access.registry import public_descriptors
        from src.model_access.profiles import profile_errors
        selected=self._default_model
        if not selected and self.root:
            from src.config import load_config
            try:selected=load_config(self.root).get('processing',{}).get('profile')
            except (SystemExit,OSError,ValueError,AttributeError):pass
        return {'profiles':items,'errors':profile_errors(),'providers':{key:value for key,value in PROVIDERS.items() if key in {'openai-vision','openai-embed'}},'adapters':{key:value for key,value in public_descriptors().items() if key in {'openai-vision','openai-embed'}},'configuration_file':str(runtime_dir()/'models'),'default_id':selected}

    def save_model(self,value,keys=None,expected_revision=None,clear_keys=None):
        from src.processing import save_profile,public_profile
        with self._guard:
            return public_profile(save_profile(value,keys,expected_revision=expected_revision,clear_keys=clear_keys))

    def import_model_config(self,path):
        from src.processing import public_profile
        from src.model_access.profiles import import_profile
        file=Path(path)
        if file.suffix.lower()!='.toml' or file.stat().st_size>1024**2:raise DesktopError('模型配置只接受不超过 1 MiB 的 TOML 文件。')
        with self._guard:
            return public_profile(import_profile(file))

    def test_model(self,reference,role='both'):
        from src.processing import resolve_profile,test_profile
        with self._guard:
            self._idle();p=resolve_profile(reference)
            return self.tasks.start_operation('model-test',lambda tasks,cancel:test_profile(p,cancel,role),generation=self.generation if self.root else None).json()

    def select_model(self,generation,reference):
        from src.processing import resolve_profile,require_cloud_role
        from src.config import load_config,save_config
        from src.library_lock import library_lock
        with self._guard:
            root=self._library(generation);p=resolve_profile(reference)
            cloud_roles=[role for role in ('vision','embedding') if p.get(role,{}).get('deployment')=='cloud']
            if not cloud_roles:raise DesktopError('本地模型已暂停，请新增并选择云端配置。')
            for role in cloud_roles:require_cloud_role(p,role)
            self._default_model=p['id']
            if self.tasks.write_busy:
                self._deferred_model=(root,p['id']);return {'profile_id':p['id'],'deferred':True}
            with library_lock(root,timeout=0):
                cfg=load_config(root);cfg['processing']={'profile':p['id']};save_config(root,cfg)
            return {'profile_id':p['id']}

    def _flush_model_default(self):
        if not self._deferred_model or self.tasks.active:return
        from src.config import load_config,save_config
        from src.library_lock import library_lock,LibraryBusyError
        root,id=self._deferred_model
        try:
            with library_lock(root,timeout=0):
                cfg=load_config(root);cfg['processing']={'profile':id};save_config(root,cfg)
            self._deferred_model=None
        except (LibraryBusyError,OSError):pass

    def plan_estimate(self,plan_id:str,generation:str,assignments:list[dict],engine:str,processing:dict|None=None)->dict:
        """只读估时：覆盖跨页勾选与改名后的归并，绝不初始化 OCR。"""
        from src.estimate import workload_range
        from src.ingest import TEXT_EXTS,DOCX_EXTS
        self._library(generation);plan=self._plans.get(plan_id)
        if not plan or plan['generation']!=generation:raise DesktopError('预检已失效，请重新预检。')
        if engine not in {'store','text','cpu','profile'} or not isinstance(assignments,list) or len(assignments)>4096:raise DesktopError('估时参数无效。')
        profile=None
        business=isinstance(processing,dict) and 'ingestion' in processing
        if engine=='profile' and not business:
            from src.processing import resolve_profile
            profile=resolve_profile((processing or {}).get('profile_id'),library=self.root)
        by_id={unit['id']:unit for unit in plan['units']};groups={};seen_ids=set();rows=[]
        for item in assignments:
            if not isinstance(item,dict):raise DesktopError('估时归并条件无效。')
            unit=by_id.get(item.get('id'));title=item.get('title','')
            if not unit or not isinstance(title,str) or not title.strip() or len(title)>500 or re.search(r'[\x00-\x1f]',title) or unit['id'] in seen_ids:raise DesktopError('估时归并条件无效。')
            if engine!='store' and any(file.status in {'error','unsupported'} for file in unit['files']):raise DesktopError('选中资料仅可原件入库。')
            seen_ids.add(unit['id']);group=groups.setdefault(title.strip(),{'title':title.strip(),'files':[],'units':[]});group['files'].extend(unit['files']);group['units'].append(unit)
        total_bytes=0;total_text=0;total_ocr=0;file_count=0;pending_existing=False;new_bytes=0;new_hashes=set()
        for group in groups.values():
            has_text=not self._needs_ocr(group);seen_hashes=set()
            with readonly(self.root) as conn:
                pending_existing=pending_existing or bool(conn.execute("SELECT 1 FROM pages WHERE document_id IN (SELECT id FROM documents WHERE title=?) AND ocr_status!='done' LIMIT 1",(group['title'],)).fetchone())
            for unit in group['units']:
                text_pages=0;ocr_pages=0
                for file in unit['files']:
                    file_count+=1;total_bytes+=file.size
                    if file.status=='new' and file.digest not in new_hashes:new_bytes+=file.size;new_hashes.add(file.digest)
                    if file.status!='new' or file.digest in seen_hashes:continue
                    seen_hashes.add(file.digest)
                    if file.path.suffix.lower() in TEXT_EXTS|DOCX_EXTS:text_pages+=file.pages
                    elif not has_text:ocr_pages+=file.pages
                total_text+=text_pages;total_ocr+=ocr_pages
                rows.append({'id':unit['id'],'pages':text_pages+ocr_pages,'needs_ocr':ocr_pages>0,**{key:value for key,value in workload_range(copy_bytes=sum(file.size for file in unit['files']),text_pages=text_pages,ocr_pages=ocr_pages,include_load=False).items() if key!='calibrated'}})
        blocked=None
        if total_ocr and engine=='text':blocked='选中文献含图片／PDF 正文，请先配置可用视觉解析器；文本模式不能导入。'
        elif total_ocr and engine=='cpu' and not self.ocr_status()['cpu_available']:blocked='本地模型已暂停，请配置云端 OCR。'
        if business:
            from src.model_access.business import resolve_ingestion_config
            from src.business_pipeline import validate_source_ranges
            try:
                snapshot=resolve_ingestion_config(processing['ingestion'],needs_parser=total_ocr>0,expected_revisions=processing.get('service_revisions'))
                validate_source_ranges(snapshot,[{'name':file.path.name,'pages':file.pages,'status':file.status} for group in groups.values() for file in group['files']])
            except ValueError as exc:blocked=str(exc)
        elif profile:
            from src.processing import profile_available
            roles=(['vision'] if total_ocr else [])+(['embedding'] if profile['vectorize'] else [])
            available,message=profile_available(profile,roles)
            if not available:blocked=message
        duration=workload_range(copy_bytes=total_bytes,text_pages=total_text,ocr_pages=total_ocr)
        warnings=['未校准：文本复制与入库给出宽参考区间，不是保证用时。','云端 OCR、向量化和服务排队的耗时待合成样本测试校准。']
        if pending_existing:warnings.append('归并目标含库内未完成页，该部分尚未纳入；最终总耗时待完整任务估时器校准。')
        if blocked or pending_existing:duration={'min_seconds':None,'max_seconds':None}
        if business and (total_ocr or processing['ingestion'].get('embedding',{}).get('enabled')) or profile and (profile['vectorize'] or (total_ocr and (profile.get('vision',{}).get('deployment')!='local' or profile.get('vision',{}).get('device')!='cpu'))):
            duration={'min_seconds':None,'max_seconds':None};warnings.append('所选模型／设备／向量化尚未校准，不能套用 CPU 经验时间；可先运行合成样本测试。')
        return {'generation':generation,'plan_id':plan_id,'engine':engine,'files':file_count,'documents':len(groups),'pages':total_text+total_ocr,'new_bytes':new_bytes,'rows':rows,**duration,'calibrated':False,'warnings':warnings,'blocked':blocked}

    def _validate_engine(self,engine:str,units:list[dict],profile=None):
        from src.ingest import TEXT_EXTS,DOCX_EXTS
        if engine not in {'store','text','cpu','profile'}:raise DesktopError('导入引擎无效。')
        if engine=='cpu' and not self.ocr_status()['cpu_available']:raise DesktopError('本地模型已暂停，请配置云端 OCR。')
        if engine=='text' and any(self._needs_ocr(unit) for unit in units):
            raise DesktopError('图片／PDF 文献需要云端 OCR；文本模式请仅勾选包含正文文本的文献。')

    def _needs_ocr(self,unit:dict,*,text_titles=None)->bool:
        from src.ingest import TEXT_EXTS,DOCX_EXTS
        if all(file.status=='duplicate' for file in unit['files']):return False
        formats={file.path.suffix.lower() for file in unit['files']}
        if formats&(TEXT_EXTS|DOCX_EXTS):return False
        if self.root and not unit.get('independent'):
            if text_titles is not None:return unit['title'] not in text_titles
            with readonly(self.root) as conn:formats.update(row[0] for row in conn.execute('SELECT file_ext FROM files WHERE document_id IN (SELECT id FROM documents WHERE title=?)',(unit['title'],)))
        return not bool(formats&(TEXT_EXTS|DOCX_EXTS))

    def _engine(self,engine:str):
        if engine=='store':return StoreOnlyEngine()
        if self._engine_factory:return self._engine_factory(engine)
        if engine=='text':return TextOnlyEngine()
        raise DesktopError('本地模型已暂停，请配置云端 OCR。')

    def _import(self,root:Path,units:list[dict],engine_name:str,tasks:TaskManager,cancel:threading.Event,profile=None,accepted_job_id=None)->dict:
        _check_storage_folders(root)
        from .recoverable_tasks import import_note
        from src.db import connect,LIB_DB_NAME
        from src.ingest import Unit,ingest,sha256_of
        from src.library_lock import library_lock
        from src.jobs import create_job,finish_job
        engine=None;job_id=None;folders=[];staged=[];engines=[];embedder=None;failed_operation=False
        from src.business_pipeline import is_snapshot,start_accepted_job
        business=is_snapshot(profile)
        from .file_progress import FileProgress
        progress=FileProgress(tasks,root)
        with nullcontext() if business else library_lock(root,timeout=0):
            job_id=accepted_job_id or create_job(root,'ingest',engine=engine_name,params={'source':'electron','engine':engine_name,'scope':'selected','titles':[unit['title'] for unit in units],'processing':profile})
            if accepted_job_id:start_accepted_job(root,job_id)
            tasks.update(job_id=job_id,phase='copying');prepared=[];batch=uuid.uuid4().hex
            try:
                for index,unit in enumerate(units):
                    if cancel.is_set():break
                    folder=root/'consume'/f'gui-{batch[:8]}-{index+1}'
                    folder.mkdir(parents=True,exist_ok=False)
                    folders.append(folder)
                    (folder/'.shiliao-import-unit.json').write_text(json.dumps({'version':1,'title':unit['title']},ensure_ascii=False),encoding='utf-8')
                    files=[]
                    for file in unit['files']:
                        if cancel.is_set():break
                        if file.digest in unit.get('registered_hashes',[]):continue
                        if not tasks.checkpoint(file.task_file_id):continue
                        tasks.file_update(file.task_file_id,state='running',phase='copying')
                        destination=folder/file.relative
                        if not within(folder,destination):raise DesktopError('来源相对路径越界。')
                        destination.parent.mkdir(parents=True,exist_ok=True)
                        partial=destination.with_name(destination.name+'.partial')
                        staged.append((file.task_file_id,folder,destination,partial))
                        tasks.note(f'复制源文件：{file.path.name}')
                        copied=0;interrupted=False
                        with file.path.open('rb') as source,partial.open('wb') as output:
                            while True:
                                if not tasks.checkpoint(file.task_file_id):interrupted=True;break
                                chunk=source.read(1024*1024)
                                if not chunk:break
                                output.write(chunk);copied+=len(chunk);tasks.file_update(file.task_file_id,bytes_done=copied)
                        if interrupted:partial.unlink();continue # 只清理本次未完成副本，来源不变
                        if file.digest and sha256_of(partial)!=file.digest:
                            partial.unlink() # 仅删除本次生成的、未通过校验的副本；绝不触碰来源。
                            raise DesktopError(f'文件在预检后改变，请重新预检：{file.path.name}')
                        partial.replace(destination);files.append(destination)
                    if files:
                        body=unit.get('body_hashes')
                        attachments={file.digest for file in unit['files'] if file.digest not in body} if body is not None else None
                        prepared.append(Unit(unit['title'],files,new_document=bool(unit.get('independent')),
                            document_id=unit.get('document_id'),metadata=unit.get('metadata'),attachment_hashes=attachments))
                if cancel.is_set():
                    finish_job(root,job_id,'cancelled',note='复制阶段取消，外部来源保留。')
                    return {'cancelled':True,'job_id':job_id,'copied_units':len(prepared)}
                tasks.update(phase='loading',message='正在准备所选云端模型…' if profile else '准备资料入库')
                if business:
                    from src.business_pipeline import BusinessParser
                    engine=BusinessParser(root,profile,job_id=job_id,allowed_hashes=[digest for unit in units for digest in unit.get('body_hashes',[file.digest for file in unit['files']])],progress=progress)
                    engines=[engine];progress.attach_engines(engines)
                elif profile and any(self._needs_ocr(unit) for unit in units):
                    from src.processing import create_vision_pool
                    self.ocr_loaded=True
                    engines=create_vision_pool(profile,allow_upload=True)
                    progress.attach_engines(engines)
                    engine=engines[0];tasks.note(f'视觉解析：{engine.name} · {getattr(engine,"device","remote")} · {len(engines)} 路')
                else:engine=self._engine('text' if profile else engine_name)
                if business:
                    # Register only this task's private staging copies first.
                    # A pause must not sleep while this short library lock is held.
                    registration=StoreOnlyEngine();registration.allowed_hashes=set(engine.allowed_hashes or [])
                    if not tasks.checkpoint():
                        finish_job(root,job_id,'cancelled',note='登记前取消，原件保留。')
                        return {'cancelled':True,'job_id':job_id}
                    with progress.atomic_registration(),library_lock(root,timeout=60):
                        summary=ingest(root,registration,job_id=job_id,progress=progress,should_cancel=cancel.cancelled.is_set,
                            _locked=True,units=prepared,resume_doc_ids=[],register_only=True)
                    from src.business_pipeline import selected_file_ids
                    with closing(connect(root/LIB_DB_NAME)) as connection:
                        if any(unit.get('independent') for unit in units):
                            # A digest is globally unique, but it may belong to a
                            # different document by the time registration runs.
                            # Only successful records from this job, or an
                            # explicitly bound recovery document, are targets.
                            owned={row[0] for row in connection.execute("SELECT DISTINCT document_id FROM job_items WHERE job_id=? AND status='done' AND document_id IS NOT NULL",(job_id,))}
                            owned.update(unit['document_id'] for unit in units if unit.get('document_id'))
                            if len(owned)==1:tasks.update(document_id=next(iter(owned)))
                            targets=selected_file_ids(connection,list(engine.allowed_hashes))
                            target_files=[fid for fid in targets if connection.execute('SELECT document_id FROM files WHERE id=?',(fid,)).fetchone()[0] in owned]
                            covered={row[0] for fid in target_files for row in connection.execute('SELECT content_hash FROM files WHERE id=?',(fid,))}
                            if set(engine.allowed_hashes)-covered:
                                summary['failed_stages']=summary.get('failed_stages',0)+1
                                tasks.note('部分正文原件已属于其他文献或未登记，本任务未调用这些原件；请检查原任务或调整归组。')
                        else:target_files=selected_file_ids(connection,list(engine.allowed_hashes))
                    if engine_name!='store' and not cancel.cancelled.is_set():
                        from src.business_pipeline import process_registered_files
                        parsed=process_registered_files(root,engine,file_ids=target_files,progress=progress,
                            should_cancel=cancel.cancelled.is_set,job_id=job_id)
                        summary['processed']+=parsed['processed'];summary['failed_pages']+=parsed['failed_pages']
                        if parsed.get('ocr_deferred'):
                            summary.update(failed_stages=1,ocr_deferred=parsed['ocr_deferred'])
                        if parsed['cancelled']:summary['cancelled']=True
                else:
                    summary=ingest(root,engine,job_id=job_id,progress=progress,should_cancel=cancel.cancelled.is_set,_locked=True,units=prepared,resume_doc_ids=[],engines=engines or None,register_only=engine_name=='store')
                if not business or profile['config']['embedding']['enabled']:
                    progress.finish(register_only=engine_name=='store',cancelled=cancel.cancelled.is_set())
                if business and profile['config']['embedding']['enabled'] and not cancel.is_set():
                    from src.business_pipeline import embed_business,selected_file_ids
                    if engine:engine.close()
                    engines=[];engine=None
                    tasks.update(phase='embedding',message='按选定页范围生成跨页文本块…',completed=0,total=0)
                    result=embed_business(root,profile,job_id=job_id,file_ids=target_files,progress=progress,should_cancel=cancel.cancelled.is_set)
                    summary['embedding']=result
                    if result and result.get('failed_stages'):summary['failed_stages']=result['failed_stages']
                    if result and result.get('cancelled'):summary['cancelled']=True
                elif profile and not business and profile['vectorize'] and not cancel.is_set():
                    from src.processing import create_embedder,close_vision_pool
                    close_vision_pool(engines or [engine]);engines=[];engine=None
                    from src.vectors import embed_missing
                    tasks.update(phase='embedding',message='正文已保留，开始完整分块向量化…')
                    with readonly(root) as conn:ids=[row[0] for row in conn.execute('SELECT id FROM documents WHERE title IN ('+','.join('?' for _ in units)+')',tuple(unit['title'] for unit in units))]
                    try:
                        embedder=create_embedder(profile)
                        result={'embedded':0}
                        for row in tasks.snapshot().files:
                            if not row.get('file_id') or not tasks.checkpoint(row['id']):continue
                            from src import repo
                            with connect(root/LIB_DB_NAME) as conn:n=len(repo.missing_vector_pages(conn,embedder.name,file_ids=[row['file_id']]))
                            tasks.file_update(row['id'],phase='embed',state='running',total=n,completed=0,failed=0)
                            chunk=embed_missing(root,embedder,file_ids=[row['file_id']],batch=1,progress=progress,should_cancel=cancel.cancelled.is_set,job_id=job_id)
                            result['embedded']+=chunk['embedded']
                            tasks.file_update(row['id'],state='cancelled' if chunk['cancelled'] else 'done',phase='embed')
                            if cancel.cancelled.is_set():result['cancelled']=True;break
                        progress.persist(force=True)
                        summary['embedding']=result
                        if result.get('cancelled'):summary['cancelled']=True
                    except Exception as exc:
                        summary['embedding_error']=str(exc)[:500];summary['failed_stages']=1;tasks.note(f'向量化失败；已入库正文保留：{type(exc).__name__}')
                if business:progress.finish(register_only=engine_name=='store',cancelled=summary.get('cancelled',False))
                state='cancelled' if summary.get('cancelled') else 'partial' if summary.get('failed') or summary.get('failed_pages') or summary.get('failed_stages') else 'done'
                finish_job(root,job_id,state,note=import_note(summary))
                if state=='done' and not tasks.snapshot().total:
                    tasks.update(total=summary.get('processed',0),completed=summary.get('processed',0))
                if tasks.snapshot().pending_count:
                    return summary|{'job_id':job_id}
                return summary|{'job_id':job_id,'library':self.task_library_snapshot()}
            except BaseException as exc:
                failed_operation=True
                cancel.set() # 释放暂停中的上传回调，避免收尾等待锁死
                for row in tasks.snapshot().files:
                    if row['state'] not in {'cancelled','done','skipped'}:tasks.file_update(row['id'],state='partial' if row.get('file_id') else 'failed',message=str(exc)[:300])
                progress.persist(force=True)
                finish_job(root,job_id,'failed',note=str(exc)[:500]);raise
            finally:
                if embedder:embedder.close()
                from src.processing import close_vision_pool
                close_vision_pool(engines)
                if engine and engine not in engines and hasattr(engine,'close'):
                    try:engine.close()
                    except Exception:logging.getLogger('desktop').exception('engine cleanup failed')
                if not failed_operation and business and accepted_job_id:
                    for file_id,folder,destination,partial in staged:
                        if not (cancel.cancelled.is_set() or tasks.stopped_file(file_id)):continue
                        if folder.parent!=root/'consume' or not within(root,folder) or not (folder/'.shiliao-import-unit.json').is_file():continue
                        for path in (destination,partial):
                            try:
                                if within(folder,path):path.unlink(missing_ok=True)
                            except OSError as exc:tasks.note(f'取消后的暂存副本尚未清理：{exc}')
                for folder in folders:self._cleanup_folder(root,folder,tasks)

    @staticmethod
    def _cleanup_folder(root:Path,folder:Path,tasks:TaskManager):
        try:
            marker=folder/'.shiliao-import-unit.json'
            if folder.exists() and within(root/'consume',folder) and marker.is_file() and not any(path.is_file() and path!=marker for path in folder.rglob('*')):
                marker.unlink()
                for child in sorted((path for path in folder.rglob('*') if path.is_dir()),key=lambda path:len(path.parts),reverse=True):child.rmdir()
                folder.rmdir()
        except OSError as exc:tasks.note(f'空暂存目录未清理（入库成果不受影响）：{exc}')

    def resume(self,generation:str,engine_name:str,processing=None)->dict:
        _check_storage_folders(self._library(generation))
        if isinstance(processing,dict) and ('ingestion' in processing or 'resume_job_id' in processing):
            return self._resume_business(generation,engine_name,processing)
        from src.ingest import scan_consume
        with self._guard:
            root=self._library(generation)
            units=scan_consume(root)
            for unit in units:
                for file in unit.files:
                    if not within(root/'consume',file) or file.name.endswith('.partial'):raise DesktopError('consume 包含越界或未完成复制文件，请先检查暂存目录。')
            if engine_name not in {'text','cpu','profile'}:raise DesktopError('引擎无效。')
            from src.ingest import TEXT_EXTS, DOCX_EXTS
            needs_ocr=bool(self.task_library_snapshot(require_pending=True)['counts']['pending_ocr_pages'] or any(
                not any(file.suffix.lower() in TEXT_EXTS | DOCX_EXTS for file in unit.files)
                for unit in units))
            profile=self._processing(engine_name,processing,needs_ocr=needs_ocr)
            if engine_name=='cpu' and not self.ocr_status()['cpu_available']:raise DesktopError('本地模型已暂停，请配置云端 OCR。')
            if engine_name=='text' and needs_ocr:
                raise DesktopError('存在待 OCR 的图片／PDF，请配置并选择云端 OCR 续传。')
            def run(tasks,cancel):
                from src.ingest import ingest
                from src.jobs import create_job,finish_job
                from src.library_lock import library_lock
                with library_lock(root,timeout=0):
                    job_id=create_job(root,'ingest',engine=engine_name,params={'source':'electron','engine':engine_name,'scope':'resume','processing':profile})
                    tasks.update(job_id=job_id,phase='loading');engine=None;embedder=None;engines=[]
                    try:
                        if profile:
                            from src.processing import create_vision_pool,create_embedder
                            needs=self.task_library_snapshot(require_pending=True)['counts']['pending_ocr_pages'] or any(not any(file.suffix.lower() in {'.txt','.md','.docx'} for file in unit.files) for unit in units)
                            if needs:
                                engines=create_vision_pool(profile,allow_upload=True)
                                engine=engines[0]
                            else:engine=self._engine('text')
                        else:engine=self._engine(engine_name)
                        summary=ingest(root,engine,job_id=job_id,progress=Progress(tasks),should_cancel=cancel.is_set,_locked=True,engines=engines or None)
                        if profile and profile['vectorize'] and not cancel.is_set():
                            from src.processing import close_vision_pool
                            close_vision_pool(engines or [engine]);engines=[];engine=None
                            from src.vectors import embed_missing
                            tasks.update(phase='embedding',message='补齐当前向量空间的缺失向量…')
                            try:
                                embedder=create_embedder(profile);summary['embedding']=embed_missing(root,embedder,batch=1,progress=Progress(tasks),should_cancel=cancel.is_set,job_id=job_id)
                                if summary['embedding'].get('cancelled'):summary['cancelled']=True
                            except Exception as exc:summary['failed_stages']=1;summary['embedding_error']=str(exc)[:500]
                        state='cancelled' if summary.get('cancelled') else 'partial' if summary.get('failed') or summary.get('failed_pages') or summary.get('failed_stages') else 'done'
                        finish_job(root,job_id,state);return summary|{'job_id':job_id,'library':self.task_library_snapshot()}
                    except BaseException as exc:finish_job(root,job_id,'failed',note=str(exc)[:500]);raise
                    finally:
                        if embedder:embedder.close()
                        from src.processing import close_vision_pool
                        close_vision_pool(engines)
                        if engine and engine not in engines and hasattr(engine,'close'):
                            try:engine.close()
                            except Exception:logging.getLogger('desktop').exception('engine cleanup failed')
                        for folder in (root/'consume').iterdir():
                            if folder.is_dir():self._cleanup_folder(root,folder,tasks)
            return self.tasks.start_operation('ingest',run,generation=generation,queue=True,title='续传库内未完成步骤').json()

    def _resume_business(self,generation,engine_name,options,*,recovery=None):
        from .recoverable_tasks import import_note
        from src.business_pipeline import load_job_snapshot,accept_job,BusinessParser,embed_business,selected_file_ids,start_accepted_job
        from src.db import connect,LIB_DB_NAME
        from src.ingest import scan_consume,Unit,sha256_of
        from src.jobs import finish_job
        from src.library_lock import library_lock
        from .file_progress import FileProgress
        with self._guard:
            root=self._library(generation);original_id=options.get('resume_job_id')
            if original_id is not None:
                snapshot,params=load_job_snapshot(root,original_id)
                if not recovery and params.get('operation_kind') == 'reocr':
                    return self.retry_import(generation,original_id,{
                        'mode':'snapshot','remote_confirmed':options.get('remote_confirmed') is True})
                if recovery:snapshot=recovery['snapshot']
                if snapshot['services'] and options.get('remote_confirmed') is not True:raise DesktopError('请确认继续向原任务保存的服务发送剩余原件／正文。')
                hashes=recovery['hashes'] if recovery else params.get('source_hashes')
                if not hashes and params.get('resume_of'):
                    _,previous=load_job_snapshot(root,params['resume_of']);hashes=previous.get('source_hashes')
                if not isinstance(hashes,list) or not hashes or any(not isinstance(value,str) or not re.fullmatch('[a-f0-9]{64}',value) for value in hashes):
                    raise DesktopError('原任务没有可核验的原件范围，不能改为处理全库。')
            else:
                pending=bool(self.task_library_snapshot(require_pending=True)['counts']['pending_ocr_pages'])
                snapshot=None
                params={};hashes=None
            units=[];staged=[]
            for unit in scan_consume(root):
                selected=[]
                for file in unit.files:
                    if not within(root/'consume',file) or file.name.endswith('.partial'):continue
                    digest=sha256_of(file)
                    if hashes is None or digest in hashes:
                        selected.append(file);staged.append((file,digest))
                if selected:units.append(Unit(unit.title,selected))
            if original_id is None:
                needs=pending or any(not any(file.suffix.lower() in {'.txt','.md','.docx'} for file in unit.files) for unit in units)
                snapshot=self._processing(engine_name,options,needs_ocr=needs)
            with connect(root/LIB_DB_NAME) as conn:
                fids=selected_file_ids(conn,hashes) if hashes is not None else [row[0] for row in conn.execute('SELECT id FROM files')]
                rows=conn.execute('SELECT f.*,d.title FROM files f JOIN documents d ON d.id=f.document_id ORDER BY f.id').fetchall()
            if hashes is None:hashes=sorted({row['content_hash'] for row in rows if row['id'] in fids}|{digest for _,digest in staged})
            from src.business_pipeline import validate_library_ranges
            validate_library_ranges(root,snapshot,fids,[file for file,_ in staged])
            records=[{'id':uuid.uuid4().hex,'name':Path(row['file_path']).name,'title':row['title'],'digest':row['content_hash'],
                      'bytes':(root/row['file_path']).stat().st_size if (root/row['file_path']).is_file() else 0,'bytes_done':0,
                      'file_id':row['id'],'document_id':row['document_id'],'total':0,'completed':0,'state':'pending','phase':'queued'}
                     for row in rows if row['id'] in fids]
            records.extend({'id':uuid.uuid4().hex,'name':file.name,'title':file.stem,'digest':digest,'bytes':file.stat().st_size,
                            'bytes_done':file.stat().st_size,'file_id':None,'total':0,'completed':0,'state':'pending','phase':'queued'} for file,digest in staged)
            present={row['digest'] for row in records}
            missing=set(hashes or [])-present
            accepted={}
            def on_accept(task_id):
                with library_lock(root,timeout=60),closing(connect(root/LIB_DB_NAME)) as conn:
                    values={'source':'electron','scope':'resume','resume_of':original_id,'source_hashes':hashes,'task_id':task_id}
                    for key in ('logical_task_id','submission_id','titles','doc_ids','body_hashes'):
                        if key in params:values[key]=params[key]
                    if recovery:values['task_progress']={'lineage_id':recovery['lineage_id'],'parent_job_id':original_id,'retry_mode':recovery['mode']}
                    accepted['job_id']=accept_job(conn,params.get('operation_kind','ingest') if recovery else 'ingest',snapshot,
                        params=values,remember=original_id is None,update_index=bool(recovery and recovery['mode']=='current'))
                return {'job_id':accepted['job_id'],**{key:params[key] for key in ('logical_task_id','submission_id') if key in params}}
            def on_cancel_pending(_task_id,conn=None):
                finish_job(root,accepted['job_id'],'cancelled',note='排队期间取消，尚未处理续传来源；已受理的任务快照保留。',connection=conn)
            def run(context,cancel):
                from src.ingest import ingest
                with nullcontext():
                    job_id=accepted['job_id'];start_accepted_job(root,job_id)
                    progress=FileProgress(context,root)
                    engine=BusinessParser(root,snapshot,job_id=job_id,allowed_hashes=hashes,progress=progress)
                    progress.attach_engines([engine]);context.update(phase='processing')
                    try:
                        registration=StoreOnlyEngine();registration.allowed_hashes=set(hashes)
                        with progress.atomic_registration(),library_lock(root,timeout=60):
                            summary=ingest(root,registration,job_id=job_id,progress=progress,should_cancel=cancel.cancelled.is_set,
                                _locked=True,units=units,resume_doc_ids=[],register_only=True)
                        with closing(connect(root/LIB_DB_NAME)) as conn:targets=selected_file_ids(conn,hashes)
                        from src.business_pipeline import process_registered_files
                        parsed=process_registered_files(root,engine,file_ids=targets,progress=progress,
                            should_cancel=cancel.cancelled.is_set,job_id=job_id)
                        summary['processed']+=parsed['processed'];summary['failed_pages']+=parsed['failed_pages']
                        if parsed.get('ocr_deferred'):
                            summary.update(failed_stages=1,ocr_deferred=parsed['ocr_deferred'])
                        if parsed['cancelled']:summary['cancelled']=True
                        engine.close()
                        if snapshot['config']['embedding']['enabled'] and not cancel.cancelled.is_set():
                            context.update(phase='embedding',message='续传原任务选定范围的文本块…',completed=0,total=0)
                            result=embed_business(root,snapshot,job_id=job_id,file_ids=targets,progress=progress,should_cancel=cancel.cancelled.is_set)
                            summary['embedding']=result
                            if result and result.get('failed_stages'):summary['failed_stages']=result['failed_stages']
                            if result and result.get('cancelled'):summary['cancelled']=True
                        if missing:
                            summary['failed_stages']=summary.get('failed_stages',0)+1
                            context.note('部分原件尚未完整入库，请重新选择这些来源；不会从历史记录自动读取库外文件。')
                        state='cancelled' if summary.get('cancelled') else 'partial' if summary.get('failed') or summary.get('failed_pages') or summary.get('failed_stages') else 'done'
                        progress.finish(cancelled=summary.get('cancelled',False));finish_job(root,job_id,state,note=import_note(summary))
                        return summary|{'job_id':job_id,'library':self.task_library_snapshot()}
                    except BaseException as exc:
                        finish_job(root,job_id,'failed',note=str(exc)[:500]);raise
                    finally:engine.close()
            task_titles=params.get('titles') or list(dict.fromkeys(row['title'] for row in records if row.get('title')))
            task_title='、'.join(str(value) for value in task_titles[:3])[:500] or ('续传原任务' if original_id else '续传库内未完成步骤')
            return self.tasks.start_operation('ingest',run,generation=generation,queue=True,lane='cloud',title=task_title,
                files=records,pausable=True,on_accept=on_accept,on_cancel_pending=on_cancel_pending).json()

    def archive_job(self, generation, job_id, *, restore=False, confirm=None):
        from src.jobs import archive_jobs
        if type(restore) is not bool or (confirm is not None and
                (not isinstance(confirm,str) or not re.fullmatch('[0-9a-f]{64}',confirm))):
            raise DesktopError('任务归档参数无效。')
        with self._guard:
            root = self._library(generation)
            if any(row.get('job_id')==job_id and row['state'] not in self.tasks.TERMINAL and
                   row['library_generation']==generation for row in self.tasks.list(all_records=True)['rows']):
                raise DesktopError('任务仍在运行，请等待结束。')
            result=archive_jobs(root,job_id,restore=restore,confirm=confirm)
            return dict(generation=generation,job_id=job_id,restore=restore,
                        token=result['token'],changed=result['changed'])

    def history(self,generation:str,offset:int=0,limit:int=50,*,archived=False)->dict:
        from src.jobs import ARCHIVABLE_JOB
        from .recoverable_tasks import history_note
        if type(archived) is not bool:raise DesktopError('历史任务范围无效。')
        predicate='IS NOT NULL' if archived else 'IS NULL'
        root=self._library(generation)
        active_jobs={p['job_id'] for p in self.tasks.list(all_records=True)['rows'] if p['state'] not in self.tasks.TERMINAL and p['library_generation']==generation}
        with readonly(root) as conn:
            conn.execute("BEGIN")
            total=conn.execute(f"SELECT COUNT(*) FROM jobs WHERE archived_at {predicate} AND kind!='gui-submission'").fetchone()[0]
            rows=[dict(row) for row in conn.execute(f"""
                SELECT j.id,j.kind,j.status,j.engine,j.total_items,j.done_items,j.failed_items,j.skipped_items,
                       j.note,j.created_at,j.started_at,j.finished_at,h.summary AS params,
                       ({ARCHIVABLE_JOB}) AS can_archive
                FROM jobs j JOIN job_history h ON h.job_id=j.id
                WHERE j.archived_at {predicate} AND j.kind!='gui-submission' ORDER BY j.id DESC LIMIT ? OFFSET ?
            """,(min(100,max(1,limit)),max(0,offset)))]
            for row in rows:
                row['note']=history_note(row['note'])
                row['can_archive']=bool(row['can_archive'] and row['id'] not in active_jobs)
                row['interrupted']=row['status'] in {'pending','running'} and row['id'] not in active_jobs
                try:
                    params=json.loads(row.get('params') or '{}')
                    titles=params.get('titles') or []
                    doc_ids=params.get('doc_ids') or []
                    doc_ids=[id for id in doc_ids if type(id) is int and id>0]
                    if not titles and doc_ids:
                        marks=','.join('?' for _ in doc_ids)
                        titles=[value[0] for value in conn.execute(f'SELECT title FROM documents WHERE id IN ({marks}) ORDER BY id',doc_ids)]
                    row['title']='、'.join(str(value) for value in titles[:3])[:500]
                    row['logical_task_id']=params.get('logical_task_id')
                    row['submission_id']=params.get('submission_id')
                    row['document_id']=doc_ids[0] if len(set(doc_ids))==1 else None
                    business=params.get('model_business')
                    row['resumable']=bool(business and row['id'] not in active_jobs and (row['status'] in {'failed','partial','cancelled'} or row['interrupted']))
                    if params.get('task_progress',{}).get('split_children'):row['resumable']=False
                    if business:
                        row['destinations']=[{'role':role,'model':service['model'],'base_url':service['base_url']} for role,service in business['services'].items()]
                        row['engine']=' / '.join(str(service['model']) for service in business['services'].values() if service.get('model')) or '文本直接入库'
                    p=params.get('processing')
                    if p:
                        labels=[]
                        if p.get('vision'):labels.append(f"{p['vision']['adapter']} · {p['vision']['model']} · {p['vision'].get('device','remote')}")
                        if p.get('embedding') and (p.get('vectorize') or row['kind']=='embed'):labels.append(f"{p['embedding']['adapter']} · {p['embedding']['model']}")
                        row['engine']=' / '.join(labels) or row['engine']
                except (ValueError,KeyError,TypeError):pass
                row['params']=None # 列表不重复发送整批逐文件快照或模型配置
            return {'generation':generation,'total':total,'rows':rows}

    def documents(self,generation:str,offset:int=0)->dict:
        root=self._library(generation)
        with readonly(root) as conn:
            rows=[dict(row) for row in conn.execute('SELECT id,title,author,doc_type,page_count,ocr_status FROM documents ORDER BY id DESC LIMIT 50 OFFSET ?',(max(0,offset),))]
            return {'total':conn.execute('SELECT COUNT(*) FROM documents').fetchone()[0],'rows':rows}

    def _catalogue_read_cache(self,root,conn):
        """Bind derived status to the exact stable commit epoch of this read.

        Fresh connections alone cannot use PRAGMA data_version as a revision.
        Reuse the existing persistent read monitor and avoid caching if a write
        races the establishment of the read snapshot.
        """
        from .reader_service import _changes
        from .catalogue_service import _selected_space
        from .catalogue_query import MetadataCache
        before=_changes(self,root)['token']
        conn.execute('BEGIN')
        conn.execute('SELECT id FROM documents LIMIT 1').fetchone()
        after=_changes(self,root)['token']
        if before!=after:return None
        epoch=(after,_selected_space(conn))
        with self._guard:
            if getattr(self,'_catalogue_cache_epoch',None)!=epoch:
                self._catalogue_cache_epoch=epoch
                self._catalogue_cache=MetadataCache(epoch[1])
                self._catalogue_cache.epoch=after
            return self._catalogue_cache

    def catalogue(self,generation:str,query:dict,scope=None,offset=0,limit=50,sort='id',descending=False,*,cancel=None,sort_progress=False)->dict:
        from .catalogue_service import query_catalogue,validate
        def check_cancel():
            if cancel is not None and cancel.is_set():raise ReaderCancelled('全目查询已取消。')
        check_cancel()
        root=self._library(generation)
        validate(query,scope,offset,limit,sort)
        with readonly(root,cancel=cancel) as conn:
            cache=self._catalogue_read_cache(root,conn)
            from .search_analysis import AnalysisView
            analysis=AnalysisView(self,cache.epoch,query,conn) if cache is not None else None
            result=query_catalogue(conn,query,scope,offset,limit,sort,descending,metadata_cache=cache,analysis=analysis,
                                   check_cancel=check_cancel,sort_progress=sort_progress)
            check_cancel()
            return result|{'generation':generation}

    def reader_analysis(self,generation,params,*,cancel=None):
        from .reader_service import _changes
        from .search_analysis import read_analysis
        event=cancel if cancel is not None else threading.Event()
        def check():
            if event.is_set():raise ReaderCancelled('词次读取已取消。')
        root=self.root
        if root is None:raise DesktopError('请先打开资料库。')
        before=_changes(self,root)['token']
        with self.reader_connection(generation,cancel=event) as conn:
            conn.execute('SELECT id FROM documents LIMIT 1').fetchone()
            if before!=_changes(self,root)['token']:raise DesktopError('资料更新中，请刷新检索后重试统计。')
            result=read_analysis(self,conn,generation,before,params,check)
            check()
            if before!=_changes(self,root)['token']:raise DesktopError('资料库已更新，本次词次未提交，请刷新检索。')
            return result

    def catalogue_records(self,generation:str,ids:list[int])->dict:
        from .catalogue_service import bounded
        from .catalogue_query import hydrated_metadata
        if not isinstance(ids,list) or len(ids)>100 or any(type(id) is not int or id<1 for id in ids):raise DesktopError('文献清单无效。')
        root=self._library(generation)
        with readonly(root) as conn:
            cache=self._catalogue_read_cache(root,conn)
            docs=hydrated_metadata(conn,ids,cache)
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='catalogue_values'").fetchone():
                from src.catalogue_fields import document_values
                custom=document_values(conn,ids,brief=True)
                docs={key:dict(doc,customValues=custom.get(key,{})) for key,doc in docs.items()}
            return bounded({'generation':generation,'rows':[docs[id] for id in ids if id in docs]})

    def catalogue_page(self,generation:str,doc_id:int,page:int,query:dict,offset=0,version=None,*,cancel=None,identity=False)->dict:
        from .catalogue_service import read_page
        cancel=cancel if cancel is not None else threading.Event()
        def check_cancel():
            if cancel is not None and cancel.is_set():raise ReaderCancelled('读取已取消。')
        with self.reader_connection(generation,cancel=cancel) as conn:
            result=read_page(conn,doc_id,page,query,offset=offset,version=version,check_cancel=check_cancel,summary_only=identity)|{'generation':generation}
            if identity:
                from src.reader import page_identity
                result.update(page_identity(conn,doc_id,page))
            check_cancel()
            return result

    def detail(self,generation:str,job_id:int,offset:int=0,limit:int=50)->dict:
        from .recoverable_tasks import _params,history_note
        root=self._library(generation)
        with readonly(root) as conn:
            conn.execute("BEGIN")
            job=conn.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            if not job:raise DesktopError('作业不存在。')
            count=conn.execute('SELECT COUNT(*) FROM job_items WHERE job_id=?',(job_id,)).fetchone()[0]
            rows=[dict(row) for row in conn.execute('SELECT * FROM job_items WHERE job_id=? ORDER BY id LIMIT ? OFFSET ?',(job_id,min(100,max(1,limit)),max(0,offset)))]
            # The current pages may belong to a later edition or have been repaired.
            # A pre-016 log without a job ID is not evidence for this attempt.
            failures=[dict(row) for row in conn.execute("""
                SELECT DISTINCT document_id,page_no,'failed' AS ocr_status FROM ingest_log
                WHERE job_id=? AND action IN ('failed','reocr_failed') AND page_no IS NOT NULL
                ORDER BY document_id,page_no LIMIT 100""",(job_id,))]
            notes=[dict(row) for row in conn.execute("""
                SELECT action,detail,created_at FROM ingest_log
                WHERE job_id=? AND action IN ('failed','reocr_failed','embed_failed')
                ORDER BY id DESC LIMIT 100""",(job_id,))]
            job=dict(job)
            files=_params(job).get('file_progress') if job['status']=='partial' else None
            job['note']=history_note(job['note'],files)
            job['params']=None
            return {'generation':self.generation,'job':job,'total':count,'items':rows,'failed_pages':failures,'failure_notes':notes}
