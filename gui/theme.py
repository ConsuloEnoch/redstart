"""主题：纸 · 墨 · 朱。

设计令牌（M5-A）：
**纸·墨·朱——克制、可读、档案级的检索工作台。**

四条硬约束：

1. **主操作色是墨，不是朱。** 朱降级为「激活 / 已选 / 命中 / 危险」标记色。
   主按钮是墨底白字；朱只出现在「当前选中」「命中高亮」「聚焦」「危险」四处。
   色彩一多，「朱笔」的隐喻就废了 —— 所以朱的用法有 allowlist，冒烟会扫。
2. **对比度**：正文 / 次级 / 朱三档都要过 WCAG AA（4.5:1）。``CONTRAST`` 是
   **算出来的**（``contrast()``），不是抄来的 —— 改色它自己跟着变，不会说一套写一套。
3. **本模块不 import Qt** —— 只吐字符串。这样「配色有没有跑偏」可以在
   没有 GUI 的环境里被断言，QSS 也能被 diff。
4. **颜色只有一个来源。** QSS 里的每一个 ``#RRGGBB`` 都必须能在 ``PALETTE`` 里
   找到出处（冒烟用正则扫，见 smoke 的裸色归零断言）。派生色由 ``mix()`` 算，
   不手抄。

字体分三档：界面无衬线（Noto Sans SC）/ 档案衬线（Noto Serif SC）/ 数字与标识等宽。
三者都随包分发（``gui/assets/fonts/``），**不下载 webfont** ——
单机工具不该因为断网就变样。
"""
from __future__ import annotations

from typing import Final

# ---------------------------------------------------------------- 颜色工具
#
# 三个纯函数，Qt-free —— 所以「这颜色是怎么来的」既能在没有 GUI 的环境里被
# 断言，也能被直接读懂。


def _srgb_to_lin(v: float) -> float:
    """sRGB 分量 → 线性光（WCAG 对比度用）。"""
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


def _lin_to_srgb(v: float) -> float:
    return v * 12.92 if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def _channels(hex_color: str) -> tuple[int, int, int]:
    s = hex_color.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def mix(fg: str, bg: str, t: float) -> str:
    """把 ``fg`` 以比例 ``t`` 混进 ``bg``，返回 ``#RRGGBB``。

    ``t`` 是 **fg 的占比**：``t=0`` 全是 bg，``t=1`` 全是 fg。

    ⚠ **混在 sRGB（伽马编码）空间，不是线性光空间。** 这是刻意的，也是唯一
    说得通的选择：设计工具里的「8% 淡色」都是按 8 位通道插值算的
    （``mix(zhu, paper, .08)`` 得到 ``#F6EBE7``，与设计稿示意的淡朱一致）；
    若按线性光插值会得到偏灰的 ``#F7F1EE``，比设计稿淡一大截。
    **读代码的人容易默认「线性插值 = 线性光」，所以这句话必须写在这儿。**
    """
    fr, fg_, fb = _channels(fg)
    br, bg_, bb = _channels(bg)
    ch = (round(br + (fr - br) * t),
          round(bg_ + (fg_ - bg_) * t),
          round(bb + (fb - bb) * t))
    return "#{:02X}{:02X}{:02X}".format(*ch)


def contrast(fg: str, bg: str) -> float:
    """WCAG 对比度比值（1.0 ~ 21.0）。"""
    def lum(h: str) -> float:
        r, g, b = (v / 255 for v in _channels(h))
        return (0.2126 * _srgb_to_lin(r)
                + 0.7152 * _srgb_to_lin(g)
                + 0.0722 * _srgb_to_lin(b))
    a, b2 = lum(fg), lum(bg)
    hi, lo = max(a, b2), min(a, b2)
    return (hi + 0.05) / (lo + 0.05)


# ---------------------------------------------------------------- 设计令牌

#: **设计稿的七个基准色，逐字照搬。** 改这里之前先改设计稿。
#: 冒烟逐字断言这七行 —— 它们是「令牌有没有被悄悄改动」的唯一凭据。
SPEC: Final[dict[str, str]] = {
    "paper":    "#FBFAF7",   # 纸  —— 窗口底
    "surface":  "#FFFFFF",   # 白  —— 卡片 / 输入框 / 主按钮上的字
    "ink":      "#1A1A1A",   # 墨  —— 正文 / 主按钮底
    "grey":     "#5C5C5C",   # 灰  —— 次级文字
    "hairline": "#E5E1D7",   # 发丝 —— 分隔线 / 网格线
    "border":   "#D0CCBE",   # 强边 —— 组件轮廓
    "zhu":      "#C0392B",   # 朱  —— 激活 / 已选 / 命中 / 危险
}

