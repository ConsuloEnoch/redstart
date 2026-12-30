"""Parallel business orchestration remains bounded, scoped and cancellable."""
import threading
import time

from gui.tasks import TaskManager


def until(predicate):
    deadline=time.monotonic()+5
    while not predicate() and time.monotonic()<deadline:time.sleep(.005)
    assert predicate()


def test_cloud_capacity_fifo_and_cancel_are_task_scoped():
    manager=TaskManager(cloud_limit=2);gates=[threading.Event() for _ in range(5)];order=[];tasks=[]
    def runner(index):
        def run(context,cancel):
            order.append(index)
            while not gates[index].wait(.01):
                if not context.checkpoint():return {'cancelled':True}
            return {'value':index}
        return run
    try:
        for index in range(5):tasks.append(manager.start_operation('ingest',runner(index),queue=True,lane='cloud',pausable=True))
        until(lambda:len(order)==2)
        assert set(order)=={0,1}
        assert manager.list()['running_count']==2
        assert manager.list()['concurrency_limit']==2
        assert manager.list()['pending_count']==3
        manager.cancel(tasks[0].task_id)
        until(lambda:len(order)==3)
        assert set(order[:2])=={0,1} and order[2]==2 and manager.get(tasks[1].task_id).state=='running'
        manager.cancel(tasks[4].task_id)
        gates[1].set();until(lambda:len(order)==4)
        assert set(order[:2])=={0,1} and order[2:]==[2,3]
    finally:
        for gate in gates:gate.set()
        manager.cancel_and_wait(5)
    assert manager.get(tasks[4].task_id).state=='cancelled'
    assert manager.list()['running_count']==0


def test_pause_yields_slot_and_resume_waits_without_restarting_runner():
    manager=TaskManager(cloud_limit=1);entered=threading.Event();second_entered=threading.Event();finish_second=threading.Event();seen=[]
    def first(context,cancel):
        seen.append('first-start');entered.set()
        while not manager._signals[context.id].paused:time.sleep(.005)
        if not context.checkpoint():return {'cancelled':True}
        seen.append('first-finish');return {}
    first_task=manager.start_operation('ingest',first,lane='cloud',queue=True,pausable=True)
    assert entered.wait(2)
    def second_runner(_context,_cancel):
        seen.append('second-start')
        second_entered.set()
        finish_second.wait(3)
        return {}
    second=manager.start_operation('ingest',second_runner,lane='cloud',queue=True)
    try:
        manager.pause(first_task.task_id)
        until(lambda:manager.get(second.task_id).state=='running')
        assert second_entered.wait(2)
        assert manager.get(first_task.task_id).state=='paused'
        manager.resume_task(first_task.task_id)
        until(lambda:manager.get(first_task.task_id).state=='pending')
        assert seen==['first-start','second-start']
        finish_second.set();until(lambda:not manager.active)
        assert seen==['first-start','second-start','first-finish']
    finally:finish_second.set();manager.cancel_and_wait(5)


def test_paused_queued_cloud_job_does_not_block_other_jobs():
    manager=TaskManager(cloud_limit=1);gate=threading.Event();seen=[]
    first=manager.start_operation('ingest',lambda c,e:(gate.wait(3),{})[-1],lane='cloud',queue=True)
    paused=manager.start_operation('ingest',lambda c,e:(seen.append('resumed'),{})[-1],lane='cloud',queue=True,pausable=True)
    manager.pause(paused.task_id)
    third=manager.start_operation('ingest',lambda c,e:(seen.append('third'),{})[-1],lane='cloud',queue=True)
    gate.set();until(lambda:manager.get(third.task_id).state=='done')
    assert seen==['third']
    manager.resume_task(paused.task_id);until(lambda:not manager.active)
    assert seen==['third','resumed']


def test_writer_runs_while_first_cloud_job_is_paused_and_precedes_new_cloud_jobs():
    manager=TaskManager(cloud_limit=1)
    entered=threading.Event();at_checkpoint=threading.Event();writer=threading.Event();finish_writer=threading.Event()
    order=[]
    def cloud(context,cancel):
        entered.set();at_checkpoint.wait(5)
        if context.checkpoint():order.append('resumed')
        return {}
    first=manager.start_operation('ingest',cloud,lane='cloud',queue=True,pausable=True)
    try:
        assert entered.wait(2)
        manager.start_operation('ordinary-write',lambda *_:(writer.set(),finish_writer.wait(5),order.append('writer'),{})[-1],queue=True)
        manager.start_operation('ingest',lambda *_:order.append('next') or {},lane='cloud',queue=True)
        manager.pause(first.task_id);at_checkpoint.set()
        assert writer.wait(2) and manager.get(first.task_id).state=='paused'
        manager.resume_task(first.task_id)
        assert not order
        finish_writer.set();until(lambda:not manager.active)
        assert order[0]=='writer' and set(order[1:])=={'next','resumed'}
    finally:
        at_checkpoint.set();finish_writer.set();manager.cancel_and_wait(5)


