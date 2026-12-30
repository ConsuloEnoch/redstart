"""探针：可变字体（variable font）的字重到底走哪条路才生效。

**为什么需要它**：随包的两份 Noto 是 VF，各只有一根 ``wght`` 轴。
``QFontDatabase.addApplicationFont()`` 只注册到一个 face，于是 ``font-weight: 600``
可能①命中轴、②被静默忽略（按 400 渲染）。后者**不报错、不警告**，
表现是「所有标题都变细」——属于「断言全绿、只有看图能发现」那一类。

本探针把同一个字渲染到 QImage，逐档比较像素哈希，判定三条路径各自是否真的改变了字形：

  A) ``QFont.setWeight(QFont.Weight.X)``          ← Qt 的常规字重 API
  B) ``QFont.setVariableAxis(Tag('wght'), w)``    ← Qt 6.7+ 的变体轴 API
  C) QSS ``font-weight: N``                        ← 我们最想用、但最不确定的一条

用法（必须离屏；跑完把结论抄进 ``ui/fonts.py::VAR_WEIGHT_OK``）：

    .venv/Scripts/python.exe -m gui.tools.probe_varfont

**它不修改任何东西**，只打印一张判定矩阵。
"""
from __future__ import annotations

import hashlib
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QSize, Qt                       # noqa: E402
from PySide6.QtGui import QFont, QFontDatabase, QImage, QPainter  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel         # noqa: E402

from ..ui import fonts as FONTS                            # noqa: E402

#: 覆盖面广的样本：汉字（衬线/无衬线都要有）+ 拉丁 + 数字
SAMPLE = "史料长编 1937"
WEIGHTS = (300, 400, 500, 600, 700, 900)


def _hash_of(font: QFont, text: str = SAMPLE) -> str:
    """把 font 渲染成一张图，返回像素哈希（字号大一点，字重差异才看得出）。"""
    font.setPointSize(36)
    img = QImage(QSize(400, 80), QImage.Format.Format_RGB32)
    img.fill(Qt.GlobalColor.white)
    p = QPainter(img)
    try:
        p.setFont(font)
        p.drawText(img.rect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
    finally:
        p.end()
    return hashlib.sha256(bytes(img.constBits())).hexdigest()[:12]


def _via_qss(family: str, wght: int) -> str:
    """走 QSS ``font-weight`` 渲染同一个字，返回像素哈希。

    离屏也必须先 ``setStyleSheet`` 再 ``grab()``——不走真渲染拿不到字形差异。
    """
    lab = QLabel(SAMPLE)
    lab.setStyleSheet(f'font-family:"{family}";font-size:36pt;font-weight:{wght};')
    lab.resize(400, 80)
    lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    img = lab.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
    return hashlib.sha256(bytes(img.constBits())).hexdigest()[:12]


def _probe_family(app: QApplication, family: str) -> dict[str, bool]:
    fams = QFontDatabase.families()
    if family not in fams:
        return {}
    print(f"\n=== {family} ===")
    print(f"  styles   = {QFontDatabase.styles(family)}")
    print(f"  默认字重  = {QFontDatabase.weight(family, QFontDatabase.styles(family)[0])}")

    base = QFont(family)
    tag = QFont.Tag.fromString("wght")

    hashes_a, hashes_b, hashes_c = {}, {}, {}
    for w in WEIGHTS:
        fa = QFont(family)
        fa.setWeight(QFont.Weight(w))
        hashes_a[w] = _hash_of(fa)

        fb = QFont(family)
        try:
            fb.setVariableAxis(tag, float(w))
        except (AttributeError, TypeError) as exc:          # pragma: no cover
            hashes_b[w] = f"ERR:{type(exc).__name__}"
        else:
            hashes_b[w] = _hash_of(fb)

        hashes_c[w] = _via_qss(family, w)

    print(f"  A setWeight       : {hashes_a}")
    print(f"  B setVariableAxis : {hashes_b}")
    print(f"  C QSS font-weight : {hashes_c}")
    # 400 与 600 是不是同一个字形？不同 = 该路径真的分得出字重
    res = {
        "A setWeight": hashes_a[400] != hashes_a[600],
        "B setVariableAxis": (isinstance(hashes_b[600], str)
                              and not str(hashes_b[600]).startswith("ERR")
                              and hashes_b[400] != hashes_b[600]),
        "C QSS font-weight": hashes_c[400] != hashes_c[600],
    }
    print(f"  → 400 vs 600 是否不同：{res}")
    return res


def main(argv: list[str] | None = None) -> int:
    app = QApplication.instance() or QApplication([])
    loaded = FONTS.load_system_fonts()
    print(f"load_system_fonts() 新注册 {len(loaded)} 个族：{loaded}")
    print(f"VAR_WEIGHT_OK 当前值：{FONTS.VAR_WEIGHT_OK}")

    all_res: dict[str, dict[str, bool]] = {}
    for fam in ("Noto Serif SC", "Noto Sans SC"):
        all_res[fam] = _probe_family(app, fam)

    print("\n" + "=" * 72)
    print("判定矩阵（True = 该路径能区分 400 与 600）")
    for fam, res in all_res.items():
        if not res:
            print(f"  {fam}: 未注册，跳过")
            continue
        for k, v in res.items():
            print(f"  {fam:16s} {k:20s} {v}")

    print("\n建议：")
    for fam, res in all_res.items():
        if not res:
            continue
        if res.get("C QSS font-weight"):
            print(f"  {fam}: QSS font-weight 有效 → 字重可留在 QSS（VAR_WEIGHT_OK = True）")
        elif res.get("B setVariableAxis"):
            print(f"  {fam}: 只有 setVariableAxis 有效 → 字重改由 helper 程序化施加")
        elif res.get("A setWeight"):
            print(f"  {fam}: 只有 setWeight 有效 → 用 QFont.setWeight，QSS 里别写 font-weight")
        else:
            print(f"  {fam}: 三条都无效 → 字重退化为 Regular，层级靠字号/颜色/衬线对比承担")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