#: 调色板。**键名一个都没改**（10+ 个页面直接按名取色），只换取值 + 补派生色。
#: 改任何一个都要回来重核 ``CONTRAST``（它是算出来的，所以会自动跟着变）。
PALETTE: Final[dict[str, str]] = {
    # 底
    "paper":      SPEC["paper"],
    "paper_deep": mix(SPEC["ink"], SPEC["paper"], 0.04),    # 表头 / 分区 / 静态 chip 底
    "surface":    SPEC["surface"],
    # 墨
    "ink":        SPEC["ink"],
    "ink_2":      SPEC["grey"],
    "ink_3":      mix(SPEC["ink"], SPEC["paper"], 0.45),    # 占位 / 禁用
    "rule":       SPEC["border"],       # **强边**：组件轮廓（按钮/输入/卡片/表格外框）
    "rule_soft":  SPEC["hairline"],     # **发丝**：分隔线（栏线/网格线/顶栏底边）
    # 朱
    "zhu":        SPEC["zhu"],
    "zhu_soft":   mix(SPEC["zhu"], SPEC["paper"], 0.08),    # 命中高亮底
    "zhu_line":   mix(SPEC["zhu"], SPEC["paper"], 0.35),    # 命中高亮描边
    # 语义
    "ok":         "#2F6B4F",
    "warn":       "#8A5A16",
    "warn_soft":  mix("#8A5A16", SPEC["paper"], 0.10),
    "warn_line":  mix("#8A5A16", SPEC["paper"], 0.30),      # 警示徽章描边
    # 图（必须与语义三色同值 —— catalogpage 的覆盖度列直接读它们）
    "cover_full": "#2F6B4F",
    "cover_part": "#8A5A16",
    "cover_low":  mix(SPEC["ink"], SPEC["paper"], 0.45),    # == ink_3
    # 主按钮（墨底）
    "on_dark":    SPEC["surface"],                          # 墨底上的字
    "ink_hover":  mix(SPEC["surface"], SPEC["ink"], 0.12),  # 白 12% 混进墨 → 提亮一档
}
#: 注：**没有 ``zhu_hover``**。主按钮已是墨底，朱不再做填充色，也就没有「朱底 hover」；
#: 曾经的裸色 ``#963026`` 随之消失，不需要一个替换令牌。别「顺手补上」。

#: 对比度（对 paper 底，WCAG 值）。**算出来的**：色值一改它自己跟着变，
#: 不存在「注释里写着 5.4、实际色值早就掉了」这种事。
CONTRAST: Final[dict[str, float]] = {
    "ink": round(contrast(PALETTE["ink"], PALETTE["paper"]), 1),      # 正文
    "ink_2": round(contrast(PALETTE["ink_2"], PALETTE["paper"]), 1),  # 次级
    "zhu": round(contrast(PALETTE["zhu"], PALETTE["paper"]), 1),      # 朱
}
# ⚠ 只放**文字色**。``zhu_soft`` / ``paper_deep`` 这类底色不许进来 ——
# 冒烟断言 ``all(v >= 4.5)``，底色必然拉不过。

#: 字体栈：界面 / 档案正文 / 等宽。随包 Noto 排最前，其后是系统回落
#: （见 ``ui/fonts.py``：``load_system_fonts()`` 先注册 ``BUNDLED_FONTS``）。
FONT_UI = ('"Noto Sans SC", "Source Han Sans SC", "Microsoft YaHei UI", '
           '"Segoe UI", "PingFang SC", sans-serif')
FONT_SERIF = ('"Noto Serif SC", "Source Han Serif SC", "Songti SC", '
              '"SimSun", Georgia, serif')
FONT_MONO = '"Cascadia Mono", "Consolas", "SFMono-Regular", monospace'

