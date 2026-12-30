"""任务公开数据类型；调度统一由 task_queue 的作用域队列管理。"""
from __future__ import annotations

from dataclasses import dataclass, field,fields


class TaskBusyError(RuntimeError):
    pass


@dataclass(frozen=True)
class TaskSnapshot:
    task_id: str | None
    state: str
    sequence: int
    completed: int
    total: int
    message: str
    kind: str = "probe"
    job_id: int | None = None
    library_generation: str | None = None
    phase: str = "idle"
    result: dict | None = None
    error: str | None = None
    failed_pages: int = 0
    logs: list[str] = field(default_factory=list)
    session_id: str = ""
    title: str = ""
    active_count: int = 0
    pending_count: int = 0
    pausable: bool = False
    files: list[dict] = field(default_factory=list)
    file_count: int = 0
    concurrency_limit: int = 1
    running_count: int = 0
    concurrency_mode: str = 'auto'
    concurrency_requested: int | None = None
    automatic_concurrency_limit: int = 1
    submission_id: str | None = None
    logical_task_id: str | None = None
    document_id: int | None = None
    control_error: str | None = None
    maintenance_detail: dict | None = None

    def json(self,file_offset=0) -> dict:
        data={item.name:getattr(self,item.name) for item in fields(self)}
        if self.maintenance_detail is None:
            data.pop("maintenance_detail")
        offset=max(0,int(file_offset));data['files']=self.files[offset:offset+100];data['file_count']=max(self.file_count,len(self.files));data['file_offset']=offset
        if any(row.get('unit')=='chunk' for row in self.files):data['progress_unit']='chunk'
        return data


from .task_queue import TaskManager
