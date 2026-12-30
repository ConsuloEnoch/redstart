"""水渠（Redstart）桌面端。当前入口为 Electron，以下为 Qt 历史实现说明。

设计基线是 Web 原型 v2，
按三个里程碑推进：

    M1 只读浏览   ← 当前
    M2 编辑（校对 / metadata / 书签真写库）
    M3 导入监控

与 CLI 的关系
-------------
``src/`` 业务层零 UI 依赖，GUI **直接 import 复用**，不走 subprocess、也不吃
``--json``。同仓同 venv 的条件下直接调用才能拿到：

* 匹配偏移量（朱笔高亮要按归一后的下标切原文，``--json`` 不返回偏移）；
* 真事务与真异常类型（M2 写库要靠这个）；
* 免去每次检索起一个 Python 进程的启动开销（本 venv 里 jieba + opencc 首载就近 1s）。

``--json`` 契约仍然保留，它服务的是**外部**脚本与 ``jq``，不是本 GUI。
"""
from __future__ import annotations

import sys
from pathlib import Path

#: 项目根——把 ``src`` 包挂上 sys.path，
#: 这样无论从哪个 cwd 启动 ``python -m gui`` 都能 import。
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

__all__ = ["ROOT"]
