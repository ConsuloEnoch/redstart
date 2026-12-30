"""Connection tests use generated documents and never open a user's library."""
from contextlib import closing,contextmanager
import logging
import hashlib
import shutil
import stat
import sqlite3
import threading
from pathlib import Path

from .db import init_library,connect,LIB_DB_NAME
from .model_access.contracts import ModelError,ProcessingCancelled
from .runtime_paths import temp_dir

_log=logging.getLogger('model-tests')
_fixture_locks={}
_fixture_locks_guard=threading.Lock()


@contextmanager
def _recoverable_directory(service,active):
    # Only a generated one-page fixture lives here. Connection config, API keys
    # and credentials are never serialized into this directory.
    identity=hashlib.sha256((service['id']+'\0'+service['revision']).encode()).hexdigest()
    with _fixture_locks_guard:lock=_fixture_locks.setdefault(identity,threading.Lock())
    while not lock.acquire(timeout=.1):
        if not active():raise ProcessingCancelled('连接测试已取消。')
    try:
        base=temp_dir()/'service-tests';folder=base/identity
        for path in (base,folder):
            if path.exists() and (path.is_symlink() or getattr(path.lstat(),'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)):
                raise ModelError('合成测试恢复目录不可用，请检查临时运行环境。')
        previous=service.get('test') or {}
        if previous.get('pending_recovery') is True and previous.get('tested_revision')==service['revision']:
            database=folder/'library'/LIB_DB_NAME;found=False
            if database.is_file():
                try:
                    with closing(connect(database)) as conn,closing(conn.cursor()) as cursor:
                        found=cursor.execute('SELECT 1 FROM parse_requests WHERE service_id=? LIMIT 1',(service['id'],)).fetchone() is not None
                except (sqlite3.Error,OSError):pass
            if not found:
                error=ModelError('合成测试恢复记录缺失，尚无法确认先前请求结果；未重新提交。请先核对服务端状态，或重新配置连接后测试。')
                error.inconclusive=True;error.pending_recovery=True
                raise error
        folder.mkdir(parents=True,exist_ok=True)
        try:yield folder
        except BaseException:raise
        else:
            try:shutil.rmtree(folder)
            except OSError:_log.warning('Completed generated model-test fixture cleanup failed',exc_info=True)
    finally:lock.release()


def _close_engine(engine):
    if engine is None:return
    try:engine.close()
    except Exception:
        _log.warning('Model-test engine cleanup failed',exc_info=True)


def _record_result(service,result):
    from .model_access.services import record_test_result
    try:
        result['service']=record_test_result(service['id'],result,expected_revision=service['revision'],
                                             cancelled=bool(result.get('cancelled')))
    except ModelError:result['configuration_changed']=True
    except Exception:
        _log.warning('Model-test result could not be recorded',exc_info=True)
        result['recording_failed']=True


def test_service(service,cancel=None):
    from .model_access.cloud_protocols import create_parser,create_raw_embedder,CloudLLM,ProtocolHTTPError
    result={'service_id':service['id'],'service_revision':service['revision'],
            'synthetic_only':True,'success':False}
    def active(*_args):return not bool(cancel and cancel.is_set())
    active.cancel_only=active
    engine=None
    try:
        if not active():raise ProcessingCancelled('连接测试已取消。')
        if service.get('paused') or service.get('legacy',{}).get('paused'):
            raise ModelError('本地模型已暂停，不能发起连接测试。')
        if service['type']=='llm':
            engine=CloudLLM(service,control=active)
            engine.chat([{'role':'user','content':'完全合成的模型连接测试，不含个人资料。请仅回复 OK。'}])
        elif service['type'] in {'multimodal_embedding', 'rerank'}:
            from .model_access.auxiliary_endpoints import test_auxiliary
            from .model_access.cloud_protocols import CloudHTTP
            from .model_access.services import service_capabilities
            engine = CloudHTTP(service, service_capabilities(service)['runtime_defaults'])
            result.update(test_auxiliary(service, engine, control=active))
        elif service['type']=='embedding':
            dimension=(service.get('capabilities') or {}).get('default_dimension')
            engine=create_raw_embedder(service,dimension,control=active)
            values=engine.raw(['完全合成的模型接口验收文字，不含个人资料。'],query=False)
            actual=len(values[0])
            result.update(actual_dim=actual,configured_dim=dimension,embedding={'actual_dim':actual,'configured_dim':dimension})
        elif service['type']=='ocr':
            import pymupdf
            from .ingest import ingest
            from .ocr.mock import MockEngine
            # Every OCR protocol keeps an unconfirmed submission. A protocol
            # without a status-query route must refuse another POST rather than
            # discard the record and pretend this is an unrelated fresh test.
            with _recoverable_directory(service,active) as folder:
                try:
                    root=folder/'library';conn,_=init_library(root);conn.close()
                    with closing(connect(root/LIB_DB_NAME)) as conn,closing(conn.cursor()) as cursor:
                        old=cursor.execute('SELECT file_path FROM files ORDER BY id LIMIT 1').fetchone()
                    if old:original=root/old[0]
                    else:
                        source=root/'consume'/'synthetic.pdf'
                        with pymupdf.open() as doc:
                            page=doc.new_page(width=500,height=220)
                            page.insert_text((25,75),'水渠云端接口合成测试',fontname='china-s',fontsize=24)
                            page.insert_text((25,125),'Synthetic table: A | B | 1 | 2',fontsize=14)
                            doc.save(source)
                        ingest(root,MockEngine(),register_only=True)
                        with closing(connect(root/LIB_DB_NAME)) as conn,closing(conn.cursor()) as cursor:
                            original=root/cursor.execute('SELECT file_path FROM files').fetchone()[0]
                    business={'ocr_mode':'auto','language':'ch','enable_table':True,'enable_formula':True,
                        'request_chunking':{'mode':'auto','pages_per_chunk':20}}
                    engine=create_parser(service,business,root,control=active,retry_vision=False)
                    engine.configure_file(original,[1])
                    parsed=engine.ocr_file_page(original,1)
                    result['parser']={'chars':len(parsed.text),'pages':1,'engine':engine.name}
                finally:
                    _close_engine(engine);engine=None
        else:raise ModelError('模型服务类型不支持连接测试。')
        if not active():raise ProcessingCancelled('连接测试已取消。')
        result['success']=True
        _record_result(service,result)
        return result
    except (ModelError,ProcessingCancelled) as exc:
        result['error']=str(exc)
        transient=isinstance(exc,ProtocolHTTPError) and (exc.uncertain or exc.network or exc.status in {429,500,502,503,504})
        if getattr(exc,'inconclusive',False) or transient:result['inconclusive']=True
        if getattr(exc,'pending_recovery',False):result['pending_recovery']=True
        if isinstance(exc,ProcessingCancelled):result['cancelled']=True
        if engine is not None and getattr(engine,'actual_dimension',None):
            result['actual_dim']=engine.actual_dimension
        _record_result(service,result)
        exc.public_result=result
        raise
    except Exception as exc:
        _log.exception('Model-test fixture preparation or execution failed')
        error=ModelError(f'模型连接测试准备或执行失败（{type(exc).__name__}），请检查本地临时资源或日志。')
        result['error']=str(error)
        _record_result(service,result)
        error.public_result=result
        raise error from None
    finally:
        _close_engine(engine)
