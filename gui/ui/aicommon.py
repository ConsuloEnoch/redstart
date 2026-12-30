"""AI 两处共用的助手（这一版把 AI 一分为二之后抽出来的）。

分工变了，但共用的小工具没变：

* **AI 代检索**不再是一个子页，而是「全目 · 检索」子页里的一块
  （``ui/recallpanel.py``）——它与一般检索共用同一套范围（圈定 + 字段条件）
  与同一个出口（把词灌进检索框真跑），分成两页反而看不出范围是不是同一个；
* **AI 问答**成为独立顶级页（``ui/askpage.py``），它不依附检索。

两边都还要用同一套东西：调色板取色、提示标签、重新抛光、滚动容器、
检索词标签，以及把 LLM 异常翻成「下一步做什么」。放在这里是为了让两个页面
都能用而不必互相 ``import``（那会成环）。
"""
from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QScrollArea, QSizePolicy, QWidget,
)

from .. import theme
from . import widgets as W

#: 问题输入框（研究问题 / 提问）的统一高度
Q_H = 58

# 富文本区（代检索卡片里的 FTS 表达式说明、问答的答案区）**不走 QSS**，
# 颜色只能内联；但色值仍然只有一个来源 —— 照 theme.PALETTE 取。
INK_2 = theme.PALETTE["ink_2"]
ZHU = theme.PALETTE["zhu"]
WARN = theme.PALETTE["warn"]

#: 题名尾部的一层括注（责任者 / 来源站标注）
_TRAILING_PAREN = re.compile(r"\s*[（(][^（()）]*[)）]\s*$")


def short_title(title: str) -> str:
    """**显示用**短题名：反复掐掉尾部的括注。

    库里从外部拖来的题名往往一层套一层::

        示例文集 (示例作者) (修订版)

    整条印出来就把一行占满，真要看的东西（页码、出版者）全被挤出去。
    掐到没有尾括注为止 → ``示例文集``。
    **只用于显示**：引注串与 tooltip 一律用原题名，短名不影响引用准确性。
    """
    short = str(title or "").strip()
    while True:
        cut = _TRAILING_PAREN.sub("", short).strip()
        if not cut or cut == short:      # 掐不动了 / 别把题名掐空
            break
        short = cut
    return short or str(title or "")


def lab(text: str) -> QLabel:
    """表单小标签（弱化色）。"""
    label = QLabel(text)
    label.setProperty("role", "muted")
    return label


def rich(text: str) -> QLabel:
    """会解析 HTML 的提示标签 —— 粗体写 ``<b>``，**不要写 Markdown 的星号**。

    ``QLabel`` 默认是 ``Qt.AutoText``，认 HTML 标签但不认 Markdown：写成
    ``**文献**`` 的结果是屏幕上**原样印出四个星号**（出图里一眼看得见，
    断言读文本永远发现不了）。这里显式声明 ``RichText``，免得正文里偶然
    出现一个 ``<`` 就让整段退回纯文本、把标签也印出来。
    """
    label = W.hint(text)
    label.setTextFormat(Qt.RichText)
    return label


def repolish(widget: QWidget) -> None:
    """改过 ``setProperty`` 之后必须重新抛光，否则 QSS 不会重算（M4-B 坑 22）。"""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def scroller(inner: QWidget) -> QScrollArea:
    """竖滚容器（不出横向条）。"""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setWidget(inner)
    return area


def term_chips(terms: list[str]) -> QWidget:
    """一排检索词标签。**静态**——所以是 QLabel 不是 QPushButton。

    做成按钮就得可点；不可点的按钮是骗人（配置页那些 chip 是真能点的，
    用的是 ``QPushButton[chip="true"]``；这里用 ``QLabel[chip="term"]``）。
    """
    box = QWidget()
    row = QHBoxLayout(box)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    for t in terms:
        chip = QLabel(str(t))
        chip.setProperty("chip", "term")
        chip.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        row.addWidget(chip)
    row.addStretch(1)
    return box


def gate_text(setup: dict) -> str:
    """前置条件卡片的文案：说清「缺什么」与「去哪儿补」。"""
    if setup.get("error"):
        return (f"配置读不出来：{setup['error']}　"
                "AI 要读 <库>/config.toml 拿模型与 key，"
                "文件坏着就无从下手——先去配置页看看能不能重读。")
    return (str(setup.get("reason") or "AI 需要先配置 LLM。")
            + "　AI 代检索与问答都要调模型，缺 key 时不会降级成别的功能"
              "（全文检索不用模型，那是另一回事）。")


def llm_error_hint(message: str) -> str:
    """把 LLM 异常翻成「下一步做什么」。

    只对**能识别**的几类给专门文案，其余原样透出——猜错的护理比不护理更糟
    （用户会照着错的建议去改一个没坏的东西）。
    """
    low = message.lower()
    if "401" in low or "403" in low or "unauthorized" in low or "invalid api key" in low:
        return f"认证失败（{message}）：key 不对或已失效，去配置页重填。"
    if "timeout" in low or "timed out" in low:
        return f"调用超时（{message}）：模型服务没在超时时间内返回，可以重试或调大 timeout。"
    if "connection" in low or "network" in low or "resolve" in low:
        return f"连不上模型服务（{message}）：检查网络与 base_url。"
    if "未配置 api key" in message or "apikey" in low:
        return f"{message}　去配置页填写，或设置环境变量。"
    return f"LLM 调用失败：{message}"
