"""Synthetic connection-test cancellation stays a cancelled desktop task."""
import time

from gui.desktop_service import DesktopService
from gui.tasks import TaskManager
from src.model_access import services
from src.model_access.contracts import ProcessingCancelled


def test_connection_test_cancel_preserves_public_result_instead_of_failed_task(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    saved=services.save_service({'id':'cancelled-probe','name':'Synthetic probe','type':'embedding',
        'provider':'custom','protocol':'openai-compatible','model':'synthetic-model',
        'base_url':'http://127.0.0.1:9999/v1'})
    def cancelled(service,cancel):
        error=ProcessingCancelled('连接测试已取消。')
        error.public_result={'service_id':service['id'],'service_revision':service['revision'],
            'synthetic_only':True,'success':False,'cancelled':True}
        raise error
    monkeypatch.setattr('src.service_test.test_service',cancelled)
    tasks=TaskManager();desktop=DesktopService(tasks)
    started=desktop.model_service_test(saved['id'])
    deadline=time.monotonic()+3
    while tasks.get(started['task_id']).state not in tasks.TERMINAL and time.monotonic()<deadline:time.sleep(.01)
    result=tasks.get(started['task_id'])
    assert result.state=='cancelled' and result.error is None
    assert result.result['service_id']==saved['id']
    assert result.result['service_revision']==saved['revision'] and result.result['cancelled']


def test_cancel_during_verified_probe_metadata_commit_keeps_task_and_durable_result_consistent(tmp_path,monkeypatch):
    import numpy as np
    from src.model_access import cloud_protocols
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    saved=services.save_service({'id':'completed-probe','name':'Synthetic probe','type':'embedding',
        'provider':'custom','protocol':'openai-compatible','model':'synthetic-model',
        'base_url':'http://127.0.0.1:9999/v1'})
    class Raw:
        def raw(self,*args,**kwargs):return np.asarray([[1.0,0.0,0.0]])
        def close(self):pass
    monkeypatch.setattr(cloud_protocols,'create_raw_embedder',lambda *args,**kwargs:Raw())
    tasks=TaskManager();desktop=DesktopService(tasks)
    original=services.record_test_result
    def cancel_during_commit(*args,**kwargs):
        tasks.cancel(tasks.snapshot().task_id)
        return original(*args,**kwargs)
    monkeypatch.setattr(services,'record_test_result',cancel_during_commit)
    started=desktop.model_service_test(saved['id'])
    deadline=time.monotonic()+3
    while tasks.get(started['task_id']).state not in tasks.TERMINAL and time.monotonic()<deadline:time.sleep(.01)
    result=tasks.get(started['task_id'])
    assert result.state=='done' and result.result['success']
    persisted=services.get_service(saved['id'])['test']
    assert persisted['success'] and not persisted.get('cancelled')
