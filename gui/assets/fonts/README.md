# 随包字体

当前 Vue 界面与历史 Qt 使用随包 Noto 字体，保证离线及没有系统字体时仍能显示。字体文件保持原位置，Vue 样式和打包清单仍引用它们。

| 文件 | 族名 | 字体内版本 |
| --- | --- | --- |
| `NotoSansSC-VF.ttf` | Noto Sans SC | Version 2.04;241114210130;non-release |
| `NotoSerifSC-VF.ttf` | Noto Serif SC | Version 2.02;241114204558;non-release |
| [OFL.txt](OFL.txt) | SIL Open Font License 1.1 与两族版权行 | 许可原文 |

两份是 `wght` 轴可变字体，未修改。原记录来源为本机同名字体文件的原样副本，属于 Adobe 与 Google 合作的 Noto CJK 系列。打包时保留字体、版权行与 OFL 原文。

- Noto Sans SC：© 2014–2021 Adobe，Reserved Font Name 'Source'。
- Noto Serif SC：© 2017–2023 Adobe。

当前界面规则以 [行为约定](../../../docs/behavior.md) 与源码样式为准。Qt 字重命名实例和 Sans 600 吸附 Medium 的历史探针结论见 [早期设计与 Qt](../../../docs/archive/design-qt.md)，不作为浏览器渲染结论。