#: 字阶（设计令牌的 5 级 + 空态）。``role`` → (字体族, 字号 px, 字重)。
#: **只作文档与冒烟对表**：QSS 里各 role 的字号是手写的，
#: 但冒烟按这张表逐条核对 QSS，所以两者不会分叉。
#:
#: ⚠ ``Noto Sans SC`` 没有 SemiBold 命名实例，写 600 会吸附到 Medium(500)——
#: 所以无衬线一档只用 400 / 500，层级交给**字号 + 颜色 + 衬线/无衬线对比**。
TYPE: Final[dict[str, tuple[str, int, int]]] = {
    "h1":        (FONT_SERIF, 28, 600),   # 页面标题（Noto Serif SC SemiBold 28/34）
    "h2":        (FONT_SERIF, 22, 600),   # 区组标题（22/30）
    "body":      (FONT_SERIF, 15, 400),   # 史料正文（行高 1.75，只能进 HTML）
    "cardtitle": (FONT_UI,    13, 500),   # 卡片小标题（Noto Sans SC Medium 13/20）
    "label":     (FONT_UI,    13, 400),   # 界面标签与按钮文字
    "caption":   (FONT_UI,    12, 400),   # 辅助说明（12/18）
    "mono":      (FONT_MONO,  12, 400),   # 数字与标识（表格里的 ID / 页码 / 计数）
    "empty":     (FONT_SERIF, 20, 400),   # 空态标题
}

#: 史料正文的行高。QSS **不支持** ``line-height``，所以它只能由
#: ``highlight_html()`` 包一层 ``<div style="line-height:…">`` 落到 QTextBrowser 上。
BODY_LINE_HEIGHT = "175%"



