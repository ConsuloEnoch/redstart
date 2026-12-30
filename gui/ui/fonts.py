"""字体引导：显式把中文字体喂给 Qt。

**为什么需要这一步**：``QT_QPA_PLATFORM=offscreen``（无头冒烟与自动出图）下
Qt 不加载系统字体库，``QFontDatabase.families()`` 直接返回空集——
于是截出来的图全是豆腐块，看着像「渲染崩了」，其实只是没字体。

真实桌面运行时系统字体本来就在，这一层是幂等的无害兜底（加载失败静默跳过，
少一个字体不该让程序起不来）。

随包字体（M5-A）
----------------
设计令牌要求标题与正文用 **Noto Serif SC**、界面用 **Noto Sans SC**。
它们**随包分发**（``gui/assets/fonts/``，见那儿的 README 与 OFL.txt），
而不是只写 CSS 字体栈：没装 Noto 的机器会静默回落到宋体/雅黑，
观感全变而断言全绿 —— 「离线、换机器、离屏出图都得长一样」是本项目的硬约束。
所以 ``BUNDLED_FONTS`` 排在 ``FONT_FILES`` **前面**。

⚠ 两份都是**可变字体**（只有一根 ``wght`` 轴），``addApplicationFont`` 只注册到
一个 face，``font-weight: 600`` 有可能被静默忽略（按 400 渲染）。
定性工具是 ``gui/tools/probe_varfont.py``，结论落在 ``VAR_WEIGHT_OK``。
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtGui import QFont, QFontDatabase

#: 随包字体所在目录（``gui/assets/fonts``）。
_ASSETS_FONTS = Path(__file__).resolve().parents[1] / "assets" / "fonts"

#: 随包字体。**先于系统字体加载**，保证族名解析到我们分发的这一份。
#: 缺文件时静默跳过（例如用户只拿了代码没拿大文件）。
BUNDLED_FONTS: tuple[Path, ...] = (
    _ASSETS_FONTS / "NotoSansSC-VF.ttf",
    _ASSETS_FONTS / "NotoSerifSC-VF.ttf",
)

#: 设计令牌点名的两个族名（冒烟据此断言「打包真的生效了」）。
BUNDLED_FAMILIES: tuple[str, ...] = ("Noto Sans SC", "Noto Serif SC")

#: 按用途排的中文字体文件。跨平台都列上，命中不了就跳过。
FONT_FILES: tuple[str, ...] = (
    # Windows
    r"C:\Windows\Fonts\msyh.ttc",       # 微软雅黑 —— 界面无衬线
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simsun.ttc",     # 宋体 —— 正文（影印排印质感）
    r"C:\Windows\Fonts\simhei.ttf",     # 黑体 —— 重标题
    r"C:\Windows\Fonts\simkai.ttf",     # 楷体 —— 引文
    r"C:\Windows\Fonts\consola.ttf",    # Consolas —— 数字与标识
    # macOS
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Menlo.ttc",
    # Linux（常见路径，找不到就算了）
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
)

#: 变体字重是否可用 —— **由 ``gui/tools/probe_varfont.py`` 的实测结论填充**。
#: True = QSS ``font-weight`` 能区分 400/600（字重可以留在样式表里）；
#: False = 只保留字号/颜色/衬线对比，或改由 ``apply_weight()`` 程序化施加。
#:
#: **实测结论（2026-09-13，本机 offscreen）**：三份 Noto 路径全部有效 → True。
#: 探针把「史料长编 1937」渲染成图并比像素哈希，400 与 600 三路全不同：
#:
#:   | 族 | setWeight | setVariableAxis | QSS font-weight |
#:   |---|---|---|---|
#:   | Noto Serif SC | ✓ | ✓ | ✓ |
#:   | Noto Sans SC  | ✓ | ✓ | ✓ |
#:
#: 原因：``QFontDatabase.styles()`` 把 VF 的**命名实例**暴露成了 styles ——
#: Serif = ExtraLight/Light/Regular/**Medium/SemiBold**/Bold/Black，
#: Sans  = Thin/Light/DemiLight/Regular/**Medium**/Bold/Black。
#: 于是 Qt 能按名字找到 SemiBold，不必依赖变体轴。
#:
#: ⚠ **一个必须记住的细节**：Noto Sans SC **没有 SemiBold 命名实例**，
#: 所以对它写 ``font-weight: 600`` 会**吸附到 Medium(500)** ——
#: 探针里 ``setWeight``/QSS 两条路的 500 与 600 像素哈希完全相同，
#: 只有 ``setVariableAxis(600)`` 才真的落在 600 上。
#: 对本设计无害（界面无衬线只需要 Medium 一档），但**别以為 Sans 能用 600 做层级**。
VAR_WEIGHT_OK: bool = True


def load_system_fonts(extra: tuple[str, ...] = ()) -> list[str]:
    """加载字体文件，返回加载成功的**字体族名**列表（用于冒烟断言）。

    顺序：随包字体 → 系统字体 → ``extra``。后面的加载不会覆盖前面的族名解析，
    但同名族以先注册者为准也不影响结果（随包与系统装的本来就是同一族）。
    """
    loaded: list[str] = []
    paths: list[str] = [str(p) for p in BUNDLED_FONTS]
    paths.extend(FONT_FILES)
    paths.extend(extra)
    for raw in paths:
        path = Path(raw)
        if not path.is_file():
            continue
        font_id = QFontDatabase.addApplicationFont(str(path))
        if font_id < 0:
            continue
        loaded.extend(QFontDatabase.applicationFontFamilies(font_id))
    # 去重且保序
    seen: set[str] = set()
    out: list[str] = []
    for name in loaded:
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def apply_weight(font: QFont, wght: int) -> bool:
    """直接拧 VF 的 ``wght`` **轴**；成功返回 True。

    ``setWeight()`` / QSS ``font-weight`` 找的是「一个叫 SemiBold 的 face」，
    找不到就**向最近的命名实例吸附**（Noto Sans SC 没有 SemiBold，
    写 600 会落到 Medium 500）。``setVariableAxis`` 则是把轴拧到确切数值，
    是唯一能拿到「命名实例之外」字重的办法。

    实测两者对 Noto Serif SC 等价（它本来就有 SemiBold 实例），
    对 Noto Sans SC 才有差别 —— 详见 ``VAR_WEIGHT_OK`` 的说明。
    Qt 6.7+ 才有此 API，取不到就返回 False。
    """
    try:
        tag = QFont.Tag.fromString("wght")
        font.setVariableAxis(tag, float(wght))
        return bool(font.isVariableAxisSet(tag))
    except (AttributeError, TypeError):                 # pragma: no cover - 老 Qt
        return False


def available_families() -> list[str]:
    return list(QFontDatabase.families())


def describe() -> str:
    """诊断串（冒烟与「帮助 → 环境」里用）。"""
    fams = available_families()
    bundled = [f for f in BUNDLED_FAMILIES if f in fams]
    return (f"Qt 可用字体族 {len(fams)} 个；"
            f"随包字体命中 {bundled or '无'}；"
            f"变体字重 {'可用' if VAR_WEIGHT_OK else '不可用'}；"
            f"平台插件 {sys.platform}")

