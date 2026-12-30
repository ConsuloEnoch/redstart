"""Interactive local front end for preview, backup and matching archive import."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.archive_import import import_archives
from src.archive_sources import TEXT_TABLES
from src.backup import backup
from src.library_inspection import readonly_database
from src.reader import library_uuid


def show(report):
    counts = report["actions"]
    print(f"扫描 {report['files']} 件，有正文 {report['text_items']} 件，共 {report['pages']} 页。")
    if report["blank_rows"]:
        print(f"另有 {report['blank_rows']} 行正文空白，本次不处理。")
    print(f"新增题录 {counts.get('create', 0)} 件，首次补入正文 {counts.get('fill', 0)} 件，"
          f"另存未采用版 {counts.get('candidate', 0)} 件，跳过相同原件 {counts.get('skip', 0)} 件。")
    if report["issues"]:
        print("需核对的项目")
        for issue, count in report["issues"].items():
            print(f"  {issue}  {count} 件")
    if report["error_count"]:
        print(f"发现 {report['error_count']} 个问题，最多显示 50 个。")
        for row in report["errors"]:
            print(f"  {row['file']}  {row['message']}")


def progress(stage, done, total):
    if total >= 250:
        print(f"{stage} {done}/{total} 件", end="\n" if done == total else "\r", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    parser.add_argument("--items", required=True, type=Path)
    parser.add_argument("--texts", required=True, type=Path)
    parser.add_argument("--archive-name", default="")
    parser.add_argument("--library-uuid")
    args = parser.parse_args(argv)
    root = args.library.resolve()
    with readonly_database(root) as conn:
        if args.library_uuid and args.library_uuid != library_uuid(conn):
            raise ValueError("资料库身份不符，请核对启动文件。")
    print(f"目标库  {root}")
    print(f"1  给没有正文的档案补录。目录  {args.texts}")
    print("2  同一目录，允许给已有正文的档案另存未采用版。原采用版保持不变。")
    print(f"3  导入带题录头的逐件档案。目录  {args.items}")
    choice = input("输入 1、2 或 3，直接回车退出  ").strip()
    if choice not in ("1", "2", "3"):
        return 0
    folder = args.items if choice == "3" else args.texts
    if choice != "3":
        data = [f for f in folder.iterdir() if not f.name.startswith(("~$", "._"))]
        tables = [f for f in data if f.suffix.lower() in TEXT_TABLES]
        if tables:
            if len(tables) > 1 or any(f.suffix.lower() in (".md", ".txt") for f in data):
                raise ValueError("请只放一份补录表，或只放逐件正文。")
            folder = tables[0]
            print(f"本次按表格补录  {folder.name}")
    options = dict(text_only=choice != "3", new_edition=choice == "2",
                   archive=args.archive_name, progress=progress)
    print("正在预检档号、原件和目标版本。")
    plan = import_archives(root, folder, dry_run=True, **options)
    show(plan)
    if plan["error_count"]:
        print("未写入。请核对以上问题后再运行。")
        return 2
    if not plan["files"]:
        print("表内尚无可补录的正文。")
        return 0
    if plan["actions"].get("skip", 0) == plan["files"]:
        print("全部原件均已入库。")
        return 0
    if input("输入 Y 创建完整快照并提交，直接回车只预检  ").strip().upper() != "Y":
        print("仅预检，已退出。")
        return 0
    print("正在备份和校验。")
    snapshot = backup(root, note="批量档案写入前")
    if not snapshot["verified"]:
        raise ValueError("快照校验失败，已停止写入。")
    print("已备份  " + snapshot["snapshot"])
    result = import_archives(root, folder, expect_plan=plan["plan_hash"], **options)
    print(f"实际提交 {result['committed']} 件。")
    if result["error_count"]:
        show(result)
        print("本批已回滚，之前提交的批次仍保留。请处理后重跑原目录。")
        return 2
    print("已完成。请重新打开资料库核对结果。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("已停止。已提交的批次仍保留，重新预检可核对进度。")
        sys.exit(2)
    except Exception as exc:
        print(f"未完成，请核对后再预检。{exc}")
        sys.exit(2)