def qss() -> str:
    """整个应用的样式表。

    刻意不用 qproperty-* 之类的进阶写法：QSS 的兼容性陷阱比它省下的代码多，
    能用盒模型表达的一律用盒模型。

    **颜色一个来源**：下面每个 ``{{c[...]}}`` 都能在 ``PALETTE`` 里找到，
    没有裸 ``#RRGGBB``（冒烟用正则扫，见 smoke 的「裸色归零」断言）。

    **强边 vs 发丝**——两者别混用，判据是「它是轮廓还是分隔」：

    * ``rule``（强边 ``#D0CCBE``）= **组件轮廓**：按钮 / 输入框 / 卡片 / 表格外框 /
      对话框 / 弹层 / QTextBrowser / 进度条外框 / RoundCard / 徽章。
    * ``rule_soft``（发丝 ``#E5E1D7``）= **分隔线**：栏线 / 网格线 / 顶栏与状态栏的
      贴边线 / ``QFrame[role=rule|vrule]`` / QSplitter 手柄。
    """
    c = PALETTE
    return f"""
/* ---------- 全局 ---------- */
QWidget {{
    background: {c['paper']};
    color: {c['ink']};
    font-family: {FONT_UI};
    font-size: 13px;
}}
QToolTip {{
    background: {c['ink']};
    color: {c['paper']};
    border: none;
    padding: 4px 8px;
}}

/* ---------- 顶栏 ---------- */
#TopBar {{
    background: {c['surface']};
    border-bottom: 1px solid {c['rule_soft']};
}}
/* 品牌标记，**不属于内容字阶**（内容里的页面标题是 role="h1" 28px）。
   它是「窗外的那块匾」，比任何内容都小一号才不喧宾夺主。 */
#AppTitle {{
    font-family: {FONT_SERIF};
    font-size: 17px;
    font-weight: 600;
    letter-spacing: 1px;
}}
#LibPath {{
    color: {c['ink_2']};
    font-family: {FONT_MONO};
    font-size: 11px;
}}
#TopStats {{
    color: {c['ink_2']};
    font-size: 12px;
}}
#TopStats b {{
    color: {c['ink']};
    font-family: {FONT_MONO};
}}

/* ---------- 主导航（选中项 = 朱字 + 朱下边） ---------- */
#MainNav QPushButton {{
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    padding: 7px 16px 6px 16px;
    color: {c['ink_2']};
    font-size: 13px;
    font-weight: 500;
}}
#MainNav QPushButton:hover {{ color: {c['ink']}; }}
#MainNav QPushButton:checked {{
    color: {c['zhu']};
    border-bottom: 2px solid {c['zhu']};
    font-weight: 500;
}}

/* ---------- 子页签（选中 = 白底 + 强边 + 朱字） ----------
   与主导航同一套「激活=朱」的语言，但形状不同：主导航是下划线，
   子页签是描边药丸 —— 两处叠在一起时能一眼分出层级。 */
#SubNav QPushButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 3px;
    padding: 4px 12px;
    color: {c['ink_2']};
    font-size: 12px;
}}
#SubNav QPushButton:hover {{ background: {c['rule_soft']}; }}
#SubNav QPushButton:checked {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    color: {c['zhu']};
    font-weight: 500;
}}

/* ---------- 按钮 ----------
   **主按钮是墨底白字**（设计稿的「检索」）。朱不再是填充色——
   它只负责「激活 / 已选 / 命中 / 危险」，见下方 :checked 与 badge。 */
QPushButton {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    padding: 5px 12px;
    color: {c['ink']};
    font-weight: 500;
}}
QPushButton:hover {{ border-color: {c['ink_2']}; }}
QPushButton:pressed {{ background: {c['paper_deep']}; }}
QPushButton:disabled {{ color: {c['ink_3']}; border-color: {c['rule_soft']}; }}
/* 主操作：墨底白字 */
QPushButton[accent="true"] {{
    background: {c['ink']};
    border-color: {c['ink']};
    color: {c['on_dark']};
    font-weight: 500;
}}
QPushButton[accent="true"]:hover {{ background: {c['ink_hover']}; }}
QPushButton[accent="true"]:disabled {{
    background: {c['rule']};
    border-color: {c['rule']};
    color: {c['ink_3']};
}}
/* 开关式按钮的「已选」（如阅览器的「已书签」）：白底 + 强边 + 朱字。
   设计稿里这一态就是这么画的 —— flat + checkable 画不出选中（见 README 坑 18），
   所以必须有一条自己的规则。 */
QPushButton:checked {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    color: {c['zhu']};
    font-weight: 500;
}}
QPushButton[flat="true"] {{
    background: transparent;
    border: none;
    color: {c['ink_2']};
    padding: 3px 8px;
    font-weight: 400;
}}
QPushButton[flat="true"]:hover {{ color: {c['zhu']}; }}
QPushButton[flat="true"]:checked {{ color: {c['zhu']}; }}
/* 可点的标签块（配置页的「模板可用字段」）。
   用 flat 会让它看着像静态文字 —— 没人会去点一段文字，所以这里给个明确的
   标签外观（浅底 + 描边），hover 转朱砂。 */
QPushButton[chip="true"] {{
    background: {c['paper_deep']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    padding: 2px 7px;
    color: {c['ink_2']};
    font-family: {FONT_MONO};
    font-size: 11px;
    font-weight: 400;
}}
QPushButton[chip="true"]:hover {{
    border-color: {c['zhu']};
    color: {c['zhu']};
}}
/* 折叠区的标题按钮（widgets.Collapsible 挂 role="collapsible"）。
   不在这儿写内联样式表，是为了让「颜色只有一个来源」这条规矩不漏一处。 */
QToolButton[role="collapsible"] {{
    background: transparent;
    border: none;
    font-weight: 500;
    padding: 2px 0;
    color: {c['ink']};
}}
QToolButton[role="collapsible"]:hover {{ color: {c['zhu']}; }}

/* ---------- 输入 ---------- */
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit, QTextEdit {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    padding: 5px 8px;
    selection-background-color: {c['zhu_soft']};
    selection-color: {c['ink']};
}}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{
    border-color: {c['zhu']};
}}
QLineEdit[readOnly="true"] {{ background: {c['paper_deep']}; color: {c['ink_2']}; }}
QComboBox::drop-down {{ border: none; width: 18px; }}
QComboBox QAbstractItemView {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    selection-background-color: {c['zhu_soft']};
    selection-color: {c['ink']};
}}
/* 数字输入框：**不画步进箭头**。控件侧已经 setButtonSymbols(NoButtons)
   （见 widgets.Spin），这里是兜底——Windows 11 的原生样式把 up/down 画成
   两个**横向并排的实心三角方框**（fusion / windowsvista / Windows 都是纵向
   叠放），而离屏冒烟跑的正是 fusion，永远复现不了那个观感，所以干脆把子控件
   宽度归零，别让将来漏网的 QSpinBox 又长出那对箭头。 */
QSpinBox::up-button, QSpinBox::down-button {{ width: 0px; border: none; }}

/* ---------- 表格：只用发丝横线，不做斑马纹（影印目录感） ---------- */
QTableWidget, QTableView {{
    background: {c['surface']};
    alternate-background-color: {c['surface']};
    border: 1px solid {c['rule']};
    gridline-color: {c['rule_soft']};
    selection-background-color: {c['zhu_soft']};
    selection-color: {c['ink']};
}}
QTableWidget::item, QTableView::item {{ padding: 3px 6px; }}
/* 表头是**结构**不是内容：字号小一号、次级墨色、Medium 一档。
   ⚠ 这里写的是 500 而不是 600 —— Noto Sans SC 没有 SemiBold 命名实例，
   600 会静默吸附到 Medium（见 fonts.VAR_WEIGHT_OK）。写 600 不会报错，
   只会让人以为「加粗失效了」。 */
QHeaderView::section {{
    background: {c['paper_deep']};
    border: none;
    border-bottom: 1px solid {c['rule_soft']};
    border-right: 1px solid {c['rule_soft']};
    padding: 5px 6px;
    color: {c['ink_2']};
    font-size: 12px;
    font-weight: 500;
}}
QTableView QTableCornerButton::section {{ background: {c['paper_deep']}; border: none; }}

/* ---------- 进度条：墨色进度 + 发丝轨 ---------- */
QProgressBar {{
    background: {c['rule_soft']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    text-align: center;
    color: {c['ink_2']};
    font-size: 11px;
}}
QProgressBar::chunk {{
    background: {c['ink']};
    border-radius: 2px;
    margin: 1px;
}}
/* 终态三色：完成→墨绿、停止→灰、失败→琥珀。
   `run` 是导入页用的「进行中」态（导出页用空串），两者都回落到上面的墨块，
   这里显式写出来是为了让「有意为之」与「漏写规则」在 diff 里分得开。 */
QProgressBar[state="run"]::chunk {{ background: {c['ink']}; }}
QProgressBar[state="done"]::chunk {{ background: {c['ok']}; }}
QProgressBar[state="cancel"]::chunk {{ background: {c['ink_3']}; }}
QProgressBar[state="fail"]::chunk {{ background: {c['warn']}; }}
QProgressBar[state="partial"]::chunk {{ background: {c['warn']}; }}

/* ---------- 档案正文（史料原文 / 引注串 / 检索片段） ----------
   设计令牌的「史料正文阅读 15 / 行高 1.75」。衬线 + 大一号字号 = 读起来像在读东西。
   ⚠ **QSS 没有 line-height**，行高只能由 HTML 承担（theme.highlight_html 外层
   包了 <div style="line-height:175%">）。所以下面这些规则只管字体与字号。 */
QPlainTextEdit[role="archive"], QTextBrowser[role="archive"] {{
    background: {c['surface']};
    color: {c['ink']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    font-family: {FONT_SERIF};
    font-size: 15px;
}}
QLabel[role="archive"] {{
    background: transparent;
    color: {c['ink']};
    font-family: {FONT_SERIF};
    font-size: 15px;
}}

/* ---------- 日志视图（导入实时日志 / 备份输出） ---------- */
QPlainTextEdit[role="log"] {{
    background: {c['surface']};
    color: {c['ink_2']};
    font-family: {FONT_MONO};
    font-size: 11px;
    border: 1px solid {c['rule']};
}}
/* 出错态：配置页的模板预览渲染不出来时用（朱砂只用于「命中/当前/危险」） */
QPlainTextEdit[state="err"] {{
    border-color: {c['zhu']};
    color: {c['zhu']};
}}

/* ---------- AI 轮次时间线（M4-C） ----------
   一轮一张卡：左边一条竖线表示状态。**状态必须看得见**——「零命中」与「还没跑」
   在界面上一模一样的话，用户会以为程序卡住了（这是 M4-B 坑 20 的同族问题：
   状态要靠样式表达，不能只靠文字）。 */
#RoundCard {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    border-left: 3px solid {c['rule']};
    border-radius: 3px;
}}
#RoundCard[state="pending"] {{ border-left-color: {c['ink_3']}; }}
#RoundCard[state="running"] {{ border-left-color: {c['zhu_line']}; }}
#RoundCard[state="hit"]     {{ border-left-color: {c['ok']}; }}
#RoundCard[state="miss"]    {{ border-left-color: {c['warn']}; }}
/* aborted 用 ink_3 而不是 rule：与进度条的 cancel 态同色 ——
   「用户主动停下」在整套界面里是同一个灰。 */
#RoundCard[state="aborted"] {{ border-left-color: {c['ink_3']}; }}
QLabel[role="roundno"] {{
    background: {c['paper_deep']};
    border: 1px solid {c['rule']};
    border-radius: 9px;
    color: {c['ink_2']};
    font-family: {FONT_MONO};
    font-size: 11px;
    padding: 0 5px;
}}
/* 检索词 chip：**静态展示**，所以做成标签而不是按钮 ——
   做成按钮就得可点，不可点的按钮是骗人（配置页那些是真能点的，用 chip="true"）。 */
QLabel[chip="term"] {{
    background: {c['paper_deep']};
    border: 1px solid {c['rule_soft']};
    border-radius: 3px;
    color: {c['ink']};
    font-family: {FONT_MONO};
    font-size: 11px;
    padding: 1px 6px;
}}
QLabel[role="roundfts"] {{
    background: {c['paper_deep']};
    border: 1px solid {c['rule_soft']};
    border-radius: 3px;
    color: {c['ink_2']};
    font-family: {FONT_MONO};
    font-size: 11px;
    padding: 3px 6px;
}}
/* 问答的回答区（只读正文）。字号与「史料正文」同级 15px ——
   它读起来就该像在读东西。注意这里用的是 **QTextBrowser**：回答里的 [n] 要做成
   可点锚，而 anchorClicked 只有它有。QSS 的选择器按**类名精确匹配**、不认父类，
   所以它得单独写一行，不能指望 role="archive" 那条覆盖它。 */
QTextBrowser[role="answer"] {{
    background: {c['surface']};
    color: {c['ink']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    padding: 6px 8px;
    font-family: {FONT_SERIF};
    font-size: 15px;
}}
/* 出处清单：**两行一条的引注串**，属于「档案文本」→ 衬线。
   ⚠ 行高是 task 里写死的 SRC_ROW_H（askpage.py），改这里的字号就要回去改它，
   否则第二行会被裁掉而断言全绿 —— 冒烟的 M26b 就是钉这件事的。 */
QListWidget[role="sources"] {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    font-family: {FONT_SERIF};
    font-size: 15px;
}}

/* ---------- 滚动条：细、不抢戏 ---------- */
QScrollBar:vertical {{
    background: transparent; width: 10px; margin: 0;
}}
QScrollBar::handle:vertical {{
    background: {c['rule']}; border-radius: 5px; min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{ background: {c['ink_3']}; }}
QScrollBar:horizontal {{
    background: transparent; height: 10px; margin: 0;
}}
QScrollBar::handle:horizontal {{
    background: {c['rule']}; border-radius: 5px; min-width: 30px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------- 状态栏 ---------- */
#StatusBar {{
    background: {c['surface']};
    border-top: 1px solid {c['rule_soft']};
    color: {c['ink_2']};
    font-size: 12px;
}}
#StatusBar QLabel[muted="true"] {{ color: {c['ink_3']}; }}

/* ---------- 卡片 / 分区 ---------- */
#Card {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    border-radius: 4px;
}}

/* ---------- 字阶（设计令牌五级 + 空态） ----------
   层级靠**三件事**共同表达，缺一不可：字号、衬线/无衬线对比、字重。
   ⚠ 无衬线一档只用 400/500：Noto Sans SC 没有 SemiBold 命名实例，
   写 600 会静默吸附到 Medium，看起来像「加粗失效」。 */
QLabel[role="h1"] {{
    font-family: {FONT_SERIF};
    font-size: 28px;
    font-weight: 600;
}}
QLabel[role="h2"] {{
    font-family: {FONT_SERIF};
    font-size: 22px;
    font-weight: 600;
}}
QLabel[role="cardtitle"] {{
    font-family: {FONT_UI};
    font-size: 13px;
    font-weight: 500;
    color: {c['ink']};
}}
QLabel[role="empty"] {{
    font-family: {FONT_SERIF};
    font-size: 20px;
    color: {c['ink_2']};
}}
QLabel[role="muted"] {{ color: {c['ink_2']}; font-size: 12px; }}
QLabel[role="hint"] {{ color: {c['ink_3']}; font-size: 12px; }}
QLabel[role="mono"] {{ font-family: {FONT_MONO}; font-size: 12px; }}
QLabel[role="warn"] {{ color: {c['warn']}; }}
QLabel[role="danger"] {{ color: {c['zhu']}; }}

/* ---------- 徽章 ---------- */
QLabel[badge="soft"] {{
    background: {c['paper_deep']};
    border: 1px solid {c['rule']};
    border-radius: 3px;
    padding: 1px 6px;
    color: {c['ink_2']};
    font-size: 11px;
}}
/* 「已选 / 命中」类徽章：朱底朱字。这是朱的**允许用法之一**（激活语义），
   不是装饰 —— 冒出第三个地方用朱底，就该问一句它到底是哪个语义。 */
QLabel[badge="zhu"] {{
    background: {c['zhu_soft']};
    border: 1px solid {c['zhu_line']};
    border-radius: 3px;
    padding: 1px 6px;
    color: {c['zhu']};
    font-size: 11px;
    font-weight: 500;
}}
QLabel[badge="warn"] {{
    background: {c['warn_soft']};
    border: 1px solid {c['warn_line']};
    border-radius: 3px;
    padding: 1px 6px;
    color: {c['warn']};
    font-size: 11px;
}}

/* ---------- 分隔线（发丝，不是强边） ---------- */
QFrame[role="rule"] {{ background: {c['rule_soft']}; max-height: 1px; border: none; }}
QFrame[role="vrule"] {{ background: {c['rule_soft']}; max-width: 1px; border: none; }}

/* ---------- 通用浮层 ---------- */
QDialog {{ background: {c['paper']}; }}
QMenu {{
    background: {c['surface']};
    border: 1px solid {c['rule']};
    padding: 4px;
}}
QMenu::item {{ padding: 5px 22px 5px 12px; }}
QMenu::item:selected {{ background: {c['zhu_soft']}; color: {c['ink']}; }}
QCheckBox, QRadioButton {{ spacing: 6px; }}
QSplitter::handle {{ background: {c['rule_soft']}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
"""