def test_fragment_checkpoint_cannot_release_a_running_documents_exclusive_gate():
    from concurrent.futures import ThreadPoolExecutor
    manager=TaskManager(cloud_limit=1)
    running=threading.Event();fragment_waiting=threading.Event()
    yield_document=threading.Event();writer=threading.Event()
    def run(context,cancel):
        running.set()
        def fragment():
            until(lambda:manager._signals[context.id].paused)
            fragment_waiting.set()
            return context.checkpoint()
        with ThreadPoolExecutor(1) as pool:
            worker=pool.submit(fragment)
            yield_document.wait(5)
            context.checkpoint()
            worker.result(3)
        return {}
    task=manager.start_operation('ingest',run,lane='cloud',pausable=True)
    try:
        assert running.wait(2)
        manager.pause(task.task_id)
        manager.start_operation('ordinary-write',lambda *_:writer.set() or {},queue=True)
        assert fragment_waiting.wait(2)
        assert not writer.wait(.1)
        yield_document.set()
        assert writer.wait(2)
        manager.resume_task(task.task_id)
        until(lambda:not manager.active)
    finally:
        yield_document.set();manager.cancel_and_wait(5)


def test_cancel_file_while_resuming_waits_for_slot_stops_that_file_immediately():
    """A file stop must not wait behind another task's long network request."""
    manager=TaskManager(cloud_limit=1)
    entered=threading.Event();finish_second=threading.Event();cancel_observed=threading.Event();next_file=threading.Event()
    def first(context,cancel):
        entered.set()
        until(lambda:'first-file' in manager._signals[context.id].paused_files)
        assert not context.checkpoint('first-file')
        cancel_observed.set()
        if not context.checkpoint('next-file'):return {'cancelled':True}
        next_file.set()
        return {}
    first_task=manager.start_operation('ingest',first,lane='cloud',queue=True,pausable=True,
        files=[{'id':key,'state':'pending'} for key in ('first-file','next-file')])
    assert entered.wait(2)
    second=manager.start_operation('ingest',lambda c,e:(finish_second.wait(5),{})[-1],lane='cloud',queue=True)
    try:
        manager.pause(first_task.task_id,'first-file')
        until(lambda:manager.get(first_task.task_id).state=='paused' and manager.get(second.task_id).state=='running')
        manager.resume_task(first_task.task_id,'first-file')
        until(lambda:manager.get(first_task.task_id).state=='pending')
        manager.cancel(first_task.task_id,'first-file')
        assert cancel_observed.wait(1), 'file cancellation was blocked behind the unrelated running task'
        assert not next_file.is_set() and not finish_second.is_set()
        assert next(row for row in manager.get(first_task.task_id).files if row['id']=='first-file')['state']=='cancelled'
        finish_second.set();until(lambda:not manager.active)
        assert next_file.is_set() and manager.get(first_task.task_id).state=='done'
    finally:finish_second.set();manager.cancel_and_wait(5)


def test_finished_ocr_file_retires_pause_before_later_embedding_stage():
    manager=TaskManager(cloud_limit=1)
    entered=threading.Event();finish_ocr=threading.Event();checkpoint_passed=threading.Event();finish_task=threading.Event()
    def run(context,cancel):
        context.file_update('first-file',state='running',phase='ocr')
        entered.set();assert finish_ocr.wait(3)
        context.file_update('first-file',state='done',phase='ocr_complete')
        if not context.checkpoint('first-file'):return {'cancelled':True}
        checkpoint_passed.set();assert finish_task.wait(3)
        return {}
    task=manager.start_operation('ingest',run,lane='cloud',queue=True,pausable=True,
        files=[{'id':'first-file','state':'pending'},{'id':'next-file','state':'pending'}])
    assert entered.wait(2)
    try:
        manager.pause(task.task_id,'first-file')
        assert manager.get(task.task_id).files[0]['state']=='pausing'
        finish_ocr.set()
        assert checkpoint_passed.wait(1), 'a completed OCR phase retained its old file pause in the following stage'
        assert 'first-file' not in manager._signals[task.task_id].paused_files
        assert manager.get(task.task_id).files[0]['state']=='done'
        manager.pause(task.task_id,'first-file');manager.resume_task(task.task_id,'first-file')
        assert manager.get(task.task_id).files[0]['state']=='done'
        assert 'first-file' not in manager._signals[task.task_id].paused_files
        finish_task.set();until(lambda:not manager.active)
        assert manager.get(task.task_id).state=='done'
    finally:finish_ocr.set();finish_task.set();manager.cancel_and_wait(5)


