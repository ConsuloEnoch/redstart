"""旧任务导入的兼容别名；活动宿主已经改为 Electron。"""
from gui.tasks import TaskBusyError, TaskManager, TaskSnapshot
__all__ = ["TaskBusyError", "TaskManager", "TaskSnapshot"]
