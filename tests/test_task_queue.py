import threading,time
import pytest
from gui.tasks import TaskManager
from test_desktop_service import service,plan,finish

def wait_until(condition):
    end=time.monotonic()+10
    while not condition() and time.monotonic()<end:time.sleep(.01)
    assert condition()

def test_write_fifo_read_preflight_and_aggregate_state():
    manager=TaskManager();gate=threading.Event();order=[]
    first=manager.start_operation('ingest',lambda ctx,cancel:(gate.wait(5),order.append('first'),{})[-1],queue=True)
    second=manager.start_operation('ingest',lambda ctx,cancel:(order.append('second'),{})[-1],queue=True)
    assert second.state=='pending'
    preview=manager.start_operation('preflight',lambda ctx,cancel:{'readonly':True},lane='read',queue=True)
    wait_until(lambda:manager.get(preview.task_id).state=='done')
    assert manager.active and manager.snapshot().active_count==2
    assert manager.get(first.task_id).state=='running'
    gate.set();wait_until(lambda:not manager.active);assert order==['first','second']

def test_cancel_waiting_task_never_executes():
    manager=TaskManager();gate=threading.Event();ran=[]
    manager.start_operation('ingest',lambda c,e:(gate.wait(5),{})[-1],queue=True)
    pending=manager.start_operation('ingest',lambda c,e:(ran.append(True),{})[-1],queue=True)
    assert manager.cancel(pending.task_id).state=='cancelled'
    gate.set();wait_until(lambda:not manager.active);assert not ran

def test_can_prepare_and_submit_two_batches_without_changing_library(tmp_path):
    desktop,manager=service(tmp_path);gate=threading.Event()
    manager.start_operation('ingest',lambda c,e:(gate.wait(5),{})[-1],queue=True)
    sources=[tmp_path/'first.txt',tmp_path/'second.txt']
    for source in sources:source.write_text(source.stem,encoding='utf-8')
    ids=[]
    for source in sources:
        response=desktop.plan_start([{'path':str(source),'kind':'file'}],desktop.generation)
        wait_until(lambda:manager.get(response['task_id']).state=='done')
        p=manager.get(response['task_id']).result['plan'];submitted=desktop.import_start(p['id'],desktop.generation,[{'id':p['units'][0]['id'],'title':source.stem}],'text');ids.append(submitted['task_id'])
    assert all(manager.get(id).state=='pending' for id in ids)
    gate.set();wait_until(lambda:not manager.active)
    assert desktop.snapshot()['counts']['documents']==2 and all(source.is_file() for source in sources)


def test_running_job_not_marked_interrupted_by_newer_preflight(tmp_path):
    from src.jobs import create_job
    desktop,manager=service(tmp_path);gate=threading.Event()
    job=create_job(desktop.root,'ingest',engine='text')
    def run(context,cancel):context.update(job_id=job);gate.wait(5);return {}
    manager.start_operation('ingest',run,generation=desktop.generation,queue=True)
    wait_until(lambda:any(p['job_id']==job for p in manager.list()['rows']))
    preview=manager.start_operation('preflight',lambda c,e:{},lane='read',queue=True)
    wait_until(lambda:manager.get(preview.task_id).state=='done')
    assert desktop.history(desktop.generation)['rows'][0]['interrupted'] is False
    gate.set();wait_until(lambda:not manager.active)


@pytest.mark.parametrize('mode',['task','file','paused','all'])
def test_pending_cancel_hook_runs_once_without_starting_runner(mode):
    manager=TaskManager();gate=threading.Event();entered=threading.Event();ran=[];cancelled=[]
    def blocker(context,cancel):entered.set();gate.wait(5);return {}
    manager.start_operation('probe',blocker,queue=True)
    assert entered.wait(2)
    pending=manager.start_operation('ingest',lambda c,e:ran.append(True),queue=True,pausable=True,
        files=[{'id':'file','state':'pending'}],on_accept=lambda id:{'job_id':42},
        on_cancel_pending=lambda id:cancelled.append(id))
    try:
        if mode=='paused':manager.pause(pending.task_id)
        if mode=='file':manager.cancel(pending.task_id,'file')
        elif mode=='all':manager.cancel_and_wait(timeout=.01)
        else:manager.cancel(pending.task_id)
        manager.cancel(pending.task_id)
        assert manager.get(pending.task_id).state=='cancelled'
        assert manager.get(pending.task_id).job_id==42
        assert cancelled==[pending.task_id] and not ran
    finally:gate.set();wait_until(lambda:not manager.active)
    assert cancelled==[pending.task_id] and not ran


def test_pending_cancel_hook_is_disarmed_when_runner_starts():
    manager=TaskManager();gate=threading.Event();entered=threading.Event();hooks=[]
    def run(context,cancel):entered.set();gate.wait(5);return {'cancelled':cancel.cancelled.is_set()}
    task=manager.start_operation('ingest',run,on_cancel_pending=lambda id:hooks.append(id))
    assert entered.wait(2)
    try:manager.cancel(task.task_id)
    finally:gate.set();wait_until(lambda:not manager.active)
    assert manager.get(task.task_id).state=='cancelled' and not hooks


def test_exit_preserves_durable_queue_without_running_cancel_hooks():
    manager = TaskManager(cloud_limit=1)
    gate, started = threading.Event(), threading.Event()
    calls = []
    def blocker(context, cancel):
        started.set()
        gate.wait(5)
        return {}
    manager.start_operation('probe', blocker, queue=True)
    assert started.wait(2)
    try:
        specs = [dict(task_id=str(n), job_id=n, kind='embed', generation='test',
                      title='queued', logical_task_id=str(n), submission_id='test',
                      document_id=n, file_count=1, describe=lambda: [],
                      runner=lambda *args: calls.append('run'),
                      on_cancel_pending=lambda *args: calls.append('cancel'))
                 for n in range(1, 301)]
        manager.start_durable_batch(specs)
        assert manager.snapshot().pending_count == 300
        manager.pause('2')
        assert manager.snapshot().pending_count == 299
        manager.stop_admissions()
        manager.interrupt_waiting_documents()
        assert manager.snapshot().pending_count == 0
        assert manager.snapshot().active_count == 1
        assert not calls
    finally:
        gate.set()
        manager.cancel_and_wait()
    assert not calls and not manager.active