def test_exclusive_write_never_overlaps_cloud_orchestration():
    manager=TaskManager(cloud_limit=2);cloud=threading.Event();writer=threading.Event();seen=[]
    first=manager.start_operation('ingest',lambda c,e:(seen.append('cloud'),cloud.wait(3),{})[-1],lane='cloud',queue=True)
    legacy=manager.start_operation('legacy',lambda c,e:(seen.append('writer'),writer.wait(3),{})[-1],queue=True)
    try:
        until(lambda:'cloud' in seen)
        assert 'writer' not in seen
        cloud.set();until(lambda:'writer' in seen)
        next_cloud=manager.start_operation('ingest',lambda c,e:(seen.append('next-cloud'),{})[-1],lane='cloud',queue=True)
        assert manager.get(next_cloud.task_id).state=='pending'
        writer.set();until(lambda:not manager.active)
        assert seen==['cloud','writer','next-cloud']
    finally:cloud.set();writer.set();manager.cancel_and_wait(5)


def test_acceptance_io_does_not_hold_the_progress_lock():
    manager=TaskManager(cloud_limit=2);io=threading.Lock();worker_owns=threading.Event();accept_started=threading.Event();done=threading.Event();accepted=[]
    def first(context,cancel):
        with io:
            worker_owns.set();assert accept_started.wait(2)
            context.note('进度仍能提交')
        return {}
    manager.start_operation('ingest',first,lane='cloud',queue=True)
    assert worker_owns.wait(2)
    def on_accept(id):
        accept_started.set()
        with io:accepted.append(id)
        return {'job_id':42}
    def submit():
        try:manager.start_operation('ingest',lambda c,e:{},lane='cloud',queue=True,on_accept=on_accept)
        finally:done.set()
    thread=threading.Thread(target=submit);thread.start()
    assert done.wait(3)
    thread.join();until(lambda:not manager.active)
    assert len(accepted)==1


def test_stop_during_admission_cancels_before_network_runner_and_can_restart():
    manager=TaskManager(cloud_limit=2);accept_entered=threading.Event();release=threading.Event();hook_entered=threading.Event();hook_release=threading.Event();ran=[];cancelled=[];submitted=[]
    def accept(id):accept_entered.set();assert release.wait(3);return {'job_id':42}
    def cancelled_hook(id):
        cancelled.append(id);hook_entered.set();assert hook_release.wait(3)
    def submit():submitted.append(manager.start_operation('ingest',lambda c,e:ran.append(True),lane='cloud',queue=True,on_accept=accept,on_cancel_pending=cancelled_hook))
    thread=threading.Thread(target=submit);thread.start();assert accept_entered.wait(2)
    stopped=[];stop=threading.Thread(target=lambda:stopped.append(manager.cancel_and_wait(5)));stop.start()
    until(lambda:manager._stopping_admissions==1)
    from gui.tasks import TaskBusyError
    import pytest
    with pytest.raises(TaskBusyError,match='停止'):manager.start_operation('ingest',lambda c,e:{},lane='cloud',queue=True)
    release.set();assert hook_entered.wait(2)
    assert stop.is_alive() and manager.active
    hook_release.set();thread.join(3);stop.join(3)
    assert not thread.is_alive() and not stop.is_alive()
    assert not ran and len(cancelled)==1 and submitted[0].state=='cancelled'
    assert not stopped[0].active_count
    next_task=manager.start_operation('ingest',lambda c,e:{},lane='cloud',queue=True)
    until(lambda:not manager.active)
    assert manager.get(next_task.task_id).state=='done'


def test_paused_source_owner_can_resume_while_two_waiters_yield_slots(tmp_path):
    from contextlib import ExitStack
    from src.library_lock import source_scope_lock,LibraryBusyError
    manager=TaskManager(cloud_limit=2);held=threading.Event();finish=threading.Event();body=[];samples=[]
    manager.subscribe(lambda state:samples.append(state.running_count))
    def run(context,cancel):
        with ExitStack() as scopes:
            try:scopes.enter_context(source_scope_lock(tmp_path,[1],control=context.checkpoint,timeout=0))
            except LibraryBusyError:
                with context.resource_wait():scopes.enter_context(source_scope_lock(tmp_path,[1],control=context.checkpoint))
            body.append(context.id)
            if not held.is_set():
                held.set()
                while not finish.is_set():
                    if not context.checkpoint():return {'cancelled':True}
                    time.sleep(.005)
        return {}
    first=manager.start_operation('ingest',run,lane='cloud',queue=True,pausable=True)
    assert held.wait(2)
    second=manager.start_operation('ingest',run,lane='cloud',queue=True,pausable=True)
    third=manager.start_operation('ingest',run,lane='cloud',queue=True,pausable=True)
    try:
        until(lambda:manager.get(second.task_id).phase==manager.get(third.task_id).phase=='resource_wait')
        manager.pause(first.task_id);until(lambda:manager.get(first.task_id).state=='paused')
        manager.resume_task(first.task_id);finish.set();until(lambda:not manager.active)
        assert len(body)==3 and body[0]==first.task_id
        assert all(manager.get(task.task_id).state=='done' for task in [first,second,third])
        assert max(samples)<=2
    finally:finish.set();manager.cancel_and_wait(5)