def highlight_html(text: str, query: str, *, max_chars: int = 4000) -> str:
    """把 ``text`` 渲染成带朱笔 ``<mark>`` 的 HTML 片段（Qt-free，可断言）。

    Qt 的 ``QTextBrowser`` 只吃 HTML 子集，所以不用 CSS class，
    直接内联样式——``<style>`` 块在部分 Qt 版本里会被忽略。

    两件事在 HTML 里做而不是在 QSS 里做：

    * **行高 1.75**（``BODY_LINE_HEIGHT``）—— QSS **没有** ``line-height``，
      写进去会被静默忽略。史料正文的行距是设计令牌明写的「行高一·七五」，
      只能靠外层 ``<div>`` 承担，所以这里统一包一层。
    * **高亮三色**——QTextBrowser 里的富文本不走 QSS，颜色只能内联；
      但仍从 ``PALETTE`` 取，否则「颜色只有一个来源」这条规矩会因为
      「渲染器换了」而悄悄破掉（下次改主题就漏这两处）。
    """
    from html import escape

    from .core.highlight import spans

    text = text or ""
    truncated = len(text) > max_chars
    body = text[:max_chars]
    # 截断后再算区间：免得算出一堆落在可见范围之外的高亮
    hits = spans(body, query)
    if not hits:
        out = escape(body).replace("\n", "<br>")
    else:
        pieces: list[str] = []
        cursor = 0
        for start, end in hits:
            if start < cursor:                       # 理论上不会发生，防一手
                continue
            pieces.append(escape(body[cursor:start]).replace("\n", "<br>"))
            pieces.append(
                f'<span style="background:{PALETTE["zhu_soft"]};'
                f'color:{PALETTE["zhu"]};'
                f'border-bottom:1px solid {PALETTE["zhu_line"]};">'
                f"{escape(body[start:end])}</span>")
            cursor = end
        pieces.append(escape(body[cursor:]).replace("\n", "<br>"))
        out = "".join(pieces)
    if truncated:
        out += (f'<br><span style="color:{PALETTE["ink_3"]};">'
                f"……（本页仅显示前 {max_chars} 字）</span>")
    return f'<div style="line-height:{BODY_LINE_HEIGHT};">{out}</div>'
