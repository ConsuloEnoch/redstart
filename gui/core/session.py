"""会话状态：当前库、当前查询、圈定范围、引注风格。

刻意做成 Qt-free 的纯数据类：状态是「谁都能读、只有明确入口能改」的东西，
塞进窗口类里就会变成哪都能顺手改的全局变量。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .library import Library

#: 检索模式（与 ``textnorm.build_match`` 的 mode 一一对应）
MODES: tuple[tuple[str, str], ...] = (
    ("or", "任一命中（OR）"),
    ("all", "全部命中（AND）"),
    ("near", "邻近共现（NEAR）"),
)

MODE_LABELS: dict[str, str] = dict(MODES)


@dataclass
class Session:
    """一次运行期间的界面状态。"""

    library: Library
    query: str = ""
    mode: str = "or"
    #: NEAR 模式的词距窗口。**必须与会话一起走**：AI 代检索那条链路上
    #: ``aisearch.NEAR_WINDOW`` 固定是 10，而检索页默认 5 —— 代检索把词灌回
    #: 检索页时若不把它一起带过来，「界面上印的 FTS 表达式」与「实际跑的检索」
    #: 就会用两个不同的窗口（看着都对，结果不一样）。
    near: int = 5
    #: 圈定文献（对齐 CLI 浏览循环的「先圈范围再提问」；检索时作为 doc_ids 传下去）
    scope: list[int] = field(default_factory=list)
    #: 引注风格；None = 交给 ``cite.py`` 的默认
    cite_style: str | None = None
    #: 最近一次检索耗时（毫秒）——「变慢可见」靠它
    last_query_ms: int | None = None
    #: 圈定文献的题名缓存（范围条要显示书名，别再查库）
    scope_titles: dict[int, str] = field(default_factory=dict)

    # ---------- 库忙 ----------

    @property
    def busy(self):
        """库忙闸门。放在 ``Library`` 上（它描述的是**库**这个资源），
        Session 只做转发，界面从 Session 取一个稳定入口。"""
        return self.library.busy

    # ---------- 范围 ----------

    def in_scope(self, doc_id: int) -> bool:
        return doc_id in self.scope

    def add_scope(self, doc_id: int, title: str = "") -> bool:
        """圈入一部；已在圈内返回 False（调用方据此决定要不要重搜）。"""
        if doc_id in self.scope:
            return False
        self.scope.append(doc_id)
        if title:
            self.scope_titles[doc_id] = title
        return True

    def remove_scope(self, doc_id: int) -> bool:
        if doc_id not in self.scope:
            return False
        self.scope.remove(doc_id)
        self.scope_titles.pop(doc_id, None)
        return True

    def clear_scope(self) -> None:
        self.scope.clear()
        self.scope_titles.clear()

    def scope_label(self) -> str:
        """范围条文案。未圈定要说清「在全部 N 部上检索」，别留白。"""
        if not self.scope:
            return "未圈定 · 在全部文献上检索"
        names = [self.scope_titles.get(i, f"#{i}") for i in self.scope]
        shown = "、".join(names[:3])
        more = f" 等 {len(names)} 部" if len(names) > 3 else ""
        return f"已圈定 {len(names)} 部：{shown}{more}"

    # ---------- 查询 ----------

    def mode_label(self) -> str:
        if self.mode == "near":
            return f"邻近共现（NEAR {self.near}）"
        return MODE_LABELS.get(self.mode, self.mode)

    def apply_terms(self, terms: list[str], mode: str = "or",
                    near: int | None = None) -> None:
        """把外来的检索词灌进会话（AI 代检索「用这轮词去检索」走这里）。

        集中一个入口，是为了让「near 跟着 mode 一起变」这件事只有一个实现。
        """
        self.query = " ".join(terms)
        self.mode = mode or "or"
        if near:
            self.near = int(near)
