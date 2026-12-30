"""命令行入口：init / ingest / attach / reocr / search / export / delete / tag / fts / stats。

用法：python -m src.cli <命令> <库路径> [参数]
"""
from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing, nullcontext
import json
import os
import re
import sys
from pathlib import Path
from typing import NoReturn

# 允许直接 python -m src.cli 运行
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import cli_json, repo
from src.backup import backup, restore, verify_backup
from src.db import LIB_DB_NAME, connect, init_library
from src.delete import delete_document
from src.export import export
from src.fts import fts_check, fts_rebuild
from src.ingest import attach, ingest, reocr
from src.search import search


# ── --json 输出约定（v0.4 / P0-5）───────────────────────────────────────
# 约定（GUI 与脚本都依赖它，改动即破坏性变更）：
#   1. 带 --json 时 stdout 只有一个 JSON 值：无进度条、无提示行、无装饰文字；
#   2. 失败时保留原 error，另给统一的 error_detail，并以非 0 码退出；
#   3. 时间戳 / Path 等不可序列化值统一 str()（default=str），绝不抛 TypeError。
# ⚠ sk search --json 在 v0.4 由裸 list 改为 {total,offset,limit,rows} 字典——
#   已有脚本需改；见 README「脚本化接口」节。
_JSON_HELP = "机器可读输出（stdout 只有一个 JSON 值，失败时含 error_detail）"


def _json_out(payload) -> None:
    cli_json.emit(payload)


def _json_fail(msg: str, code: int = 1) -> NoReturn:
    _json_out({"error": msg})
    raise SystemExit(code)


def _die(msg: str, args, code: int = 1) -> NoReturn:
    """统一失败出口：--json 时给 {"error": ...}，否则照旧抛人类可读消息。"""
    if getattr(args, "json", False):
        _json_fail(msg, code)
    raise SystemExit(msg)


def _rows_to_dicts(rows) -> list[dict]:
    """sqlite3.Row / dict 混排 → 纯 dict 列表（Row 本身 json.dumps 不了）。"""
    return [dict(r) for r in rows]


def _make_engine(name: str, device: str = "auto"):
    import time
    from src.log import get_logger
    if name == "mock":
        from src.ocr.mock import MockEngine
        return MockEngine()
    if name == "ppocr":
        from src.ocr.factory import make_ppocr
        # 模型加载（首次还要下载）可能数十秒~数分钟，先给用户明确反馈
        print("正在初始化 OCR 引擎（模型加载，首次运行需下载模型，请稍候）…", flush=True)
        t0 = time.time()
        engine = make_ppocr(device=device)
        elapsed = time.time() - t0
        print(f"引擎就绪: {engine.name}（{elapsed:.1f}s）", flush=True)
        get_logger().info("引擎初始化: %s（%.1fs）", engine.name, elapsed)
        return engine
    if name == "paddlevl":
        # 预留：PaddleOCR-VL 接口同 Protocol，后续实现
        raise SystemExit("paddlevl 引擎尚未实现，请使用 ppocr 或 mock")
    raise SystemExit(f"未知引擎: {name}（可选 ppocr / mock / paddlevl）")


def _make_engine_pool(name: str, device: str, workers: int):
    """构建 workers 个独立引擎实例（并发 OCR 每线程一个实例）。

    GPU 场景每个实例常驻一份模型与显存上下文，给出提醒（RTX 4060 8GB 建议 ≤3 路）。
    """
    engine = _make_engine(name, device=device)
    if workers <= 1:
        return [engine]
    pool = [engine]
    for i in range(2, workers + 1):
        print(f"初始化并发引擎 {i}/{workers} …", flush=True)
        pool.append(_make_engine(name, device=device))
    if getattr(engine, "device", "") == "gpu":
        print(f"⚠ GPU 并发 {workers} 路：每路常驻一个引擎实例，请留意显存占用"
              f"（8GB 显存建议 ≤3 路；显存不足时 Paddle 会报 CUDA OOM 或自动崩掉）",
              flush=True)
    return pool


class _ExplicitOption(argparse.Action):
    def __call__(self,parser,namespace,values,option_string=None):
        setattr(namespace,self.dest,values);setattr(namespace,'_explicit_'+self.dest,True)

def _add_processing_args(p):
    group=p.add_mutually_exclusive_group()
    group.add_argument('--processing-profile',help='共用模型配置引用（sk models profiles）')
    group.add_argument('--processing-config',help='用户填写的模型 TOML 配置文件')
    p.add_argument('--allow-remote',action='store_true',help='明确同意本次向外部模型发送图片／正文')
    p.add_argument('--parser-model-id',help='已保存的 OCR 服务 ID（与向量模型独立选择）')
    p.add_argument('--embedding-model-id',help='已保存的向量服务 ID')
    p.add_argument('--ingestion-config',help='本次业务 TOML：parser / embedding 参数及服务 ID')
    p.add_argument('--vector-dimension',type=int,help='本次文本块向量维度，必须由所选服务支持')
    p.add_argument('--no-ocr',action='store_true',help='本次关闭 OCR，仅入库已有正文')

def _business_command(args, operation):
    from src.cli_business import uses_business, run
    if not uses_business(args,operation):return False
    run(args,operation)
    return True

def _processing_args(args, roles=None, *, needs_ocr=None):
    from src.processing import resolve_profile,validate_profile,requires_consent,require_cloud_role,ModelError
    reference=getattr(args,'processing_profile',None);file=getattr(args,'processing_config',None)
    from src.config import load_config
    if not reference and not file and (getattr(args,'engine',None)=='mock' or getattr(args,'mock',False) or getattr(args,'engine',None)=='text' and not getattr(args,'embed',False)):
        return None
    try:p=resolve_profile(reference,library=args.library,config_file=file)
    except ModelError:
        if needs_ocr is False and not reference and not file and not getattr(args,'embed',False):return None
        raise
    if getattr(args,'_explicit_device',False):
        raise SystemExit('本地模型已暂停；云端模型无需设置 --device。')
    if getattr(args,'_explicit_workers',False):
        if not p.get('vision'):raise SystemExit('该配置没有 OCR 能力。')
        p['vision']['concurrency']=args.workers
        p['workers']=args.workers
    if getattr(args,'embed',False):p['vectorize']=True
    p=validate_profile(p)
    if needs_ocr is False and not reference and not file and not getattr(args,'embed',False) and p['vectorize']:
        try:require_cloud_role(p,'embedding')
        except ModelError:
            print('所选模型已暂停或不可用，本次仅导入文本，向量化留待配置云端服务后处理。',file=sys.stderr)
            return None
    if needs_ocr is not None:
        roles = (['vision'] if needs_ocr else []) + (['embedding'] if p['vectorize'] else [])
    for role in (roles if roles is not None else [role for role in ('vision','embedding') if p.get(role)]):
        require_cloud_role(p,role)
    if not getattr(args,'dry_run',False) and requires_consent(p,roles) and not getattr(args,'allow_remote',False):raise SystemExit('外部模型需要本次明确确认；请检查发送范围后加 --allow-remote。')
    return p

def _add_device_arg(p) -> None:
    p.add_argument("--device", default="auto", choices=["auto", "gpu", "cpu"],action=_ExplicitOption,
                   help=argparse.SUPPRESS)


def _add_workers_arg(p) -> None:
    p.add_argument("--workers", type=int, default=1,action=_ExplicitOption,
                   help="本次 OCR 请求并发；兼容映射到配置中的 ocr.concurrency")


_JIEBA_PREWARMED = False


def _prewarm_jieba() -> None:
    """启动 ingest/reocr 前 prewarm jieba，把它的三次 print 吞掉。

    jieba 首次 cut 时延迟到 import 之后才 print「Loading prefix dict... / Loading
    model from cache... / Prefix dict has been built successfully.」三行到 stdout。
    若发生在 rich Live display 已启动之后，会污染 Live 区导致每次进度 update 都多
    出一行（即用户截图里看到的"进度条重复打印"）。prewarm 提前触发，stdout 重定向
    到 StringIO 丢字。
    """
    global _JIEBA_PREWARMED
    if _JIEBA_PREWARMED:
        return
    _JIEBA_PREWARMED = True
    import contextlib
    import io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            from src.textnorm import prepare_for_index
            prepare_for_index("prewarm")
    except Exception:
        pass


def cmd_init(args) -> None:
    conn, ran = init_library(args.library)
    ver = conn.execute("SELECT MAX(version) v FROM schema_migrations").fetchone()["v"]
    conn.close()
    if getattr(args, "json", False):
        return _json_out({"library": str(args.library), "migrations": ran, "schema_version": ver})
    print(f"初始化完成: {args.library}")
    print(f"本次执行 migrations: {ran or '（无，已是最新）'}，当前 schema 版本: {ver}")


def _provider_or_exit(library: str):
    """获取 LLM Provider；未配置时打印 config.toml 模板并退出。"""
    from src.llm import get_provider
    from src.llm.base import LLMError

    try:
        return get_provider(library)
    except LLMError as e:
        if cli_json.active():
            raise
        print(f"✗ {e}")
        if not (Path(library) / "config.toml").exists():
            print(f"\n首次使用请创建 {library}\\config.toml，最小模板：\n")
            print("[llm]")
            print('provider = "openai"')
            print('base_url = "https://api.deepseek.com/v1"   # 或 GLM/Kimi 的 OpenAI 兼容地址')
            print('model = "deepseek-chat"')
            print('api_key = ""                               # 留空则读环境变量 SK_LLM_API_KEY（推荐）')
        raise SystemExit(1)


# 开口区间的哨兵端点（--pub-year -1900 / 1940-）。
# 只表示"这一端不设限"：page_times.year_int 恒在 1800–2100，documents.pub_year
# 归一后同理，所以 0 / 9999 对 --year 与 --pub-year 两条路都安全。
_YEAR_MIN, _YEAR_MAX = 0, 9999


def _parse_year(spec: str | None) -> tuple[int, int] | None:
    """年份参数解析 → (lo, hi)：1937（单年）/ 1930-1940（闭）/ -1900 / 1940-（开口）。

    开口区间是给 GUI 字段构建器的「大于 / 小于」准备的——没有它，「复制为 CLI」
    对这两种操作符只能禁用。--year（页面时间）与 --pub-year（出版年）共用本函数。
    """
    if not spec:
        return None
    s = spec.strip().replace("–", "-").replace("—", "-")
    m = re.match(r"^(\d{4})$", s)
    if m:
        return int(m.group(1)), int(m.group(1))
    m = re.match(r"^(\d{4})?\s*-\s*(\d{4})?$", s)
    if m and (m.group(1) or m.group(2)):
        lo = int(m.group(1)) if m.group(1) else _YEAR_MIN
        hi = int(m.group(2)) if m.group(2) else _YEAR_MAX
        if lo > hi:
            lo, hi = hi, lo
        return lo, hi
    raise SystemExit(f"年份格式应为 1937 / 1930-1940 / -1900 / 1940-，收到: {spec}")


# ---------- v0.4 字段检索（search / export / ai-search 共用） ----------

# 字段与操作符的**唯一真源**：解析器的 --xxx 参数、args → DocFilter 的映射、
# GUI「复制为 CLI」三条路都从这里派生，杜绝某字段只支持一半操作符的偏科。
# (FieldCond.field, 中文名)
_FIELD_SPECS = (
    ("title", "题名"),
    ("author", "责任者/作者"),
    ("publisher", "出版者"),
    ("pub_place", "出版地"),
    ("archive", "馆藏机构（source_archive）"),
    ("identifier", "档号"),
)
# (op, CLI 参数后缀, 中文说明) —— 顺序即 --help 里的展示顺序
_FIELD_OPS = (
    ("contains", "", "包含"),
    ("not", "-not", "不包含"),
    ("eq", "-exact", "全等于"),
    ("prefix", "-prefix", "以…开头"),
)


# 字段显示名（explain 输出用）。
# pub_year 特意写全称：它和 --year（页面记载年代）是两个语义，裸打印列名必被误读。
_FIELD_LABELS = dict(_FIELD_SPECS) | {
    "pub_year": "出版年（书的出版年，非页面记载年代）",
    "isbn": "ISBN",
}


def _field_flag(fld: str, suffix: str) -> str:
    """pub_place + -not → --pub-place-not"""
    return "--" + fld.replace("_", "-") + suffix


def _field_attr(fld: str, suffix: str) -> str:
    """CLI 旗标 → argparse 属性名（argparse 把旗标里的 ``-`` 换成 ``_``）。

    ⚠ 必须由**后缀**派生，不能由 op 键派生：``--author-exact`` 的属性名是
    ``author_exact``，而 op 键是 ``eq``——按 op 拼出来的 ``author_eq`` 永远取不到值，
    会让 6 条 ``-exact`` 参数被静默忽略（等价于没传）。见 test_field_filter 的
    参数表一致性测试。
    """
    return (fld.replace("_", "-") + suffix).replace("-", "_")


# (argparse 属性名, FieldCond.field, op)：6 字段 × 4 操作符 = 24 条
_FIELD_ARG_MAP = tuple(
    (_field_attr(fld, suffix), fld, op)
    for fld, _ in _FIELD_SPECS for op, suffix, _ in _FIELD_OPS
)


def _add_field_args(p, *, explain: bool = False) -> None:
    """给子解析器挂上字段检索参数。

    与 GUI 高级模式的四种操作符一一对应（包含/不包含/等于/开头是），
    保证「复制为 CLI」不会语义失真。
    """
    g = p.add_argument_group("字段检索（文献元数据，简繁归一后比对，多条件 AND）")
    for fld, label in _FIELD_SPECS:
        for op, suffix, desc in _FIELD_OPS:
            g.add_argument(_field_flag(fld, suffix), help=f"{label}{desc}")
    g.add_argument("--pub-year", default=None,
                   help="出版年：1937 / 1930-1949 / -1900（≤1900）/ 1940-（≥1940）。"
                        "注意：这是「书的出版年」（documents.pub_year），"
                        "与 --year（页面记载的年代，page_times）语义不同")
    g.add_argument("--isbn", help="ISBN（忽略 - 与空格）")
    if explain:
        g.add_argument("--explain", action="store_true",
                       help="打印字段条件的逐条件过滤统计后退出（诊断用，不接 LLM）")


def _build_doc_filter(args):
    """args → DocFilter；没有任何字段条件时返回 None（保持既有行为）。"""
    from src.filters import DocFilter, FieldCond

    conds = []
    for attr, fld, op in _FIELD_ARG_MAP:
        v = getattr(args, attr, None)
        if v:
            conds.append(FieldCond(fld, v, op))
    pub = _parse_year(getattr(args, "pub_year", None))
    isbn = getattr(args, "isbn", None)
    if not conds and pub is None and not isbn:
        return None
    return DocFilter(
        conds=tuple(conds),
        pub_year_from=pub[0] if pub else None,
        pub_year_to=pub[1] if pub else None,
        isbn=isbn,
    )


def _print_explain(library: str, f, doc_ids=None) -> None:
    """--explain 的可读输出：让「为什么结果这么少」可见。

    本库元数据覆盖率很低（多数文献没填作者/出版年），没有这个提示时
    字段检索的 0 结果会被当成 bug。
    """
    from src.filters import explain_filter, field_coverage

    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        ex = explain_filter(conn, f, doc_ids)
        cov = field_coverage(conn)
    finally:
        conn.close()
    print(f"文献总数 {ex['total_docs']}")
    for st in ex["steps"]:
        label = _FIELD_LABELS.get(st["field"], st["field"])
        print(f"  · {label}（{st['field']}）{st['op_label']} {st['value']!r}"
              f" → 命中 {st['matched']}（过滤掉 {st['removed']}）")
        # 零命中多半是元数据没填，而不是用户的条件写错了——把覆盖率摆出来
        if st["matched"] == 0:
            filled = cov.get(st["field"], 0)
            print(f"      ↳ 全库仅 {filled}/{cov['_total']} 本填写了该字段"
                  f"（sk meta <doc_id> {_field_flag(st['field'], '')} … 可补全）")
    if not ex["steps"]:
        print("  （未指定任何字段条件）")
    print(f"字段条件命中 {len(ex['final_ids'])} 本：{ex['final_ids']}")
    if ex["overlap_with_doc_ids"] is not None:
        print(f"与 --doc/--docs 取交集后 {len(ex['overlap_with_doc_ids'])} 本："
              f"{ex['overlap_with_doc_ids']}")


def _year_hint(library: str, year: tuple[int, int] | None,
               confirmed_only: bool) -> tuple[int, int] | None:
    """时间过滤生效时打印构成提示（已确认/待确认页数 + 无标注文献排除说明）。"""
    if year is None:
        return None
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        n_conf = conn.execute(
            "SELECT COUNT(*) AS n FROM page_times WHERE confidence='confirmed'"
        ).fetchone()["n"]
        n_pend = conn.execute(
            "SELECT COUNT(*) AS n FROM page_times WHERE confidence='pending'"
        ).fetchone()["n"]
        n_docs = conn.execute(
            "SELECT COUNT(DISTINCT document_id) AS n FROM page_times"
        ).fetchone()["n"]
    finally:
        conn.close()
    conf_note = "仅已确认" if confirmed_only else "含待确认"
    print(f"时间过滤 {year[0]}-{year[1]}（{conf_note}）：{n_docs} 本有时间标注"
          f"（已确认 {n_conf} 页 / 待确认 {n_pend} 页），其余文献已排除"
          f"——sk pagetime scan <doc_id> 可补标注")
    return year


def _show_config(library, cfg: dict) -> None:
    """显示当前生效配置（api_key 只显示来源，不回显内容）。"""
    import os
    path = Path(library) / "config.toml"
    llm = cfg["llm"]
    env_key = os.environ.get("SK_LLM_API_KEY", "").strip()
    print(f"配置文件: {path}（{'已存在' if path.exists() else '未创建——当前全部为默认值'}）")
    print("── 当前生效配置 ──")
    print("[llm]")
    print(f"  provider = {llm['provider']}")
    print(f"  base_url = {llm['base_url']}")
    print(f"  model    = {llm['model']}")
    if env_key:
        print("  api_key  = 已配置（环境变量 SK_LLM_API_KEY 优先于文件）")
    elif llm.get("api_key"):
        print("  api_key  = 已配置（config.toml）")
    else:
        print("  api_key  = 未配置")
    print(f"  timeout  = {llm['timeout']} 秒   max_rounds = {llm['max_rounds']}")
    print("[embed]")
    print(f"  model = {cfg['embed']['model']}（本地 ONNX 模型，离线可用）")
    print(f"  batch = {cfg['embed']['batch']}")
    print("[rag]")
    print(f"  top_k = {cfg['rag']['top_k']}   每页片段 = {cfg['rag']['max_chars_per_page']} 字符")


def _config_payload(library, cfg: dict) -> dict:
    """结构化配置（--json 用）。api_key 只给来源，绝不回显内容。

    与 _show_config 同源同口径：改配置展示时两处要一起改。
    """
    path = Path(library) / "config.toml"
    env_key = os.environ.get("SK_LLM_API_KEY", "").strip()
    llm = cfg["llm"]
    key_src = ("env" if env_key else
               ("file" if llm.get("api_key") else "none"))
    # [cite] 节里 style_<name> 是用户自定义引注模板，GUI 引用格式页要列出来
    cite_styles = {k: v for k, v in cfg.get("cite", {}).items()
                   if k.startswith("style_")}
    return {
        "path": str(path),
        "exists": path.exists(),
        "llm": {"provider": llm["provider"], "base_url": llm["base_url"],
                "model": llm["model"], "timeout": llm["timeout"],
                "max_rounds": llm["max_rounds"],
                "api_key_source": key_src,
                # 只给「已设置」的掩码，真值永不出口（含 GUI 日志）
                "api_key_masked": "***" if key_src != "none" else ""},
        "embed": {"model": cfg["embed"]["model"], "batch": cfg["embed"]["batch"]},
        "rag": {"top_k": cfg["rag"]["top_k"],
                "max_chars_per_page": cfg["rag"]["max_chars_per_page"]},
        "cite": {"styles": cite_styles},
        "bookmeta": {"sources": cfg.get("bookmeta", {}).get("sources", [])},
    }


def _ask(label: str, current: str) -> str:
    """向导单项提问：回车 = 保留当前值。"""
    try:
        v = input(f"{label} [{current}]: ").strip()
    except (EOFError, KeyboardInterrupt):
        raise SystemExit(130)
    return v or str(current)


def _test_llm(library) -> None:
    """连通验证：发一条最小消息（约几十 token），立刻暴露 key/地址错误。"""
    import time

    from src.config import llm_settings
    from src.llm import get_provider
    from src.llm.base import LLMError

    s = llm_settings(library)
    if not s["api_key"]:
        print("连通验证：api_key 未配置，跳过（sk ai-search / sk ask 将无法使用）")
        return
    print("正在验证 LLM 连接…")
    t0 = time.time()
    try:
        provider = get_provider(library)
        provider.chat(
            [{"role": "user", "content": "请只回复两个字：连通"}], timeout=30.0)
        print(f"✓ 连通正常（{time.time() - t0:.1f}s）")
    except LLMError as e:
        print(f"✗ 连通失败: {e}")
        print("  常见原因：key 无效 / base_url 不对（应形如 https://…/v1）/ 账户余额不足")


def cmd_config(args) -> None:
    """查看 / 向导式配置 <库>/config.toml（LLM 密钥、模型、召回参数）。"""
    import getpass
    import os

    from src.config import LLM_PRESETS, load_config, save_config

    lib = Path(args.library)
    cfg = load_config(lib)

    # --json：只给配置快照，绝不进向导（机器调用者没有 tty）
    if args.json:
        _json_out(_config_payload(lib, cfg))
        return

    if args.show or not sys.stdin.isatty() or not sys.stdout.isatty():
        _show_config(lib, cfg)
        if not args.show:
            print("（非交互终端：仅显示配置；向导请在终端直接运行 sk config <库>）")
        return

    _show_config(lib, cfg)
    print("\n┈ 配置向导（回车 = 保留当前值）┈")

    # 1) LLM 服务商预设
    print("\nLLM 服务商：")
    for k, p in LLM_PRESETS.items():
        mark = "  ← 当前" if p["base_url"] and p["base_url"] == cfg["llm"]["base_url"] else ""
        print(f"  {k}) {p['name']}{mark}")
    try:
        choice = input("选择 1-4（回车 = 不改动）: ").strip()
    except (EOFError, KeyboardInterrupt):
        return
    if choice in ("1", "2", "3"):
        cfg["llm"]["base_url"] = LLM_PRESETS[choice]["base_url"]
        cfg["llm"]["model"] = _ask("  模型", LLM_PRESETS[choice]["model"])
    elif choice == "4":
        cfg["llm"]["base_url"] = _ask("  base_url", cfg["llm"]["base_url"])
        cfg["llm"]["model"] = _ask("  模型", cfg["llm"]["model"])

    # 2) api_key（getpass 不回显；环境变量已设置时跳过）
    env_key = os.environ.get("SK_LLM_API_KEY", "").strip()
    if env_key:
        print("\napi_key：环境变量 SK_LLM_API_KEY 已设置（优先于文件），跳过输入。")
    else:
        try:
            k = getpass.getpass("api_key（输入新值，回车 = 保留当前）: ").strip()
        except (EOFError, KeyboardInterrupt):
            k = ""
        if k:
            cfg["llm"]["api_key"] = k

    # 3) 高级：embed / rag（默认跳过）
    try:
        adv = input("\n配置高级项（嵌入模型 / 召回参数）？[y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        adv = ""
    if adv in ("y", "yes"):
        print("[embed]（回车 = 本地默认 bge-small-zh-v1.5，离线可用）")
        cfg["embed"]["model"] = _ask("  模型", cfg["embed"]["model"])
        cfg["embed"]["batch"] = int(_ask("  批大小", str(cfg["embed"]["batch"])))
        print("[rag]")
        cfg["rag"]["top_k"] = int(_ask("  top_k 召回页数", str(cfg["rag"]["top_k"])))
        cfg["rag"]["max_chars_per_page"] = int(
            _ask("  每页片段字符数", str(cfg["rag"]["max_chars_per_page"])))

    path = save_config(lib, cfg)
    print(f"\n✓ 已写入 {path}")

    if not args.no_test:
        _test_llm(lib)


def cmd_ai_search(args) -> None:
    """LLM 代检索：自然语言问题 → LLM 生成关键词（预览确认）→ 执行 → 零命中换词重试。"""
    from src.aisearch import KeywordPlan, ai_search
    from src.cli_ui import render_search_grouped
    from src.config import load_config

    if not getattr(args, "allow_remote", False):
        _die("ai-search 会将自然语言问题发送至配置的 LLM 服务；请显式传入 --allow-remote。", args, code=2)
    provider = _provider_or_exit(args.library)

    cfg = load_config(args.library)
    max_rounds = args.rounds or cfg["llm"].get("max_rounds", 3)
    skip_confirm = args.yes or args.no_preview or args.json

    def _confirm(plan: KeywordPlan, round_no: int) -> bool:
        print(f"┈ LLM 建议检索词（第 {round_no}/{max_rounds} 轮）┈")
        print(f"  模式:   {plan.mode}")
        print(f"  关键词: {' / '.join(plan.terms)}")
        if plan.rationale:
            print(f"  理由:   {plan.rationale}")
        print(f"  FTS 查询: {plan.fts_query}")
        print("回车=执行检索  e=手动改词  q=退出")
        while True:
            try:
                ans = input("> ").strip()
            except (EOFError, KeyboardInterrupt):
                return False
            if ans == "":
                return True
            if ans.lower() in ("q", "quit", "exit"):
                return False
            if ans.lower() == "e":
                try:
                    raw = input("输入逗号分隔关键词: ").strip()
                except (EOFError, KeyboardInterrupt):
                    return False
                terms = [t.strip() for t in raw.replace("，", ",").split(",")
                         if t.strip()]
                if terms:
                    plan.terms = terms[:6]
                    plan.mode = "or"
                    plan.rationale = "手动改词"
                    return True
            print("回车=执行  e=改词  q=退出")

    if not args.json:
        print(f"问题: {args.question}")
    doc_ids: list[int] | None = None
    if args.doc is not None:
        doc_ids = [args.doc]
    if args.docs:
        doc_ids = sorted({*(doc_ids or []), *(int(x) for x in args.docs.split(","))})
    if doc_ids and not args.json:
        print(f"文献范围: {','.join(str(d) for d in doc_ids)}")
    year = _parse_year(args.year)
    if not args.json:
        _year_hint(args.library, year, args.confirmed_only)
    result = ai_search(args.library, provider, args.question,
                       max_rounds=max_rounds, tag=args.tag,
                       doc_type=args.type, doc_ids=doc_ids, limit=args.limit,
                       year=year, confirmed_only=args.confirmed_only,
                       fields=_build_doc_filter(args),
                       confirm=None if skip_confirm else _confirm)

    if args.json:
        return _json_out(result)

    if result["aborted"]:
        print("已退出（未执行检索）")
        return
    if not result["rounds"]:
        print("（未执行任何检索）")
        return
    for r in result["rounds"][:-1]:
        print(f"（第 {r['round']} 轮零命中：{r['fts_query']}，已换词重试）")
    last = result["rounds"][-1]
    if result["final_total"] == 0:
        print(f"（{max_rounds} 轮均零命中。建议：放宽模式（near→or）、"
              f"检查 --tag/--type 过滤、或用 sk search 手动检索）")
        return
    # tty：聚合表渲染交给 browse（initial 复用本轮结果，不再渲染两遍）
    if sys.stdin.isatty() and sys.stdout.isatty():
        from src.browse import browse
        print(f"（LLM 共 {len(result['rounds'])} 轮，最终查询: {last['fts_query']}）")
        browse(args.library, terms=list(last["terms"]), mode=last["mode"],
               tag=args.tag, doc_type=args.type, limit=args.limit,
               year=year, confirmed_only=args.confirmed_only,
               provider=provider,
               initial=(result["final_rows"], result["final_total"]))
        return
    render_search_grouped(result["final_rows"], " ".join(last["terms"]),
                          total=result["final_total"], limit=args.limit)
    print(f"（LLM 共 {len(result['rounds'])} 轮，最终查询: {last['fts_query']}）")


def cmd_ask(args) -> None:
    if _business_command(args,'ask'):return
    from src.vectors import get_embedder
    from src.processing import create_embedder
    profile = _processing_args(args, ['embedding'])
    embedder = create_embedder(profile) if profile else get_embedder(args.library, mock=args.mock)
    try:
        _ask_with_embedder(args, embedder)
    finally:
        close = getattr(embedder, 'close', None)
        if close: close()


def _ask_with_embedder(args, embedder) -> None:
    """RAG 问答：语义召回 → LLM 生成带 [n] 出处标注的回答。"""
    from src.cli_ui import plain_mode
    from src.rag import ask
    from src.vectors import get_embedder, vector_stats

    stats = vector_stats(args.library, model=embedder.name)
    partial = stats.get("partial_pages", 0)
    if stats["vectorized_pages"] + partial == 0:
        raise SystemExit(f"库内无向量索引（done 页 {stats['done_pages']}，向量 0）——"
                         f"先运行: sk embed {args.library}")

    provider = _provider_or_exit(args.library)
    if not args.json and stats["done_pages"] > stats["vectorized_pages"]:
        print(f"提示: 完整覆盖 {stats['vectorized_pages']}/{stats['done_pages']} 页，"
              f"部分覆盖 {partial} 页；仅有效来源区间参与召回（sk embed 可补齐）")

    doc_ids = None
    if args.doc is not None:
        doc_ids = [args.doc]
    if args.docs:
        doc_ids = sorted({*(doc_ids or []), *(int(x) for x in args.docs.split(","))})

    year = _parse_year(args.year)
    if not args.json:
        _year_hint(args.library, year, args.confirmed_only)
    result = ask(args.library, provider, args.question, embedder=embedder,
                 top_k=args.top_k, tag=args.tag, doc_type=args.type,
                 doc_ids=doc_ids, year=year, confirmed_only=args.confirmed_only,
                 min_score=getattr(args, "min_score", None),
                 max_context_chars=getattr(args, "max_context_chars", None),
                 lexical_query=getattr(args, "lexical_query", None))

    if args.json:
        return _json_out(result)

    answer = result["answer"]
    if plain_mode() or not sys.stdout.isatty():
        print(answer)
    else:
        from rich.console import Console
        from rich.markdown import Markdown
        Console().print(Markdown(answer))
    if result["sources"]:
        print()
        print("── 出处 ──")
        for s in result["sources"]:
            print(f"[{s['seq']}] {s['citation']}")
    print(f"（嵌入模型: {result['embed_model']} | LLM: {result['llm_model']} "
          f"| top_k={result['top_k']}）")


def cmd_embed(args) -> None:
    """批量为 done 页生成语义向量（幂等、断点续传；OCR 后随时补跑）。"""
    if _business_command(args,'embed'):return
    import time as _time

    from src.cli_ui import IngestProgress
    from src.config import embed_settings
    from src.db import connect
    from src.vectors import (TRUNCATE_CHARS, embed_missing, get_embedder,
                             vector_stats)

    doc_ids = None
    if args.doc is not None:
        doc_ids = [args.doc]
    if args.docs:
        doc_ids = sorted({*(doc_ids or []), *(int(x) for x in args.docs.split(","))})

    if not args.mock:
        if not args.json:
            print("正在加载共用配置中的嵌入模型…", flush=True)
        t0 = _time.time()
        profile=_processing_args(args, ['embedding'])
        if profile:
            from src.processing import create_embedder
            embedder=create_embedder(profile)
        else:embedder = get_embedder(args.library)
        if not args.json:
            print(f"嵌入模型就绪: {embedder.name}（{_time.time() - t0:.1f}s，{embedder.dim} 维）",
                  flush=True)
    else:
        embedder = get_embedder(args.library, mock=True)

    if args.rebuild:
        conn = connect(Path(args.library) / LIB_DB_NAME)
        try:
            with conn:
                n = repo.clear_page_vectors(conn, embedder.name)
        finally:
            conn.close()
        if not args.json:
            print(f"--rebuild：已清除 {embedder.name} 旧向量 {n} 条，全量重算")

    stats_before = vector_stats(args.library,model=embedder.name)
    if not args.json:
        print(f"待向量化: {stats_before['vectorized_pages']}/"
              f"{stats_before['done_pages']} 页已有向量，补齐缺失部分")

    cfg = embed_settings(args.library)
    batch = args.batch or cfg.get("batch", 16)
    prog = None if args.json else IngestProgress(embedder.name)
    from src.jobs import create_job, finish_job
    job_id=create_job(args.library,'embed',engine=embedder.name,params={'doc_ids':doc_ids})
    try:
        result = embed_missing(args.library, embedder, doc_ids=doc_ids,
                               batch=batch, progress=prog,job_id=job_id)
    except KeyboardInterrupt:
        finish_job(args.library,job_id,'cancelled',note='用户中断')
        if prog: prog.close("已中断：已完成页向量均已落库，重跑 sk embed 即续传")
        raise SystemExit(130)
    except Exception as exc:
        finish_job(args.library,job_id,'failed',note=f'页面向量失败（{type(exc).__name__}）')
        raise
    finally:
        close = getattr(embedder, 'close', None)
        if close: close()
    finish_job(args.library,job_id,'cancelled' if result.get('cancelled') else 'done')
    result["job_id"]=job_id
    if prog: prog.close()
    if args.json:
        return _json_out(result)
    print(f"已向量化 {result['embedded']} 页（模型 {result['model']}，{result['dim']} 维）")
    if result["skipped_empty"]:
        print(f"跳过空文本页 {result['skipped_empty']} 页")
    if result["truncated"]:
        print(f"截断至 {TRUNCATE_CHARS} 字符 {result['truncated']} 页"
              f"（长页语义取前 {TRUNCATE_CHARS} 字，全文可用 sk show 查看）")
    if result["embedded"] == 0 and result["skipped_empty"] == 0:
        print("（无待向量化页——OCR 新增页后重跑，或 --rebuild 全量重算）")


def _needs_cli_ocr(library, *, include_pending=True) -> bool:
    """沿用入库的文本优先规则，检查新增单元及已有待处理文献。"""
    from src.ingest import scan_consume, TEXT_EXTS, DOCX_EXTS, IMAGE_EXTS
    text_formats = TEXT_EXTS | DOCX_EXTS
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        for unit in scan_consume(Path(library)):
            formats = {file.suffix.lower() for file in unit.files}
            formats.update(row[0] for row in conn.execute(
                'SELECT file_ext FROM files WHERE document_id IN (SELECT id FROM documents WHERE title=?)',
                (unit.title,)))
            if not formats & text_formats and formats & (IMAGE_EXTS | {'.pdf'}):
                return True
        for row in conn.execute("SELECT DISTINCT document_id FROM pages WHERE ocr_status!='done'").fetchall() if include_pending else []:
            formats = {file[0] for file in conn.execute('SELECT file_ext FROM files WHERE document_id=?', (row[0],))}
            if not formats & text_formats and formats & (IMAGE_EXTS | {'.pdf'}):
                return True
        return False
    finally:
        conn.close()


class _TextImportEngine:
    name = 'text-import'
    skip_ocr = True
    def ocr_image(self, path):
        raise ValueError('此配置仅用于文本入库，源文件需要 OCR，请选择具有 OCR 能力的配置。')
    def close(self):
        pass


def _require_parse_storage(library):
    database = Path(library) / LIB_DB_NAME
    if not database.is_file():
        raise SystemExit(f'未找到资料库，请先运行: sk init "{library}"')
    conn = connect(database)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='page_parse_results'").fetchone():
            raise SystemExit(f'资料库需要升级后才能保存解析结果，请先运行: sk init "{library}"（升级前自动备份）。')
    finally:
        conn.close()


def cmd_ingest(args) -> None:
    if _business_command(args,'ingest'):return
    as_json = getattr(args, "json", False)
    if not args.dry_run: _require_parse_storage(args.library)
    new_needs_ocr = _needs_cli_ocr(args.library,include_pending=False)
    text_only=getattr(args,'engine',None)=='text'
    if text_only and new_needs_ocr:raise SystemExit('选中资料含需要 OCR 的图片／PDF，请先配置云端 OCR；文本模式不会调用模型。')
    needs_ocr = False if text_only else _needs_cli_ocr(args.library)
    from src.processing import ModelError
    try:profile=_processing_args(args, needs_ocr=needs_ocr)
    except ModelError:
        if new_needs_ocr or getattr(args,'processing_profile',None) or getattr(args,'processing_config',None) or getattr(args,'embed',False):raise
        profile=None;needs_ocr=False
        print('本次导入文本；库内待 OCR 页保留，配置云端服务后再续传。',file=sys.stderr)
    if args.dry_run:
        if profile:
            from src.jobs import preflight
            report=preflight(args.library)
            if as_json:
                return _json_out(dict(report.summary(), dry_run=True, workers=profile["workers"],
                                      vectorize=profile["vectorize"]))
            print(json.dumps(report.summary()|{'processing':profile,'estimated_time':'待校准（该模型／设备不可套用旧 CPU 经验速度）'},ensure_ascii=False,indent=2));return
        from src.estimate import estimate, fmt_duration
        if not as_json:
            print("正在预检（计算指纹与页数，大文件需数秒）…", flush=True)
        est = estimate(args.library, device=args.device)
        rep = est["preflight"]
        s = rep.summary()
        if as_json:
            return _json_out(dict(s, dry_run=True, new_files=rep.new_files, duplicate_files=rep.dup_files,
                                  unsupported_files=rep.unsupported,
                                  estimate={k: v for k, v in est.items() if k != "preflight"}))
        print("── 预检报告（不移动任何文件）──")
        print(f"新增 {s['new']} / 重复 {s['duplicate']} / 不支持 {s['unsupported']} / "
              f"库内待续传页 {s['pending_pages_in_library']}")
        for unit, path, _ in rep.new_files:
            print(f"  [新增] {unit}: {path}")
        for unit, path, _ in rep.dup_files:
            print(f"  [重复] {unit}: {path}")
        for unit, path in rep.unsupported:
            print(f"  [不支持] {unit}: {path}")
        print("── 规模与耗时预估 ──")
        src_note = (f"实测速度 {est['speed_ms_per_page']:.0f}ms/页"
                    f"（本库近 {est['speed_samples']} 页均值）"
                    if est["speed_measured"]
                    else f"经验速度 {est['speed_ms_per_page']:.0f}ms/页（无实测记录）")
        print(f"新增约 {rep.est_pages} 页 + 续传 {rep.pending_pages} 页 | "
              f"设备 {est['device']} | {src_note}")
        print(f"预计耗时: {fmt_duration(est['est_seconds'])}")
        print("── 硬件条件 ──")
        print(f"磁盘剩余: {est['disk_free'] / 1024**3:.1f}GB | "
              f"预计新增原件: {rep.new_bytes / 1024**2:.1f}MB | "
              f"可用内存: {(est['ram_free'] or 0) / 1024**3:.1f}GB | "
              f"GPU: {'已检测' if est['gpu_available'] else '未检测'}")
        for w in est["warnings"]:
            print(f"  ⚠ {w}")
        return

    from src.jobs import create_job, finish_job
    from src.cli_ui import IngestProgress
    from src.log import get_logger
    _prewarm_jieba()  # 必须在 IngestProgress 之前，否则 jieba 的 print 会污染 rich Live 区
    log = get_logger()

    if profile:
        from src.processing import create_vision_pool
        engines=create_vision_pool(profile,allow_upload=getattr(args,'allow_remote',False)) if needs_ocr else [_TextImportEngine()]
        args.workers=profile['workers']
    else:engines = [_TextImportEngine()] if not needs_ocr else _make_engine_pool(args.engine, args.device, args.workers)
    engine = engines[0]
    job_id = create_job(args.library, "ingest", engine=engine.name,
                        params={"engine": args.engine, "device": args.device,
                                "workers": args.workers,'processing':profile})
    if not as_json:
        print(f"作业 #{job_id} | 引擎: {engine.name}"
              + (f" | 并发 {args.workers} 路" if args.workers > 1 else ""))
    log.info("ingest 开始: job#%s 引擎=%s workers=%s 库=%s",
             job_id, engine.name, args.workers, args.library)
    prog = None if as_json else IngestProgress(engine.name)
    try:
        summary = ingest(args.library, engine, job_id=job_id, progress=prog,
                         engines=engines)
    except KeyboardInterrupt:
        if prog:
            prog.close("已中断（Ctrl+C）：已完成页均已落库，重新运行 ingest 即续传")
        finish_job(args.library, job_id, "cancelled", note="用户中断")
        log.warning("ingest 中断: job#%s cancelled（可重跑续传）", job_id)
        if as_json:
            _json_out({"job_id": job_id, "status": "cancelled"})
        else:
            print(f"作业 #{job_id} 已标记 cancelled")
        raise SystemExit(130)
    except Exception as exc:
        if prog:
            prog.close(f"失败: {exc}")
        finish_job(args.library, job_id, "failed", note=type(exc).__name__)
        log.error("ingest 失败: job#%s: %s", job_id, type(exc).__name__)
        raise
    finally:
        from src.processing import close_vision_pool
        close_vision_pool(engines)
    partial = bool(summary.get("failed") or summary.get("failed_pages") or summary.get("failed_stages"))
    if prog:
        prog.close(f"作业 #{job_id} {'部分完成' if partial else '完成'}")
    # 向量化仍是同一作业阶段，不能提前宣布整个作业完成。
    log.info("ingest 完成: job#%s %s", job_id, summary)
    doc_ids = summary.get("doc_ids", [])
    if as_json:
        summary.update(job_id=job_id, status="partial" if partial else "done")
    else:
        print(json.dumps({k: v for k, v in summary.items() if k != "doc_ids"}, ensure_ascii=False, indent=2))
    if (args.embed or profile and profile['vectorize']) and doc_ids:
        from src.vectors import embed_missing, get_embedder
        from src.config import embed_settings
        embedder=None
        try:
            if args.engine == "mock":embedder = get_embedder(args.library, mock=True)
            elif profile:
                from src.processing import create_embedder
                embedder=create_embedder(profile)
            else:
                if not as_json:
                    print("── 向量化（--embed，首次使用需下载模型约 90MB）──", flush=True)
                embedder = get_embedder(args.library)
            batch = embed_settings(args.library).get("batch", 16)
            result = embed_missing(args.library, embedder, doc_ids=doc_ids, batch=batch,job_id=job_id)
        except KeyboardInterrupt:
            if as_json:
                _json_out(dict(summary, status="cancelled"))
            finish_job(args.library,job_id,'cancelled',note='向量化取消，已入库正文和已完成向量保留');raise SystemExit(130)
        except Exception as exc:
            if as_json:
                _json_out(dict(summary, status="partial", failed_stage="embedding"))
            finish_job(args.library,job_id,'partial',note=f'向量化失败，正文保留：{type(exc).__name__}');raise SystemExit(2)
        finally:
            if embedder and hasattr(embedder,'close'):embedder.close()
        if as_json:
            summary["embedding"] = result
        else:
            print(f"已向量化 {result['embedded']} 页"
                  f"（模型 {result['model']}，{result['dim']} 维，"
                  f"跳过空页 {result['skipped_empty']}）")
    finish_job(args.library,job_id,'partial' if partial else 'done')
    if as_json:
        if not partial and args.time_scan and doc_ids:
            from src.pagetime import scan_times
            summary["time_scan"] = [scan_times(args.library, did) for did in doc_ids]
        _json_out(summary)
        if partial:
            raise SystemExit(2)
        return
    if partial:raise SystemExit(2)
    if args.time_scan and doc_ids:
        from src.pagetime import scan_times
        print("── 时间提取（--time-scan，正则扫描为待确认候选）──")
        total = 0
        for did in doc_ids:
            r = scan_times(args.library, did)
            total += r["filled"]
            if r["filled"]:
                print(f"  doc#{did}: 新候选 {r['filled']} 页 / "
                      f"已确认保留 {r['kept_confirmed']} 页")
        if total:
            print(f"共 {total} 页新候选（sk pagetime list/confirm 查看与确认；"
                  f"检索：sk search <库> <词> --year 起止年）")
        else:
            print("（未发现时间候选）")


def cmd_attach(args) -> None:
    if _business_command(args,'attach'):return
    _require_parse_storage(args.library)
    requested = args.engine or getattr(args,'processing_profile',None) or getattr(args,'processing_config',None)
    profile = _processing_args(args, ['vision']) if requested else None
    engines = []
    if profile:
        from src.processing import create_vision_pool
        engines = create_vision_pool(profile, allow_upload=getattr(args,'allow_remote',False))
    elif args.engine:
        if args.engine!='mock':raise SystemExit('本地模型已暂停，请配置云端 OCR。')
        engines = [_make_engine(args.engine, device=args.device)]
    try:
        result = attach(args.library, args.doc_id, args.file, engine=engines[0] if engines else None)
    finally:
        from src.processing import close_vision_pool
        close_vision_pool(engines)
    if getattr(args, "json", False):
        return _json_out(dict(result, doc_id=args.doc_id))
    print(json.dumps(result, ensure_ascii=False))


def cmd_job(args) -> None:
    from src.jobs import archive_jobs, cancel_job, job_detail, list_jobs
    if args.action != "list" and args.archived:
        _die("--archived 仅用于 list", args, 2)
    if args.action in {"archive", "restore"}:
        try:
            result = archive_jobs(args.library, args.job_id, through=args.through,
                                  restore=args.action=="restore", confirm=args.confirm)
        except ValueError as exc:
            _die(str(exc), args, 2)
        if args.json:
            return _json_out(result)
        label = "恢复" if args.action=="restore" else "归档"
        if args.confirm is None:
            print(f"预览{label} {result['count']} 个作业", *result["job_ids"])
            if result["count"]:
                print("确认后重跑相同命令并追加 --confirm", result["token"])
        else:
            print(f"已{label} {result['changed']} 个作业。原件、任务明细和日志保留。")
        return
    if args.through or args.confirm is not None:
        _die("--through 和 --confirm 仅用于 archive 或 restore",args,2)
    if args.action != "list" and args.job_id is None:
        _die("请指定作业编号。",args,2)
    if args.action == "list":
        try:rows = list_jobs(args.library, limit=args.limit, archived=args.archived)
        except ValueError as exc:_die(str(exc),args,2)
        if args.json:
            return _json_out([{k:r[k] for k in r.keys() if k not in {'params','note'}} for r in rows])
        if not rows:
            print("（无作业记录）")
            return
        print(f"{'ID':>4}  {'类型':<7} {'状态':<10} {'引擎':<28} "
              f"{'总量':>4} {'完成':>4} {'跳过':>4} {'失败':>4}  创建时间")
        for r in rows:
            print(f"{r['id']:>4}  {r['kind']:<7} {r['status']:<10} "
                  f"{(r['engine'] or '-')[:28]:<28} "
                  f"{r['total_items']:>4} {r['done_items']:>4} "
                  f"{r['skipped_items']:>4} {r['failed_items']:>4}  {r['created_at']}")
    elif args.action == "status":
        detail = job_detail(args.library, args.job_id)
        if detail is None:
            _die(f"作业 {args.job_id} 不存在",args,2)
        j = detail["job"]
        if args.json:
            return _json_out({"job":{k:j[k] for k in j.keys() if k!='params'}, "items":_rows_to_dicts(detail["items"])})
        if "archived_at" in j.keys() and j["archived_at"]:
            print("已归档",j["archived_at"])
        print(f"作业 #{j['id']}  {j['kind']}  {j['status']}  引擎 {j['engine']}")
        print(f"明细: 总量 {j['total_items']} / 完成 {j['done_items']} / "
              f"跳过 {j['skipped_items']} / 失败 {j['failed_items']}")
        print(f"创建 {j['created_at']}  开始 {j['started_at']}  结束 {j['finished_at']}")
        if j["note"]:
            print(f"备注: {j['note']}")
        for it in detail["items"]:
            tag = {"done": "[完成]", "skipped": "[跳过]", "failed": "[失败]",
                   "pending": "[待办]", "running": "[进行]"}.get(it["status"], it["status"])
            extra = it["reason"] or it["error"] or ""
            doc = f" → doc#{it['document_id']}" if it["document_id"] else ""
            print(f"  {tag} {it['item_path']}{doc} {extra}")
    else:  # cancel
        result = cancel_job(args.library, args.job_id)
        if args.json:return _json_out(result)
        print(result.get("reason") or f"作业 {result['job_id']} 已标记 cancelled")


def cmd_reocr(args) -> None:
    if _business_command(args,'reocr'):return
    as_json = getattr(args, "json", False)
    _require_parse_storage(args.library)
    _prewarm_jieba()  # 必须在 IngestProgress 之前
    profile = _processing_args(args, ['vision'])
    if profile:
        from src.processing import create_vision_pool
        engines = create_vision_pool(profile, allow_upload=getattr(args, 'allow_remote', False))
        args.workers = profile['workers']
    else:
        engines = _make_engine_pool(args.engine, args.device, args.workers)
    engine = engines[0]
    from src.cli_ui import IngestProgress
    from src.jobs import create_job, finish_job
    job_id = create_job(
        args.library, "reocr", engine=engine.name,
        params={"engine": args.engine, "device": args.device,
                "workers": args.workers, "doc_id": args.doc_id, "processing": profile})
    prog = None if as_json else IngestProgress(engine.name)
    try:
        result = reocr(args.library, engine, doc_id=args.doc_id, progress=prog,
                       engines=engines, job_id=job_id)
    except KeyboardInterrupt:
        if prog:
            prog.close("已中断：已完成页均已落库，重新运行 reocr 即续传")
        finish_job(args.library, job_id, "cancelled", note="用户中断")
        if as_json:
            _json_out({"job_id": job_id, "status": "cancelled"})
        raise SystemExit(130)
    except BaseException as exc:
        finish_job(args.library, job_id, "failed", note=type(exc).__name__)
        raise
    finally:
        from src.processing import close_vision_pool
        close_vision_pool(engines)
    if prog:
        prog.close()
    result["job_id"] = job_id
    status = ("cancelled" if result.get("cancelled") else
              "partial" if result.get("failed_pages") or result.get("failed_stages") else "done")
    finish_job(args.library, job_id, status)
    if as_json:
        _json_out(dict(result, status=status))
        if status == "cancelled":
            raise SystemExit(130)
    else:
        print(json.dumps(result, ensure_ascii=False))
    if status == "partial":
        raise SystemExit(2)


def cmd_search(args) -> None:
    from src.cli_ui import (interactive_view, render_full_hit,
                            render_search_grouped, render_search_table)
    from src.cite import citation
    from src.search import search, search_grouped, search_total
    from src.search_expression import QuerySyntaxError
    from src.textnorm import build_match

    mode = "all" if args.all else ("near" if args.near is not None else "or")
    distance = args.near if args.near is not None else 5
    try:
        build_match(args.query, mode=mode, near=distance)
    except QuerySyntaxError as exc:
        _die(str(exc), args, code=2)
    year = None if args.json else _year_hint(args.library, _parse_year(args.year), args.confirmed_only)
    if args.json and args.year:
        year = _parse_year(args.year)
    kw = dict(mode=mode, near=distance, tag=args.tag, doc_type=args.type,
              year=year, confirmed_only=args.confirmed_only)
    # 文献范围：--doc N 或 --docs 1,2,3（圈定后才进入逐页明细视图）
    doc_ids: list[int] | None = None
    if args.doc is not None:
        doc_ids = [args.doc]
    if args.docs:
        doc_ids = sorted({*(doc_ids or []), *(int(x) for x in args.docs.split(","))})
    # 明细视图的条件：圈定文献范围 / 要求全文 / 交互模式；否则默认按文献聚合
    detail = doc_ids is not None or args.full or args.interactive

    # v0.4 字段检索：文献元数据条件（简繁归一后比对）
    fields = _build_doc_filter(args)
    if args.explain:
        if args.json:
            from src.filters import resolve_doc_ids
            with connect(Path(args.library) / LIB_DB_NAME) as conn:
                matched = resolve_doc_ids(conn, fields, doc_ids)
            _json_out({"explain": True, "scope": doc_ids, "matched_doc_ids": matched, "matched_count": None if matched is None else len(matched)})
            return
        _print_explain(args.library, fields, doc_ids)
        return

    # Stage 3 parity: delegate advanced GUI-equivalent queries to catalogue_query
    if (getattr(args, "pub_year_unknown", False) or getattr(args, "item_time_from", None)
            or getattr(args, "item_time_to", None) or getattr(args, "conditions_json", None)
            or getattr(args, "match_unit", "page") != "page"
            or getattr(args, "text_source", "adopted") != "adopted"
            or getattr(args, "custom_filter", None)
            or getattr(args, "sort", None)):
        from gui import catalogue_query
        from gui.search_analysis import SynchronousAnalysis
        from src import edition_scope
        from src.filters import DocFilter, resolve_doc_ids
        from src.service_errors import map_exception
        try:
            conds = json.loads(args.conditions_json) if args.conditions_json else []
            custom = json.loads(args.custom_filter) if args.custom_filter else []
        except json.JSONDecodeError as exc:
            _die(f"条件 JSON 无效：{exc.msg}", args, code=2)
        q = {
            "keyword": args.query,
            "keywordField": "fulltext",
            "keywordMode": mode,
            "keywordNear": distance,
            "keywordOp": "contains",
            "matchUnit": args.match_unit,
            "textSource": args.text_source,
            "conditions": conds,
            "customConditions": custom,
            "docType": args.type or "",
            "tag": args.tag or "",
            "isbn": (fields.isbn or "") if fields is not None else "",
            "pubFrom": str(fields.pub_year_from) if (fields is not None and fields.pub_year_from is not None and fields.pub_year_from > 0) else "",
            "pubTo": str(fields.pub_year_to) if (fields is not None and fields.pub_year_to is not None and fields.pub_year_to < 9999) else "",
            "unknownYearOnly": bool(args.pub_year_unknown),
            "itemTimeFrom": args.item_time_from or "",
            "itemTimeTo": args.item_time_to or "",
            "timeFrom": str(year[0]) if year and year[0] > 1 else "",
            "timeTo": str(year[1]) if year and year[1] < 9999 else "",
            "confirmedOnly": bool(args.confirmed_only),
        }
        if args.limit < 1 or args.offset < 0:
            _die("--limit 须为正整数，--offset 不能为负。", args, code=2)
        try:
            with closing(connect(Path(args.library) / LIB_DB_NAME)) as conn:
                edition_scope.read_scope(conn)
                conn.execute("BEGIN")
                if fields and fields.conds:
                    # Command-line fields constrain the entire Boolean tree,
                    # including branches preceding an explicit OR.
                    doc_ids = resolve_doc_ids(conn, DocFilter(conds=fields.conds), doc_ids)
                analysis = SynchronousAnalysis(conn, q)
                offset = args.offset
                res = None
                while True:
                    remaining = args.limit - (offset - args.offset)
                    page_size = next((n for n in (20, 50, 100) if n >= remaining), 100)
                    page = catalogue_query.execute(conn, q, doc_ids, offset, page_size, args.sort or "relevance",
                                                   bool(args.desc), analysis=analysis)
                    rows = page["rows"][:remaining]
                    keys = {str(row["id"]) for row in rows}
                    if res is None:
                        res = dict(page, rows=[], hits={}, offset=args.offset, limit=args.limit)
                        if "statistics" in res:
                            res["statistics"] = dict(page["statistics"], ready={})
                    res["rows"].extend(rows)
                    res["hits"].update({k: v for k, v in page["hits"].items() if k in keys})
                    if "statistics" in res:
                        res["statistics"]["ready"].update({
                            k: v for k, v in page["statistics"]["ready"].items() if k in keys
                        })
                    offset += len(rows)
                    if not rows or offset >= res["total"] or offset - args.offset >= args.limit:
                        break
        except Exception as exc:
            err = map_exception(exc)
            _die(err.message, args, code=err.exit_code)
        _json_out(res)
        return

    if not detail:
        # 默认视图：按文献聚合（一本书命中 50 次只占一行）
        rows, total = search_grouped(args.library, args.query,
                                     limit=args.limit, offset=args.offset,
                                     doc_ids=doc_ids, fields=fields, **kw)
        if args.json:
            return _json_out({"total": total, "offset": args.offset, "limit": args.limit, "rows": rows})
        render_search_grouped(rows, args.query, total=total,
                              offset=args.offset, limit=args.limit)
        return

    rows = search(args.library, args.query, limit=args.limit,
                  offset=args.offset, doc_ids=doc_ids, fields=fields, **kw)

    if args.json:
        total = search_total(args.library, args.query, doc_ids=doc_ids,
                             fields=fields, **kw)
        payload = [
            {"seq": i + 1 + args.offset, "doc_id": r["doc_id"],
             "title": r["title"], "page_no": r["page_no"],
             "ocr_conf": r["ocr_conf"], "ocr_text": r["ocr_text"],
             "citation": citation(args.library, r["doc_id"], r["page_no"])}
            for i, r in enumerate(rows)
        ]
        return _json_out({"total": total, "offset": args.offset, "limit": args.limit, "rows": payload})

    if not rows:
        print("（无命中）")
        return
    total = search_total(args.library, args.query, doc_ids=doc_ids,
                         fields=fields, **kw)
    render_search_table(rows, args.query, total=total,
                        offset=args.offset, limit=args.limit)

    if args.full:
        for r in rows:
            render_full_hit(r, citation(args.library, r["doc_id"], r["page_no"]),
                            args.query)
    elif args.interactive:
        cits = [citation(args.library, r["doc_id"], r["page_no"]) for r in rows]
        interactive_view(rows, cits, args.query)


def cmd_show(args) -> None:
    """终端显示 OCR 提取文本（要打开原始文件请用 sk open）。"""
    from src.cli_ui import highlighted_text
    from src import edition_scope, location_uri, reader
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        edition_scope.read_scope(conn)
        doc = repo.get_document(conn, args.doc_id)
        if doc is None:
            _die(f"史料 {args.doc_id} 不存在", args)
        if args.page is not None:
            pages = [repo.get_page(conn, args.doc_id, args.page)]
            if pages[0] is None:
                _die(f"doc {args.doc_id} 无第 {args.page} 页", args)
        else:
            pages = conn.execute(
                "SELECT * FROM pages WHERE document_id=? ORDER BY page_no",
                (args.doc_id,),
            ).fetchall()
            if not pages:
                _die(f"doc {args.doc_id} 暂无页面（先 ingest）", args)
        if getattr(args, "json", False):
            lib_uuid = reader.library_uuid(conn)
            out_pages = []
            for p in pages:
                text = p["ocr_text"] or ""
                ver = reader.text_hash(text)
                ident = reader.page_identity(conn, args.doc_id, int(p["page_no"]))
                lr = conn.execute(
                    "SELECT book_page_label FROM page_labels WHERE document_id=? AND scan_page_no=?",
                    (args.doc_id, int(p["page_no"])),
                ).fetchone()
                label = lr[0] if lr else None
                loc = {
                    "libraryUuid": lib_uuid,
                    "documentUuid": ident["documentUuid"],
                    "pageUuid": ident["pageUuid"],
                    "docId": args.doc_id,
                    "pageNo": int(p["page_no"]),
                    "textVersion": ver,
                    "bookPageLabel": label,
                }
                out_pages.append({
                    "page_no": int(p["page_no"]),
                    "page_uuid": ident["pageUuid"],
                    "book_page_label": label,
                    "ocr_conf": p["ocr_conf"],
                    "ocr_engine": p["ocr_engine"],
                    "text_version": ver,
                    "ocr_text": text,
                    "location": loc,
                    "location_uri": location_uri.build_location_uri(loc),
                })
            _json_out({"doc_id": args.doc_id, "title": doc["title"], "pages": out_pages})
            return
        title = doc["title"]
        for p in pages:
            print(f"── doc {args.doc_id} {title} 第{p['page_no']}页 "
                  f"(conf={p['ocr_conf']}, {p['ocr_engine']}) ──")
            body = highlighted_text(p["ocr_text"] or "", args.query or "")
            if isinstance(body, str):
                print(body or "（该页无文本：OCR 未完成或失败）")
            else:
                from rich.console import Console
                Console().print(body or "")
    finally:
        conn.close()


def cmd_list(args) -> None:
    from src.vectors import current_vector_space
    space = current_vector_space(args.library) or '__no_selected_embedding__'
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        rows, total = repo.list_documents(conn, limit=args.limit,
                                          offset=args.offset, vector_model=space)
    finally:
        conn.close()
    if args.json:
        rows_d = _rows_to_dicts(rows)
        for r in rows_d:
            # 向量覆盖率：GUI 全目表要显示「已向量化 81%」这类进度
            pc = r.get("page_count") or 0
            r["vector_ratio"] = round((r.pop("vector_pages") or 0) / pc, 4) if pc else 0.0
        _json_out({"total": total, "offset": args.offset, "limit": args.limit,
                   "rows": rows_d})
        return
    if not rows:
        print("（库为空）")
        return
    for r in rows:
        tags = f"  [{r['tags']}]" if r["tags"] else ""
        meta = " / ".join(x for x in [r["author"], r["pub_year"],
                                      r["doc_type"]] if x)
        meta_s = f"  （{meta}）" if meta else ""
        print(f"[{r['id']:>3}] {r['title']}  {r['pages_done']}/{r['page_count']}页"
              f"  {r['ocr_status']}{meta_s}{tags}")
    if args.offset + len(rows) < total:
        print(f"（共 {total} 条，还有 {total - args.offset - len(rows)} 条，"
              f"--offset {args.offset + len(rows)} 看下一页）")


def cmd_open(args) -> None:
    """调系统默认程序打开库内原始文件，或经 --locate 唤醒已开桌面窗口定位出处。"""
    import os
    import subprocess
    as_json = getattr(args, "json", False)
    if getattr(args, "locate", None):
        from src import location_uri
        if as_json and getattr(args, "list", False):
            _die("--list 与 --locate 不能同时使用。", args, 2)
        location_uri.parse_location_uri(args.locate)  # validate before launching
        exe = os.environ.get("SK_DESKTOP_EXE")
        if exe and Path(exe).is_file():
            if as_json:
                subprocess.Popen([exe, "--locate", args.locate], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return _json_out({"action": "locate", "location_uri": args.locate, "sent": True})
            subprocess.Popen([exe, "--locate", args.locate])
            print(f"已发送定位请求：{args.locate}")
            return
        raise SystemExit("未找到水渠桌面程序。请设置 SK_DESKTOP_EXE 指向 Redstart.exe，或将链接粘贴到桌面端「定位出处」。")
    if args.doc_id is None:
        raise SystemExit("open 需要 doc_id（或传 --locate <uri> 唤醒桌面端定位出处）")
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        doc = repo.get_document(conn, args.doc_id)
        if doc is None:
            raise SystemExit(f"史料 {args.doc_id} 不存在")
        files = repo.list_source_files(conn, args.doc_id)
    finally:
        conn.close()

    if not files:
        raise SystemExit(f"doc {args.doc_id} 无文件记录")

    # --list：多卷册时列出全部候选（默认只取第一条，是已知缺口，见 repo.list_source_files）
    if args.list:
        if as_json:
            paths = []
            for f in files:
                path = Path(args.library) / f["file_path"]
                paths.append({"role": f["role"], "path": str(path), "exists": path.exists()})
            return _json_out({"action": "list", "doc_id": args.doc_id, "files": paths})
        for f in files:
            path = Path(args.library) / f["file_path"]
            print(f"  [{f['role']}] {path}"
                  f"{'' if path.exists() else '  （缺失）'}")
        return

    f = files[0]
    path = Path(args.library) / f["file_path"]
    if not path.exists():
        raise SystemExit(f"文件缺失: {path}")
    os.startfile(str(path))  # Windows 默认程序
    if as_json:
        return _json_out({"action": "open", "doc_id": args.doc_id, "path": str(path), "sent": True})
    print(f"已打开: {path}")


def cmd_export(args) -> None:
    if args.query is None and args.doc is None:
        raise SystemExit("export 需要检索词（位置参数）或 --doc 之一，例如：\n"
                         "  python -m src.cli export D:\\示例库 二二八\n"
                         "  python -m src.cli export D:\\示例库 --doc 3")
    mode = "all" if args.all else ("near" if args.near else "or")
    year = _parse_year(args.year)
    if not getattr(args, "json", False):
        _year_hint(args.library, year, args.confirmed_only)
    written = export(args.library, args.out, doc_id=args.doc, query=args.query,
                     mode=mode, near=args.near or 5, tag=args.tag,
                     doc_type=args.type, limit=args.limit,
                     year=year, confirmed_only=args.confirmed_only,
                     fields=_build_doc_filter(args))
    if getattr(args, "json", False):
        return _json_out({"count": len(written), "files": [str(path) for path in written]})
    if not written:
        print("（无命中，未导出）")
        return
    for w in written:
        print(w)
    print(f"共导出 {len(written)} 份")


def cmd_delete(args) -> None:
    from src.delete import confirm_delete, preview_delete
    keep_files = not getattr(args, "purge_files", False)
    if getattr(args, "preview", False):
        try:
            prev = preview_delete(args.library, args.doc_id, keep_files=keep_files)
        except ValueError as exc:
            _die(str(exc), args, code=2)
        if getattr(args, "json", False):
            _json_out(prev)
            return
        print(f"删除预览：史料「{prev['title']}」(ID {prev['doc_id']}) · {prev['pages']} 页 · 确认令牌 {prev['token']}")
        if prev["drafts"]:
            print(f"⚠ 存在 {prev['drafts']} 份未提交阅读草稿，确认前请先处理。")
        print(f"确认删除：sk delete {args.library} {args.doc_id} --confirm {prev['token']}")
        return
    if getattr(args, "confirm", None):
        try:
            result = confirm_delete(args.library, args.doc_id, args.confirm, keep_files=keep_files)
        except ValueError as exc:
            _die(str(exc), args, code=2)
        if getattr(args, "json", False):
            _json_out(result)
            return
        print(f"已安全删除史料「{result['title']}」(ID {result['doc_id']})，删前副本：{result['recovery_database']}")
        return
    if getattr(args, "json", False):
        _die("为防止误删，--json 模式下请先运行 --preview 获取令牌再传 --confirm TOKEN。", args, code=2)
    result = delete_document(args.library, args.doc_id, keep_files=keep_files)
    if not result["deleted"]:
        print(result["reason"])
        return
    print(f"已删除史料「{result['title']}」(ID {result['doc_id']})，"
          f"移除文件记录 {result['file_rows']} 条")
    if result["removed_physical"]:
        print("同时删除了磁盘原件：")
        for f in result["removed_physical"]:
            print(" -", f)
    elif not result["keep_files"]:
        print("（该史料无独享原件，无需回收）")
    if result["keep_files"]:
        print("（已保留磁盘原件；如需同时删除原件请显式传 --purge-files）")


def cmd_ocr_edit(args) -> None:
    from src.ocredit import edit_page_with_editor, edit_page_with_text
    as_json = getattr(args, "json", False)
    if as_json and (args.text is None) == (args.file is None):
        _die("ocr-edit --json 需要且只接受 --text 或 --file 之一，不启动外部编辑器。", args, 2)
    if args.text is not None:
        result = edit_page_with_text(args.library, args.doc_id, args.page, args.text)
    elif args.file is not None:
        result = edit_page_with_text(args.library, args.doc_id, args.page,
                                     Path(args.file).read_text(encoding="utf-8"))
    else:
        result = edit_page_with_editor(args.library, args.doc_id, args.page)
    if as_json:
        if not result.get("updated") and result.get("reason"):
            _json_out(dict(result, error=result["reason"]))
            raise SystemExit(2)
        return _json_out(result)
    if not result.get("updated"):
        print(result.get("reason", "未更新"))
        return
    print(f"已修正 doc {result['doc_id']} 第 {result['page_no']} 页"
          f"（{result['chars']} 字符），norm/seg 已重算，FTS 已同步")


def cmd_lowconf(args) -> None:
    from src.ocredit import list_lowconf
    if getattr(args, "json", False):
        import math
        if not math.isfinite(args.threshold) or args.limit < 1:
            _die("--threshold 须为有限数值，--limit 须为正整数。", args, 2)
    rows = list_lowconf(args.library, threshold=args.threshold, limit=args.limit)
    if getattr(args, "json", False):
        return _json_out({"threshold": args.threshold, "limit": args.limit,
                          "total": len(rows), "rows": _rows_to_dicts(rows)})
    if not rows:
        print(f"（无 conf < {args.threshold} 的页面）")
        return
    print(f"低置信页（conf < {args.threshold}，按置信度升序，共 {len(rows)} 条）：")
    for r in rows:
        mark = " [已校]" if r["review_status"] == "corrected" else ""
        print(f"  doc {r['document_id']:>3} 第{r['page_no']:>3}页  "
              f"conf={r['ocr_conf']:.4f}  {r['title']}{mark}")
    print("校对：sk ocr-edit <库> <doc_id> <page>（--text 直接改 / 留空调编辑器）")


def cmd_cite(args) -> None:
    from src.cite import citation, export_bib
    if args.list_fields:
        _cite_list_fields(args)
        return
    if args.bib:
        ids = [args.doc_id] if args.doc_id else None
        path = export_bib(args.library, out=args.out, doc_ids=ids)
        if ids is not None:
            n = 1
        else:
            with connect(Path(args.library) / LIB_DB_NAME) as conn:
                n = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
        if args.json:
            _json_out({"bib": str(path), "count": n})
            return
        print(f"Zotero .bib 已导出（{n} 条）: {path}")
        return
    if args.doc_id is None:
        _die("cite 需要 doc_id（或 --bib 导出全部 / --list-fields 查看模板字段）", args)
    try:
        text = citation(args.library, args.doc_id, page_no=args.page,
                        style=args.style)
    except ValueError as e:
        # 自定义模板渲染失败：报错字段 + 合法字段名（审阅意见 2）
        _die(f"✗ {e}", args)
    if args.json:
        from src.cite import available_styles, template_fields
        from src.pagelabel import lookup_label
        from src import edition_scope, location_uri, reader
        label = (lookup_label(args.library, args.doc_id, args.page)
                 if args.page is not None else None)
        loc = None
        loc_uri = None
        if args.page is not None:
            with connect(Path(args.library) / LIB_DB_NAME) as conn:
                edition_scope.read_scope(conn)
                pg = repo.get_page(conn, args.doc_id, args.page)
                if pg is not None:
                    ident = reader.page_identity(conn, args.doc_id, args.page)
                    loc = {
                        "libraryUuid": ident["libraryUuid"],
                        "documentUuid": ident["documentUuid"],
                        "pageUuid": ident["pageUuid"],
                        "docId": args.doc_id,
                        "pageNo": args.page,
                        "textVersion": reader.text_hash(pg["ocr_text"] or ""),
                        "bookPageLabel": label,
                    }
                    loc_uri = location_uri.build_location_uri(loc)
        _json_out({
            "doc_id": args.doc_id,
            "page_no": args.page,
            "style": args.style,
            "citation": text,
            # 原书页码标注：GUI「引用」卡片要区分「原书 p.28」与「扫描页 37」
            "page_label": label,
            "page_is_labeled": label is not None,
            "location": loc,
            "location_uri": loc_uri,
            # 自定义模板可用的全部字段（与 sk cite --list-fields 同源）
            "fields": template_fields(args.library, args.doc_id, args.page),
            # 风格选择器的候选（内置 5 种 + config [cite].style_<name>）
            "available_styles": available_styles(args.library),
        })
        return
    print(text)


def _cite_list_fields(args) -> None:
    """打印自定义模板全部可用字段 + 示例值（取库内第一条 document）。"""
    from src.cite import TEMPLATE_FIELDS, template_fields
    from src.db import connect
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        row = conn.execute(
            "SELECT id FROM documents ORDER BY id LIMIT 1").fetchone()
    finally:
        conn.close()
    example = None
    if row is not None:
        try:
            example = template_fields(args.library, row["id"], page_no=1)
        except Exception:
            example = None
    if args.json:
        _json_out({"fields": [
            {"name": name, "desc": desc,
             "example": (str(example.get(name, "")) if example else "")}
            for name, desc in TEMPLATE_FIELDS.items()]})
        return
    print('自定义引注模板可用字段（在 <库>/config.toml [cite] 节写 style_<名> = "<模板>"）：')
    print('示例：style_mynote = "{author_fallback}：《{title}》，第{page_label}页。"')
    print()
    for name, desc in TEMPLATE_FIELDS.items():
        sample = ""
        if example is not None:
            v = str(example.get(name, ""))
            sample = f"  例: {v[:30]}" if v else "  例: （空）"
        print(f"  {{{name}}}".ljust(18) + f"{desc}{sample}")
    print()
    print("未标注原书页码时 {page_label} 输出 p.扫描页序（保留翻书定位依据）。")


def cmd_pagelabel(args) -> None:
    from src.pagelabel import (anchor_fill, confirm_label, export_labels_csv,
                               get_labels, import_labels_csv, scan_candidates,
                               set_label, shift_labels)
    as_json = bool(getattr(args, "json", False))
    if args.action == "scan":
        r = scan_candidates(args.library, args.doc_id)
        if as_json:
            _json_out(r); return
        print(f"扫描完成：文本层候选 {r['textlayer']} / OCR 正则候选 {r['regex']} / "
              f"已确认保留 {r['kept_confirmed']}")
        for c in r["candidates"]:
            print(f"  第{c['scan_page_no']}页 → 「{c['book_page_label']}」"
                  f"（{c['source']}，待确认）")
        print(f"确认：sk pagelabel confirm {args.library} {args.doc_id} <页> [标签]；"
              f"批量：sk pagelabel anchor {args.library} {args.doc_id} <扫描页> <原书页>")
    elif args.action == "anchor":
        # 锚点批量：第 args.page 张扫描页 = 原书第 args.label 页
        r = anchor_fill(args.library, args.doc_id, args.page, int(args.label))
        if as_json:
            _json_out(r); return
        print(f"锚点填充完成：{r['filled']} 页已按偏移 {r['offset']} 自动标号（confirmed）")
        print("例外页（插图/扉页）可用 set 单独修正；整体偏移可用 shift ±n")
    elif args.action == "shift":
        r = shift_labels(args.library, args.doc_id, int(args.label))
        if as_json:
            _json_out(r); return
        print(f"平移 {r['delta']:+d}：已调整 {r['moved']} 条"
              + (f"，跳过非数字标签 {len(r['skipped'])} 条" if r["skipped"] else ""))
    elif args.action == "export":
        path = export_labels_csv(args.library, args.doc_id, args.file)
        if as_json:
            _json_out({"file": str(path)}); return
        print(f"页码映射已导出: {path}（用 Excel/WPS 批量编辑后 import 回灌）")
    elif args.action == "import":
        if not args.file:
            _die("import 需要 --file <csv 路径>", args, code=2)
        r = import_labels_csv(args.library, args.doc_id, args.file)
        if as_json:
            _json_out(r); return
        print(f"已从 CSV 导入 {r['imported']} 条页码映射")
    elif args.action == "set":
        r = set_label(args.library, args.doc_id, args.page, args.label,
                      volume=args.volume, issue=args.issue)
        if as_json:
            _json_out(r); return
        print(f"已录入: 第{r['scan_page_no']}页 → 「{r['book_page_label']}」（confirmed）")
    elif args.action == "confirm":
        r = confirm_label(args.library, args.doc_id, args.page, args.label)
        if not r.get("confirmed"):
            _die(r.get("reason", "确认失败"), args)
        if as_json:
            _json_out(r); return
        print(f"已确认: 第{r['scan_page_no']}页 → 「{r['book_page_label']}」")
    else:  # list
        rows = get_labels(args.library, args.doc_id)
        if as_json:
            _json_out({"doc_id": args.doc_id, "rows": rows}); return
        if not rows:
            print(f"（doc {args.doc_id} 暂无页码映射；先 sk pagelabel scan/anchor）")
            return
        for r in rows:
            vol = f" 卷{r['volume']}" if r["volume"] else ""
            iss = f" 册{r['issue']}" if r["issue"] else ""
            state = "✓已确认" if r["confidence"] == "confirmed" else "…候选"
            print(f"  第{r['scan_page_no']:>3}页 → 「{r['book_page_label']}」"
                  f"{vol}{iss}  [{r['source']}] {state}")


def cmd_doctime(args) -> None:
    """条目级时间标注：get / set / clear（每篇文献 0..1 条明确起止日／年）。"""
    from src import item_time
    from src.db import connect, LIB_DB_NAME
    from src.repo import get_document
    db_path = Path(args.library) / LIB_DB_NAME
    if not db_path.exists():
        _die(f"资料库不存在: {args.library}", args)
    with connect(db_path) as conn:
        if get_document(conn, args.doc_id) is None:
            _die(f"文献不存在: #{args.doc_id}", args)
        try:
            if args.action == "get":
                value = item_time.get_item_time(conn, args.doc_id)
            elif args.action == "set":
                if not args.value:
                    _die("set 需要明确时间表达，例如: sk doctime <库> set 16 1936-03-18", args)
                with conn:
                    value = item_time.set_item_time(conn, args.doc_id, args.value)
            else:
                with conn:
                    item_time.clear_item_time(conn, args.doc_id)
                value = None
        except ValueError as exc:
            _die(str(exc), args, code=2)
    if args.json:
        _json_out({"doc_id": args.doc_id, "action": args.action, "item_time": value})
        return
    if value is None:
        print(f"文献 #{args.doc_id} 条目时间：未标注")
    else:
        print(f"文献 #{args.doc_id} 条目时间：{value['rawText']} "
              f"（{value['startIso']} ~ {value['endIso']}，{value['calendar']}/{value['precision']}）")


def cmd_pagetime(args) -> None:
    """页面级时间标注：scan（正则/--llm 补漏）/ set / confirm / list / CSV。"""
    from src.pagetime import (CALENDAR_NAMES, confirm_time, export_times_csv, get_times,
                              import_times_csv, llm_fill, scan_times, set_time)
    as_json = getattr(args, "json", False)
    identity = {"doc_id": args.doc_id, "action": args.action}
    if args.action == "scan":
        if args.llm and not getattr(args, "allow_remote", False):
            _die("pagetime scan --llm 会将无候选页正文发送至配置的 LLM 服务；请显式传入 --allow-remote。", args, code=2)
        r = scan_times(args.library, args.doc_id)
        if as_json:
            if args.llm:
                r["llm"] = llm_fill(args.library, args.doc_id, _provider_or_exit(args.library))
            return _json_out(identity | r)
        print(f"正则扫描完成：新候选 {r['filled']} 页 / 已确认保留 {r['kept_confirmed']} 页")
        for c in r["candidates"][:20]:
            span = c["date_start"] + (f" ~ {c['date_end']}"
                                      if c.get("date_end") and c["date_end"] != c["date_start"] else "")
            print(f"  第{c['scan_page_no']}页 → {span}"
                  f"（原文「{c['time_label']}」，{CALENDAR_NAMES[c['calendar']]}，待确认）")
        if len(r["candidates"]) > 20:
            print(f"  …共 {len(r['candidates'])} 条候选")
        if args.llm:
            provider = _provider_or_exit(args.library)
            print("LLM 补漏中（正则无命中的页批量抽取）…")
            lr = llm_fill(args.library, args.doc_id, provider)
            print(f"LLM 补漏完成：新增 {lr['filled']} 页 / {lr['batches']} 批 / "
                  f"跳过 {lr['skipped']} 页（JSON 解析失败批次）")
            for reason, count in lr.get("rejected", {}).items():
                print(f"  未采纳 {count} 项（{reason}）")
        print(f"确认：sk pagetime confirm {args.library} {args.doc_id} <页> [年]；"
              f"检索：sk search <库> <词> --year 1930-1940")
    elif args.action == "set":
        if args.page is None or args.year is None:
            raise SystemExit("set 需要 <页> <公元年>，如: sk pagetime <库> set 16 5 1931")
        r = set_time(args.library, args.doc_id, args.page, args.year,
                     label=args.label,
                     date_start=args.date, date_end=args.date_end)
        if not r.get("set"):
            raise SystemExit(r.get("reason", "录入失败"))
        if as_json:
            return _json_out(identity | r)
        span = r["date_start"] + (f" ~ {r['date_end']}" if r["date_end"] else "")
        print(f"已录入: 第{r['scan_page_no']}页 → {span}（confirmed）")
    elif args.action == "confirm":
        if args.page is None:
            raise SystemExit("confirm 需要 <页> [修正年]，如: sk pagetime <库> confirm 16 5")
        r = confirm_time(args.library, args.doc_id, args.page, args.year)
        if not r.get("confirmed"):
            raise SystemExit(r.get("reason", "确认失败"))
        if as_json:
            return _json_out(identity | r)
        print(f"已确认: 第{r['scan_page_no']}页 → {r['year_int']} 年")
    elif args.action == "export":
        path = export_times_csv(args.library, args.doc_id, args.file)
        if as_json:
            return _json_out(dict(identity, file=str(path)))
        print(f"页面时间已导出: {path}（用 Excel/WPS 批量编辑后 import 回灌）")
    elif args.action == "import":
        if not args.file:
            raise SystemExit("import 需要 --file <csv 路径>")
        r = import_times_csv(args.library, args.doc_id, args.file)
        if as_json:
            return _json_out(identity | r)
        print(f"已从 CSV 导入 {r['imported']} 条页面时间")
    else:  # list
        rows = get_times(args.library, args.doc_id)
        if as_json:
            return _json_out(dict(identity, rows=rows))
        if not rows:
            print(f"（doc {args.doc_id} 暂无时间标注；先 sk pagetime scan {args.doc_id}）")
            return
        for r in rows:
            state = "✓已确认" if r["confidence"] == "confirmed" else "…候选"
            span = (r["date_start"] or str(r["year_int"]))
            if r["date_end"] and r["date_end"] != r["date_start"]:
                span += f" ~ {r['date_end']}"
            label = f"（原文「{r['time_label']}」）" if r["time_label"] else ""
            print(f"  第{r['scan_page_no']:>3}页 → {span}{label}"
                  f"  [{r['source']}] {CALENDAR_NAMES[r['calendar']]} · {state}")


def cmd_bookmark(args) -> None:
    from src.bookmark import (add_bookmark, import_from_pdf, list_bookmarks,
                              refresh_page_labels, remove_bookmark)
    if args.action == "list":
        rows = list_bookmarks(args.library, args.doc_id)
        if args.json:
            _json_out({"doc_id": args.doc_id, "total": len(rows), "rows": rows})
            return
        if not rows:
            print(f"（doc {args.doc_id} 暂无书签；"
                  f"sk bookmark import {args.library} {args.doc_id} 可从 PDF 目录导入）")
            return
        for b in rows:
            indent = "  " * (b["level"] - 1)
            page = (f"p.{b['book_page_label']}" if b["book_page_label"]
                    else f"扫描页{b['scan_page_no']}")
            print(f"  {indent}{b['title']}  ……  {page}")
    elif args.action == "add":
        r = add_bookmark(args.library, args.doc_id, args.title, args.page,
                         level=args.level)
        if args.json:
            _json_out({"doc_id": args.doc_id, "action": "add", **r})
            return
        print(f"已加书签: {r['title']} → 扫描页{r['scan_page_no']}"
              + (f"（原书 p.{r['book_page_label']}）" if r["book_page_label"] else ""))
    elif args.action == "remove":
        r = remove_bookmark(args.library, args.doc_id, args.title)
        if args.json:
            _json_out({"doc_id": args.doc_id, "action": "remove", **r})
            return
        print(f"已删除 {r['removed']} 条书签" if r["removed"] else "未找到该书签")
    elif args.action == "refresh":
        r = refresh_page_labels(args.library, args.doc_id)
        if args.json:
            _json_out({"doc_id": args.doc_id, "action": "refresh", **r})
            return
        print(f"已回填 {r['refreshed']} 条书签的原书页码")
    else:  # import
        r = import_from_pdf(args.library, args.doc_id)
        if args.json:
            _json_out({"doc_id": args.doc_id, "action": "import", **r})
            return
        if r["imported"] == 0:
            print(r.get("reason", "导入失败"))
            return
        print(f"已从 PDF 目录导入 {r['imported']} 条书签（{r['pdf']}）")
        print("提示：页码映射补标后用 sk bookmark refresh 回填原书页码")


_META_FIELDS = ("title", "author", "doc_type", "publisher",
                "pub_place", "pub_year", "isbn")


def _is_isbn(s: str) -> bool:
    digits = s.replace("-", "").replace(" ", "")
    return digits.isdigit() and len(digits) in (10, 13)


def _apply_meta(conn, doc_id: int, fields: dict, source: str) -> list[str]:
    """把非空 fields 更新到 documents（含 meta_source），返回更新的列名。

    实现已上提到 src.repo.apply_meta（GUI 复用同一条路径）；此处保留薄封装
    以兼容既有调用与 tests/test_meta_v032.py。
    """
    from src.repo import apply_meta
    return apply_meta(conn, doc_id, fields, source)


def _meta_wizard(library, doc_id: int, doc) -> None:
    """tty 元数据向导：逐字段问答（回车=保留 / x=清空 / 新值=修改）。"""
    conn = connect(Path(library) / LIB_DB_NAME)
    try:
        print("┈ 元数据向导（回车=保留当前值，x=清空，输入新值=修改）┈")
        fields: dict[str, str | None] = {}
        for col in _META_FIELDS:
            cur = doc[col] or ""
            try:
                v = input(f"{col} [{cur or '—'}]: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n（已取消，未写入）")
                return
            if v == "":
                continue
            fields[col] = "" if v.lower() == "x" else v
        if not fields:
            print("（无修改）")
            return
        print("── 修改汇总 ──")
        for col, new in fields.items():
            print(f"  {col}: {doc[col] or '—'} → {new or '（空）'}")
        try:
            ok = input("确认写入？[Y/n]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n（已取消，未写入）")
            return
        if ok in ("n", "no"):
            print("（已取消，未写入）")
            return
        updated = _apply_meta(conn, doc_id, fields, "manual")
        print(f"✓ 已更新 doc {doc_id}: {', '.join(updated)}")
        # 等价参数式命令回显（可复制复用）
        parts = [f"--{c} {fields[c]!r}" for c in fields if fields[c]]
        if parts:
            print(f"等价命令: sk meta {library} {doc_id} " + " ".join(parts))
    finally:
        conn.close()


def cmd_meta(args) -> None:
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        doc = repo.get_document(conn, args.doc_id)
        if doc is None:
            _die(f"史料 {args.doc_id} 不存在", args)

        # --fetch：网络自动注入（多源回退；空结果清晰提示，绝不静默）
        if args.fetch:
            if not getattr(args, "allow_remote", False):
                _die("meta --fetch 会联网查询 OpenLibrary/GoogleBooks；请显式传入 --allow-remote。", args, code=2)
            data = _meta_fetch(args, doc)
            if args.json:
                _json_out(data)
            else:
                _print_meta_fetch(data, doc, args.library)
            return

        has_edit = (args.title or args.author or args.doc_type or args.archive
                    or args.identifier or args.date or args.publisher
                    or args.pub_place or args.pub_year or args.isbn)
        if not has_edit:
            # --json：机器调用者永远要字段快照，不受 tty 判断影响
            if args.json:
                _json_out({"doc_id": args.doc_id,
                           "fields": {k: doc[k] for k in repo.META_FIELDS_ALL},
                           "meta_source": doc["meta_source"]})
                return
            # 无参数：tty 进向导（--manual 主推快捷方式），非 tty 显示当前值
            if args.manual or (sys.stdin.isatty() and sys.stdout.isatty()):
                if not (sys.stdin.isatty() and sys.stdout.isatty()):
                    raise SystemExit("--manual 需要交互终端（非 tty 下请用参数式编辑）")
                _meta_wizard(args.library, args.doc_id, doc)
            else:
                for k in ("author", "doc_type", "source_archive", "identifier",
                          "date_display", "publisher", "pub_place", "pub_year",
                          "isbn", "meta_source"):
                    print(f"  {k}: {doc[k] or '—'}")
                print("（终端下直接运行 sk meta <库> <doc_id> 进入录入向导）")
            return
        # 参数式编辑（含 --isbn）；meta_source 记 manual
        fields: dict[str, str | None] = {}
        for arg, col in ((args.title, "title"), (args.author, "author"),
                         (args.doc_type, "doc_type"),
                         (args.publisher, "publisher"),
                         (args.pub_place, "pub_place"),
                         (args.pub_year, "pub_year"), (args.isbn, "isbn")):
            if arg is not None:
                fields[col] = arg
        for arg, col in ((args.archive, "source_archive"),
                         (args.identifier, "identifier"),
                         (args.date, "date_display")):
            if arg is not None:
                fields[col] = arg
        # 常规列与遗留三列现在走同一条 UPDATE（repo.apply_meta 扩到 META_FIELDS_ALL）
        updated = _apply_meta(conn, args.doc_id, fields, "manual") if fields else []
        if args.json:
            _json_out({"doc_id": args.doc_id, "updated": updated,
                       "fields": fields})
            return
        print(f"已更新 doc {args.doc_id}: {', '.join(updated) or '（无）'}")
    finally:
        conn.close()


def _meta_fetch(args, doc) -> dict:
    """--fetch <ISBN或书名>：多源回退查询 → （非 JSON 时）预览确认 → 回填。

    返回结构化结果，人类输出与 --json 共用同一份数据（避免两处各查一次网络）：
      {"doc_id","query","query_kind","tried","hit","source",
       "writable","skipped","overwrite","updated","written","requires_confirm"}
    ⚠ --json 下不交互、不写库，只给方案（requires_confirm=true）；实际回填请
      用参数式编辑（sk meta <库> <id> --author X …），GUI 走的也是那条路。
    """
    from src.bookmeta import fetch_meta

    q = args.fetch.strip()
    isbn = q if _is_isbn(q) else None
    title = None if isbn else q
    out: dict = {
        "doc_id": args.doc_id, "query": q,
        "query_kind": "isbn" if isbn else "title",
        "tried": [], "hit": False, "source": None,
        "writable": {}, "skipped": [], "overwrite": [],
        "updated": [], "written": False, "requires_confirm": False,
    }
    meta, tried = fetch_meta(args.library, isbn=isbn, title=title,
                             author=(doc["author"] or None) if title else None)
    out["tried"] = list(tried)
    if meta is None:
        return out
    out["hit"] = True
    out["source"] = getattr(meta, "source", None)
    filled = meta.filled_fields()
    writable = {k: v for k, v in filled.items() if k in _META_FIELDS and v}
    out["writable"] = writable
    out["skipped"] = [k for k in writable if doc[k] and not args.force]
    overwrite = [k for k in writable if not doc[k] or args.force]
    out["overwrite"] = overwrite

    if not overwrite:
        return out
    if args.json:
        out["requires_confirm"] = True
        return out
    try:
        ok = input("回填以上空缺字段？[Y/n]: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        ok = "n"
    if ok in ("n", "no"):
        return out
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        fields = {k: writable[k] for k in overwrite}
        out["updated"] = _apply_meta(conn, args.doc_id, fields, meta.source)
        out["written"] = bool(out["updated"])
    finally:
        conn.close()
    return out


def _print_meta_fetch(data: dict, doc, library) -> None:
    """_meta_fetch 结果的人类输出（保持原有措辞，便于比对旧行为）。"""
    q, isbn = data["query"], (data["query"] if data["query_kind"] == "isbn" else None)
    print(f"查询: {'ISBN ' + isbn if isbn else '书名《' + q + '》'}")
    if not data["hit"]:
        print(f"✗ 未命中：已尝试 {'、'.join(data['tried'])}（查询: "
              f"{'isbn=' + isbn if isbn else 'title=' + q}）。")
        print("  民国出版物/内部资料/档案汇编在这两个源基本无收录（计划 §9 预期风险）；")
        print("  若长期未命中且本机需代理上网，请确认代理对 openlibrary.org / "
              "googleapis.com 可达（网络失败与无结果同样显示为未命中）。")
        print(f"  建议直接手动录入: sk meta {library} {data['doc_id']} --manual")
        return
    print(f"✓ 命中（来源: {data['source']}）：")
    for k in _META_FIELDS:
        if k in data["writable"]:
            mark = "→" if k in data["overwrite"] else "（已有，跳过）"
            print(f"  {k}: {doc[k] or '—'} {mark} {data['writable'][k]}")
    if not data["overwrite"]:
        print("（查得字段库内均已非空；如需覆盖加 --force）")
        return
    if not data["written"]:
        print("（已取消，未写入）")
        return
    print(f"✓ 已回填 doc {data['doc_id']}: {', '.join(data['updated'])}"
          f"（来源 {data['source']}）")


def cmd_backup(args) -> None:
    from src.cli_ui import IngestProgress
    if getattr(args, "estimate", False):
        from src.backup import backup_space
        try:
            plan = backup_space(args.library)
        except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
            _die(str(exc), args)
        if args.json:
            _json_out({"space": plan, "enough": all(item["enough"] for item in plan)})
        else:
            for item in plan:
                print(f"{item['volume']} · {'、'.join(item['parts'])} · 预计需 {item['required_bytes']:,} 字节，"
                      f"可用 {item['free_bytes']:,} 字节" + ("" if item["enough"] else "，空间不足"))
        return

    # --json：stdout 只能有一个 JSON 值，进度条（含收尾的耗时行）必须让路
    prog = None if args.json else IngestProgress("backup")
    try:
        result = backup(args.library, note=args.note, progress=prog)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as e:
        if prog is not None:
            prog.close(f"失败: {e}")
        _die(str(e), args)
    except KeyboardInterrupt:
        if prog is not None:
            prog.close("已中断：快照未生成")
        raise
    if prog is not None:
        prog.close(f"快照 {result['files']} 个文件，"
                   f"{result['bytes'] / 1024 / 1024:.1f} MB")
    s = result["stats"]
    if args.json:
        _json_out({"snapshot": str(result["snapshot"]),
                   "files": result["files"], "bytes": result["bytes"],
                   "stats": s, "verified": result["verified"],
                   "format_version": result["format_version"]})
        return
    print(f"快照已生成: {result['snapshot']}")
    print(f"文件数: {result['files']}  大小: {result['bytes'] / 1024 / 1024:.1f} MB")
    print(f"库统计: 史料 {s.get('documents', '?')} / 页面 {s.get('pages', '?')} / schema v{s.get('schema_version', '?')}")


def cmd_restore(args) -> None:
    try:
        result = restore(args.library, args.snapshot)
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        _die(str(exc), args)
    if getattr(args, "json", False):
        return _json_out(result)
    print(f"已从快照恢复: {result['snapshot']}")
    if result["pre_restore_backup"]:
        print(f"恢复前自动备份: {result['pre_restore_backup']}")
    if result["migrations_applied_after_restore"]:
        print(f"恢复后补跑迁移: {result['migrations_applied_after_restore']}")
    s = result["stats"]
    print(f"库统计: 史料 {s.get('documents', '?')} / 页面 {s.get('pages', '?')} / schema v{s.get('schema_version', '?')}")


def cmd_backup_verify(args) -> None:
    try:
        result = verify_backup(args.snapshot)
    except Exception as exc:
        if args.json and hasattr(exc, 'checks'):
            _json_out({"error": str(exc), "valid": False, "checks": exc.checks})
            raise SystemExit(1)
        _die(str(exc), args)
    if args.json:
        _json_out(result)
    else:
        m = result["manifest"]
        print(f"快照校验通过: {result['snapshot']}")
        print(f"格式 v{result['format_version']} · 应用 {m.get('app_version', 'legacy')} · "
              f"schema {m.get('schema_version', '?')} · {result['members']} 个成员")
        for warning in result["warnings"]:
            print(f"⚠ {warning}")


def cmd_storage_detach(args) -> None:
    from src.doctor import detach_originals
    try:
        result = detach_originals(args.library, args.confirm)
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        _die(str(exc), args, code=2)
    if args.json:
        _json_out(result)
    elif args.confirm:
        print(f"已分离 {result['detached']} 个原件。")
    else:
        print(f"共 {result['count']} 个硬链接原件，需复制 {result['bytes']} 字节。")
        for path in result['sample']:
            print(path)
        if result['count']:
            print(f"请先保留完整快照，确认分离时传 --confirm {result['token']}")


def cmd_storage_orphans(args) -> None:
    from src.doctor import storage_orphans
    try:result=storage_orphans(args.library,args.quarantine)
    except (ValueError,OSError,RuntimeError) as exc:_die(str(exc),args)
    if args.json:_json_out(result)
    else:
        for row in result['files']:print(f"{row['path']} ({row['bytes']} B)")
        if 'quarantined' in result:print(f"已隔离 {result['quarantined']} 个文件。",result.get('directory',''))
        else:print(f"可隔离 {result['count']} 个文件。确认本清单时传 --quarantine {result['token']}")


def cmd_ocr_audit(args) -> None:
    from src.ocr.audit import audit
    try:
        report = audit(args.library, doc_id=args.doc, after=args.after, limit=args.limit)
    except (OSError, ValueError, sqlite3.Error) as exc:
        _die(str(exc), args, code=2)
    if args.json:
        _json_out(report)
        return
    print(f"核对 {report['scanned']} 页，未完成 {report['pending']} 页，建议看原图 {report['flagged']} 页。")
    for row in report['rows']:
        reasons = '、'.join(report['labels'][code] for code in row['reasons'])
        protected = '（已校对）' if row['corrected'] else ''
        print(f"文献 #{row['doc_id']} 第 {row['page_no']} 扫描页{protected}　{reasons}")
    if report['next_after'] is not None:
        print(f"继续核对请加 --after {report['next_after']}")


def cmd_doctor(args) -> None:
    from src.doctor import doctor
    result = doctor(args.library, quick=getattr(args, 'quick', False))
    if args.json:
        _json_out(result)
    else:
        print("库体检: " + ("通过" if result["ok"] else "发现错误"))
        for msg in result["errors"]:
            print(f"✗ {msg}")
        for msg in result["warnings"]:
            print(f"⚠ {msg}")
        print(json.dumps(result["checks"], ensure_ascii=False, indent=2, default=str))
    if not result["ok"]:
        raise SystemExit(2)


def cmd_models(args) -> None:
    if args.action.startswith('service') or args.action.startswith('check-'):
        from src.cli_business import model_services
        return model_services(args)
    from src import models
    if args.action=='profiles':
        from src.processing import profiles,public_profile
        result={'profiles':[public_profile(p) for p in profiles()]}
    elif args.action=='config-import':
        from src.processing import public_profile
        from src.model_access.profiles import import_profile
        if not args.source:_die('需要提供 TOML 配置文件',args)
        result=public_profile(import_profile(args.source))
    elif args.action=='test':
        from src.processing import resolve_profile,test_profile
        result=test_profile(resolve_profile(args.source))
    elif args.action=='validate':
        from src.processing import resolve_profile, public_profile
        if not args.source:_die('需要提供 TOML 配置文件',args)
        result={'valid':True,'profile':public_profile(resolve_profile(config_file=args.source))}
    elif args.action=='adapters':
        from src.model_access.registry import public_descriptors
        result={'adapters':{key:value for key,value in public_descriptors().items() if key in {'openai-vision','openai-embed'}}}
    elif args.action == "status":
        result = models.status()
    elif args.action == "fetch":
        raise SystemExit('本地模型已暂停；已有模型文件保留，请配置云端服务。')
    else:
        if not args.source:
            _die("models import 需要提供缓存目录", args)
        raise SystemExit('本地模型已暂停；请使用 models config-import 导入云端 TOML。')
    if args.json:
        _json_out(result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_tag(args) -> None:
    as_json = bool(getattr(args, "json", False))
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        expected_uuid = getattr(args, "uuid", None)
        if expected_uuid is not None:
            from src.service_errors import ServiceError
            if not expected_uuid or args.action == "list" or args.docs is not None or args.doc_id is None:
                _die("--uuid 只用于单篇 tag add/remove，不能与 --docs 混用。", args, code=2)
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM documents WHERE id=? AND uuid=?",
                                (args.doc_id, expected_uuid)).fetchone():
                raise ServiceError("conflict", "文献身份已改变，请重新核对后再修改标签。", exit_code=2)
        # 批量通道：--docs 1,2,3（add/remove）；单史料：位置参数 doc_id
        if args.docs:
            doc_ids = [int(x) for x in args.docs.split(",") if x.strip()]
        elif args.doc_id is not None:
            doc_ids = [args.doc_id]
        else:
            doc_ids = []
        if args.action == "add":
            if not doc_ids or not args.name:
                _die("用法: sk tag <库> add <doc_id|--docs 1,2,3> <标签名>", args, code=2)
            for did in doc_ids:
                repo.add_tag(conn, did, args.name)
                if not as_json:
                    print(f"已为史料 {did} 添加标签: {args.name}")
            conn.commit()
            if as_json:
                _json_out({"action": "add", "tag": args.name, "doc_ids": doc_ids})
        elif args.action == "remove":
            if not doc_ids or not args.name:
                _die("用法: sk tag <库> remove <doc_id|--docs 1,2,3> <标签名>", args, code=2)
            for did in doc_ids:
                repo.remove_tag(conn, did, args.name)
                if not as_json:
                    print(f"已为史料 {did} 移除标签: {args.name}")
            conn.commit()
            if as_json:
                _json_out({"action": "remove", "tag": args.name, "doc_ids": doc_ids})
        else:  # list
            if args.doc_id is not None:
                rows = repo.list_tags(conn, args.doc_id)
                if as_json:
                    _json_out({"doc_id": args.doc_id, "tags": [r["name"] for r in rows]})
                else:
                    for r in rows:
                        print(r["name"])
            else:
                rows = repo.list_tags(conn)
                if as_json:
                    _json_out({"tags": [{"name": r["name"], **({"count": r["n"]} if "n" in r.keys() else {})} for r in rows]})
                else:
                    for r in rows:
                        if "n" in r.keys():
                            print(f"{r['name']}  ({r['n']} 条史料)")
                        else:
                            print(r["name"])
        conn.commit()
    finally:
        conn.close()


def cmd_fts(args) -> None:
    from src.fts import index_status
    try:
        if args.action == "check":
            result = {"ok": fts_check(args.library)}
        elif args.action == "rebuild":
            def progress(n):
                if not args.json:
                    print(f"已重新分词 {n} 页", file=sys.stderr, flush=True)
            result = {"ok": True, "resegmented": fts_rebuild(args.library, progress=progress)}
        else:
            result = index_status(args.library, optimize=args.action == "optimize")
    except (ValueError, RuntimeError, OSError, sqlite3.Error) as exc:
        _die(str(exc), args, code=2)
    if args.json:
        _json_out(result)
    elif args.action == "check":
        print("FTS 索引一致性: " + ("OK" if result["ok"] else "不一致！建议执行 fts rebuild"))
    elif args.action == "rebuild":
        print(f"FTS 索引已重建，重新分词 {result['resegmented']} 页")
    else:
        print(f"共 {result['pages']} 页，旧分词 {result['legacy_pages']} 页，数据库 {result['database_bytes']} 字节。")
        print("待补建索引", ", ".join(result["missing_indexes"]) or "无")
    if not result.get("ok", True):
        raise SystemExit(2)


def cmd_stats(args) -> None:
    conn = connect(Path(args.library) / LIB_DB_NAME)
    try:
        s = repo.stats(conn)
    finally:
        conn.close()
    if args.json:
        # 向量覆盖走 page_vectors 聚合（repo.stats 只管库表，不碰向量）
        from src.vectors import vector_stats, current_vector_space
        s["vector"] = vector_stats(args.library, model=current_vector_space(args.library) or '__no_selected_embedding__')
        _json_out(s)
        return
    v = None
    try:
        from src.vectors import vector_stats, current_vector_space
        v = vector_stats(args.library, model=current_vector_space(args.library) or '__no_selected_embedding__')
    except Exception:                     # 向量模块不可用不该拖垮统计
        v = None
    print(f"史料: {s['documents']}  文件: {s['files']}  页面: {s['pages']}")
    yr = s["year_range"]
    print(f"库体积: {s['db_size_mb']} MB  年份跨度: "
          + (f"{yr['min']}–{yr['max']}" if yr["min"] is not None else "（无时间标注）"))
    if v:
        print(f"向量: {v['vectorized_pages']}/{v['done_pages']} 页"
              f"（模型 {v['model'] or '未嵌入'}）")
    print(f"页面状态: {s['pages_by_status']}")
    print(f"OCR 引擎: {s['engines']}")
    print(f"低置信度页(<0.85): {s['low_conf_pages']}  入库失败次数: {s['failed_ingests']}")


def main() -> None:
    from src.version import __version__
    # Windows GBK 控制台遇到少数字符（例如状态符号）时宁可替换，不能让 CLI 崩溃。
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            if stream is sys.stdout and "--json" in sys.argv[1:]:
                reconfigure(encoding="utf-8", errors="backslashreplace")
            else:
                reconfigure(errors="replace")
    ap = cli_json.ArgumentParser(
        prog="sk",
        description=(f"水渠（Redstart） v{__version__} · 本地 SQLite 资料库，"
                     "支持导入、检索、AI 检索、RAG 问答、引用和备份。"))
    ap.add_argument("--version", action="version", version=f"水渠（Redstart） {__version__}")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="调试输出（控制台显示详细日志；文件日志固定写在 <库>/logs/）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="初始化资料库目录与数据库")
    p.add_argument("library")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("ingest", help="扫描 consume 目录入库（幂等/断点续传，作业制+进度条）")
    p.add_argument("library")
    p.add_argument("--engine", default="profile", choices=["profile", "text", "mock"], help="使用共用云端配置（默认）；text 只导入文本，mock 用于合成验收")
    _add_device_arg(p)
    _add_workers_arg(p)
    _add_processing_args(p)
    p.add_argument('--resume-job',type=int,help='沿用历史任务冻结配置及原件范围续传')
    p.add_argument("--dry-run", action="store_true",
                   help="预检模式：只扫描输出 新增/重复/不支持 清单，不移动任何文件")
    p.add_argument("--embed", action="store_true",
                   help="入库完成后自动向量化本次文献（默认关，可稍后 sk embed 补做）")
    p.add_argument("--time-scan", action="store_true",
                   help="入库完成后自动做时间提取（正则扫描为待确认候选，默认关，"
                        "可稍后 sk pagetime scan 补做）")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_ingest)

    p = sub.add_parser("config",
                       help="查看/向导式配置 config.toml（LLM 密钥、模型、召回参数）")
    p.add_argument("library")
    p.add_argument("--show", action="store_true", help="只显示当前配置，不进向导")
    p.add_argument("--no-test", action="store_true", help="保存后跳过 LLM 连通验证")
    p.add_argument("--json", action="store_true",
                   help=_JSON_HELP + "；api_key 只给来源（env/file/none），不回显")
    p.set_defaults(fn=cmd_config)

    p = sub.add_parser("ai-search",
                       help="LLM 代检索：自然语言问题 → LLM 生成关键词（预览确认）→ 零命中换词重试")
    p.add_argument("library"); p.add_argument("question")
    p.add_argument("--yes", action="store_true",
                   help="跳过预览确认直接执行（脚本化；--json 隐含）")
    p.add_argument("--no-preview", action="store_true", help="同 --yes")
    p.add_argument("--rounds", type=int, default=None,
                   help="换词总尝试上限（默认 config [llm].max_rounds=3）")
    p.add_argument("--tag", default=None); p.add_argument("--type", default=None)
    p.add_argument("--doc", type=int, default=None, help="圈定单本文献")
    p.add_argument("--docs", default=None, help="圈定多本文献（逗号分隔 doc_id）")
    p.add_argument("--year", default=None,
                   help="页面级时间过滤：1937 / 1930-1940 / -1900 / 1940-"
                        "（无时间标注的文献被排除）")
    p.add_argument("--confirmed-only", action="store_true",
                   help="时间过滤仅用已确认标注（默认含待确认候选）")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true", help="机器可读输出（无交互）")
    p.add_argument("--allow-remote", action="store_true", help="明确同意将问题发送至 LLM 服务")
    _add_field_args(p)
    p.set_defaults(fn=cmd_ai_search)

    p = sub.add_parser("embed",
                       help="批量为 done 页生成语义向量（幂等/断点续传；ask 前置步骤）")
    p.add_argument("library")
    _add_processing_args(p)
    p.add_argument("--doc", type=int, default=None, help="圈定单一文献")
    p.add_argument("--docs", default=None, help="圈定多本文献，逗号分隔")
    p.add_argument("--dry-run", action="store_true", help="只在本地试算待补块、复用量和预计请求批数")
    p.add_argument("--structured", action="store_true", help="建立按正文结构细分的向量索引，保留原有检索空间")
    p.add_argument("--segment-model-id", help="可选的辅助分段 LLM 服务标识")
    p.add_argument("--allow-segmentation", action="store_true", help="另行允许向所选分段服务发送指定范围内的正文")
    p.add_argument("--pages", help="每个原件选定的物理页，如 2,4-6")
    p.add_argument("--resume-job", type=int, help="按指定补向量任务的冻结范围和服务继续")
    p.add_argument("--rebuild", action="store_true",
                   help="先清空该模型全部向量再全量重算（换模型/策略变更后用）")
    p.add_argument("--batch", type=int, default=None, help="批大小（默认 config 16）")
    p.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)  # 测试用
    p.add_argument("--json", action="store_true", help="统计输出为 JSON")
    p.set_defaults(fn=cmd_embed)

    p = sub.add_parser("ask",
                       help="RAG 问答：语义召回史料片段 → LLM 生成带出处标注的回答")
    p.add_argument("library"); p.add_argument("question")
    _add_processing_args(p)
    p.add_argument("--top-k", type=int, default=None,
                   help="召回页数（默认 config [rag].top_k=8）")
    p.add_argument("--min-score", type=float, help="语义证据最低相关度，始终排除非正值")
    p.add_argument("--max-context-chars", type=int, help="含系统提示、问题、出处和片段的字符总预算")
    p.add_argument("--lexical-query", help="用指定全文检索式在同一范围补充证据，按倒数排名融合")
    p.add_argument("--tag", default=None); p.add_argument("--type", default=None)
    p.add_argument("--doc", type=int, default=None, help="圈定单一文献")
    p.add_argument("--docs", default=None, help="圈定多本文献，逗号分隔")
    p.add_argument("--year", default=None,
                   help="页面级时间过滤：1937 / 1930-1940 / -1900 / 1940-"
                        "（无时间标注的文献被排除）")
    p.add_argument("--confirmed-only", action="store_true",
                   help="时间过滤仅用已确认标注（默认含待确认候选）")
    p.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)  # 测试用
    p.add_argument("--json", action="store_true", help="机器可读输出")
    p.set_defaults(fn=cmd_ask)

    p = sub.add_parser("job", help="批量作业查询（进度表 / 明细 / 取消标记）")
    p.add_argument("library")
    p.add_argument("action", choices=["list", "status", "cancel", "archive", "restore"])
    p.add_argument("job_id", type=int, nargs="?", default=None)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--archived", action="store_true", help="仅列归档作业")
    p.add_argument("--through", action="store_true", help="包括指定编号及之前符合条件的作业")
    p.add_argument("--confirm", metavar="TOKEN", help="以预览令牌确认任务归档或恢复")
    p.add_argument("--json",action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_job)

    p = sub.add_parser("attach", help="手动挂载文件到既有史料")
    p.add_argument("library"); p.add_argument("doc_id", type=int); p.add_argument("file")
    p.add_argument("--engine", default=None, choices=["profile", "mock"])
    _add_device_arg(p)
    _add_processing_args(p)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_attach)

    p = sub.add_parser("reocr", help="用新引擎重跑 OCR（文档级刷新）")
    p.add_argument("library")
    p.add_argument("doc_id", type=int, nargs="?", default=None)
    p.add_argument("--all", action="store_true")
    p.add_argument("--engine", default="profile", choices=["profile", "mock"])
    _add_device_arg(p)
    _add_workers_arg(p)
    _add_processing_args(p)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_reocr)

    p = sub.add_parser("search",
                       help="中文全文检索（默认按文献聚合；--doc/--docs 圈定后逐页片段）")
    p.add_argument("library"); p.add_argument("query", help='全文表达式：支持括号、AND、OR、NEAR/5 及双引号短语；空格默认 OR')
    p.add_argument("--doc", type=int, default=None,
                   help="圈定单一文献（进入逐页片段视图）")
    p.add_argument("--docs", default=None,
                   help="圈定多本文献，逗号分隔，如 --docs 3,5,7")
    p.add_argument("--all", action="store_true", help="AND 语义：所有词必须同页出现")
    p.add_argument("--near", type=int, default=None, help="NEAR 语义：限定词距 N")
    p.add_argument("--tag", default=None); p.add_argument("--type", default=None)
    p.add_argument("--year", default=None,
                   help="页面级时间过滤：1937 / 1930-1940 / -1900 / 1940-"
                        "（无时间标注的文献被排除）")
    p.add_argument("--confirmed-only", action="store_true",
                   help="时间过滤仅用已确认标注（默认含待确认候选）")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0, help="分页偏移（看下一页）")
    p.add_argument("--full", action="store_true",
                   help="输出每条命中的完整页文本（头部内嵌引用串，可直接复制）")
    p.add_argument("-i", "--interactive", action="store_true",
                   help="交互模式：表格后输入序号查看该条全文")
    p.add_argument("--json", action="store_true",
                   help="机器可读输出（脚本化）"
                         "；注意：v0.4 起由裸 list 改为 {total,offset,limit,rows}（破坏性）")
    p.add_argument("--pub-year-unknown", action="store_true", help="仅筛选出版年不详文献")
    p.add_argument("--item-time-from", default=None, help="条目时间起（年/年月/日/公元前）")
    p.add_argument("--item-time-to", default=None, help="条目时间止")
    p.add_argument("--conditions-json", default=None, help="多行布尔条件 JSON")
    p.add_argument("--custom-filter", default=None, help="自定义字段筛选 JSON")
    p.add_argument("--match-unit", choices=["page", "paragraph"], default="page")
    p.add_argument("--text-source", choices=["adopted", "manual", "ocr"], default="adopted")
    p.add_argument("--sort", default=None)
    p.add_argument("--desc", action="store_true")
    _add_field_args(p, explain=True)
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser("show",
                       help="终端显示 OCR 提取文本（要打开原始文件用 sk open）")
    p.add_argument("library"); p.add_argument("doc_id", type=int)
    p.add_argument("page", type=int, nargs="?", default=None,
                   help="页码（省略则显示全部页）")
    p.add_argument("--query", default=None, help="高亮检索词")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_show)

    p = sub.add_parser("list", help="史料全目（ID/标题/页数/状态/元数据/tag）")
    p.add_argument("library")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("open",
                       help="调系统默认程序打开原始文件（或 --locate 唤醒桌面端定位出处）")
    p.add_argument("library"); p.add_argument("doc_id", type=int, nargs="?", default=None)
    p.add_argument("--list", action="store_true",
                   help="列出该史料全部源文件（多卷册时不逐个打开）")
    p.add_argument("--locate", default=None, help="打开 shiliao:loc/... 或 shiliao:edition/... 出处链接。用 SK_DESKTOP_EXE 指定桌面程序（新版为 Redstart.exe）")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_open)

    p = sub.add_parser("export", help="导出史料文本为 Markdown（检索后输出 / 按文档）")
    p.add_argument("library")
    p.add_argument("query", nargs="?", default=None, help="检索词：导出命中的史料全文")
    p.add_argument("--doc", type=int, default=None, help="直接按史料 ID 导出")
    p.add_argument("--out", default=None, help="输出目录（默认 <库>/export）")
    p.add_argument("--all", action="store_true", help="AND 语义")
    p.add_argument("--near", type=int, default=None, help="NEAR 语义")
    p.add_argument("--tag", default=None); p.add_argument("--type", default=None)
    p.add_argument("--year", default=None,
                   help="页面级时间过滤：1937 / 1930-1940 / -1900 / 1940-"
                        "（无时间标注的文献被排除）")
    p.add_argument("--confirmed-only", action="store_true",
                   help="时间过滤仅用已确认标注（默认含待确认候选）")
    p.add_argument("--limit", type=int, default=20)
    _add_field_args(p)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("delete", help="删除史料（默认保留原件，支持 --preview / --confirm TOKEN）")
    p.add_argument("library"); p.add_argument("doc_id", type=int)
    p.add_argument("--keep-files", action="store_true",
                   help="只删库记录，保留磁盘原件（现为默认行为）")
    p.add_argument("--purge-files", action="store_true",
                   help="显式同时删除磁盘上无引用的原件")
    p.add_argument("--preview", action="store_true", help="生成 5 分钟一次性删除预览令牌")
    p.add_argument("--confirm", metavar="TOKEN", default=None, help="使用预览令牌确认并先保存数据库副本")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_delete)

    p = sub.add_parser("ocr-edit",
                       help="手动修正某页 OCR 文本（重算索引并标记 corrected）")
    p.add_argument("library"); p.add_argument("doc_id", type=int)
    p.add_argument("page", type=int)
    p.add_argument("--text", default=None, help="直接指定修正后文本")
    p.add_argument("--file", default=None, help="从文件读取修正后文本")
    p.add_argument("--json", action="store_true", help=_JSON_HELP + "，须传 --text 或 --file")
    p.set_defaults(fn=cmd_ocr_edit)

    p = sub.add_parser("lowconf", help="列出低置信页（默认 conf<0.85，供优先校对）")
    p.add_argument("library")
    p.add_argument("--threshold", type=float, default=0.85)
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_lowconf)

    p = sub.add_parser("cite", help="引用条目（GB/T 7714 优先 / Chicago 备选 / --bib 导出 Zotero）")
    p.add_argument("library")
    p.add_argument("doc_id", type=int, nargs="?", default=None)
    p.add_argument("--page", type=int, default=None, help="出处页码（走 page_labels 映射）")
    p.add_argument("--style", default="gb",
                   help="引注风格：gb/chicago/lsyj/mla/apa + config [cite] 自定义键")
    p.add_argument("--bib", action="store_true", help="导出 BibTeX（不接 doc_id 则全部）")
    p.add_argument("--out", default=None, help=".bib 输出路径")
    p.add_argument("--list-fields", action="store_true",
                   help="列出自定义模板全部可用字段（含示例值）")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_cite)

    p = sub.add_parser("pagelabel",
                       help="页码映射：scan/anchor(锚点批量)/shift(平移)/set/confirm/export/import/list")
    p.add_argument("library")
    p.add_argument("action",
                   choices=["scan", "anchor", "shift", "set", "confirm",
                            "export", "import", "list"])
    p.add_argument("doc_id", type=int)
    p.add_argument("page", type=int, nargs="?", default=None,
                   help="扫描页码（anchor 时为锚点扫描页）")
    p.add_argument("label", nargs="?", default=None,
                   help="原书页码（shift 时为 ±偏移量）")
    p.add_argument("--file", default=None, help="CSV 路径（export/import）")
    p.add_argument("--volume", default=None, help="卷")
    p.add_argument("--issue", default=None, help="册/期")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_pagelabel)

    p = sub.add_parser("doctime",
                       help="条目时间标注（每篇文献一个明确起止日/年）：get/set/clear")
    p.add_argument("library")
    p.add_argument("action", choices=["get", "set", "clear"])
    p.add_argument("doc_id", type=int)
    p.add_argument("value", nargs="?", default=None,
                   help="明确起止日或年份（set 必填，如 1936、民国二十五年、1936-03-18、1936–1938）")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_doctime)

    p = sub.add_parser("pagetime",
                       help="页面时间标注：scan(正则/--llm 补漏)/set/confirm/export/import/list")
    p.add_argument("library")
    p.add_argument("action",
                   choices=["scan", "set", "confirm", "export", "import", "list"])
    p.add_argument("doc_id", type=int)
    p.add_argument("page", type=int, nargs="?", default=None, help="扫描页码")
    p.add_argument("year", type=int, nargs="?", default=None,
                   help="公元年（set 必填 / confirm 可选修正）")
    p.add_argument("--llm", action="store_true",
                   help="scan 后对无候选页批量调 LLM 补漏（消耗 token）")
    p.add_argument("--label", default=None, help="原文时间串（set 可选）")
    p.add_argument("--date", default=None,
                   help="起始日期 ISO（set 可选，如 1931-09-18）")
    p.add_argument("--date-end", default=None,
                   help="结束日期 ISO（set 可选；单点时间省略）")
    p.add_argument("--file", default=None, help="CSV 路径（export/import）")
    p.add_argument("--allow-remote", action="store_true", help="明确同意 --llm 将页面正文发送至 LLM 服务")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_pagetime)

    p = sub.add_parser("bookmark",
                       help="书签（目录/章节导航）：list/add/remove/import(从PDF目录)/refresh")
    p.add_argument("library")
    p.add_argument("action", choices=["list", "add", "remove", "import", "refresh"])
    p.add_argument("doc_id", type=int)
    p.add_argument("title", nargs="?", default=None)
    p.add_argument("page", type=int, nargs="?", default=None, help="物理扫描页码")
    p.add_argument("--level", type=int, default=1, help="层级（1 章/2 节……）")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_bookmark)

    p = sub.add_parser("meta", help="查看/编辑史料元数据（作者/类型/馆藏/档号/出版项）")
    p.add_argument("library")
    p.add_argument("doc_id", type=int)
    p.add_argument("--title", default=None, help="标题（ingest 从文件名猜错时可改）")
    p.add_argument("--author", default=None)
    p.add_argument("--doc-type", default=None)
    p.add_argument("--archive", default=None, help="馆藏机构")
    p.add_argument("--identifier", default=None, help="档号")
    p.add_argument("--date", default=None, help="日期（显示用）")
    p.add_argument("--publisher", default=None)
    p.add_argument("--pub-place", default=None)
    p.add_argument("--pub-year", default=None)
    p.add_argument("--isbn", default=None, help="手动录入 ISBN")
    p.add_argument("--manual", action="store_true",
                   help="跳过网络查询直接进录入向导（民国史料主推路径）")
    p.add_argument("--fetch", default=None, metavar="ISBN_OR_TITLE",
                   help="自动注入：按 ISBN/书名查 OpenLibrary/GoogleBooks")
    p.add_argument("--force", action="store_true",
                   help="--fetch 时允许覆盖库内已有非空字段")
    p.add_argument("--json", action="store_true",
                   help=_JSON_HELP + "；--fetch 时只出方案不写库（requires_confirm）")
    p.add_argument("--allow-remote", action="store_true", help="明确同意 --fetch 联网查询书目")
    p.set_defaults(fn=cmd_meta)

    p = sub.add_parser("backup", help="整库快照备份（数据库 + storage + 脱敏配置）")
    p.add_argument("--estimate", action="store_true", help="只估算快照生成与自校验的分盘峰值，不创建备份")
    p.add_argument("library")
    p.add_argument("--note", default=None, help="备注（写入快照 manifest）")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_backup)

    p = sub.add_parser("restore", help="从快照整体恢复（恢复前自动备份当前库）")
    p.add_argument("library"); p.add_argument("snapshot")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_restore)

    p = sub.add_parser("backup-verify", help="只读校验快照 CRC/哈希/数据库/storage 引用")
    p.add_argument("snapshot")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_backup_verify)

    p = sub.add_parser("storage-detach", help="预览或分离与外部共享的原件硬链接")
    p.add_argument("library")
    p.add_argument("--confirm", metavar="TOKEN")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_storage_detach)

    p = sub.add_parser("storage-orphans", help="预览未引用原件，使用预览令牌隔离到本库 backups")
    p.add_argument("library")
    p.add_argument("--quarantine",metavar="TOKEN")
    p.add_argument("--json",action="store_true",help=_JSON_HELP)
    p.set_defaults(fn=cmd_storage_orphans)

    p = sub.add_parser("ocr-audit", help="只读核对当前正文的 OCR 疑点，不调用模型")
    p.add_argument("library")
    p.add_argument("--doc", type=int, help="仅检查指定文献")
    p.add_argument("--limit", type=int, default=1000, help="本次扫描页数上限（1–10000）")
    p.add_argument("--after", type=int, default=0, help="上次返回的 next_after，首次可省略")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_ocr_audit)

    p = sub.add_parser("doctor", help="只读体检数据库、索引、文件、作业与最新备份")
    p.add_argument("library")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.add_argument("--quick", action="store_true", help="仅检查库结构、文件存在性和向量长度")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("models", help="共用云端模型配置：profiles / config-import / validate / test / adapters")
    p.add_argument("action", choices=["status", "fetch", "import","profiles","config-import","test","validate","adapters","services","service-presets","service-import","service-save","service-test","service-archive","check-bailian-direct","check-mineru-direct"],metavar='{services,service-presets,service-import,service-save,service-test,service-archive,check-bailian-direct,check-mineru-direct,profiles,config-import,validate,test,adapters,status}')
    p.add_argument("source", nargs="?", help="TOML/JSON 文件路径或已登记服务 ID")
    p.add_argument("--device", choices=["cpu", "gpu"], default="cpu",help=argparse.SUPPRESS)
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.add_argument('--allow-remote',action='store_true',help='明确同意发送合成测试样本（service-test）')
    p.add_argument('--expected-revision',help='保存或归档时校验服务修订，防止覆盖外部修改')
    p.add_argument('--api-key-stdin',action='store_true',help='service-save 时从 stdin 读取 API 密钥')
    p.add_argument('--clear-key',action='store_true',help='service-save 时显式清除已有密钥')
    p.add_argument('--base-url',default=None,help='check-bailian-direct / check-mineru-direct 目标 HTTPS 地址')
    p.set_defaults(fn=cmd_models)

    p = sub.add_parser("tag", help="标签管理（--docs 1,2,3 批量）")
    p.add_argument("library"); p.add_argument("action", choices=["add", "remove", "list"])
    p.add_argument("doc_id", type=int, nargs="?", default=None)
    p.add_argument("name", nargs="?", default=None)
    p.add_argument("--docs", default=None, help="批量目标史料 ID，逗号分隔")
    p.add_argument("--uuid", help="单篇 add/remove 前在写事务中核对文献 UUID，不能与 --docs 混用")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_tag)

    p = sub.add_parser("fts", help="FTS 索引维护")
    p.add_argument("library"); p.add_argument("action", choices=["status", "optimize", "check", "rebuild"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_fts)

    p = sub.add_parser("stats", help="库统计")
    p.add_argument("library")
    p.add_argument("--json", action="store_true", help=_JSON_HELP)
    p.set_defaults(fn=cmd_stats)

    from src import cli_parity
    cli_parity.register_commands(sub)

    args = ap.parse_args()
    with cli_json.machine_output() if args.json else nullcontext():
        _run_command(args)


def _run_command(args):
    from src.maintenance_gate import access
    library = getattr(args, "library", None)
    # These commands acquire the appropriate gate at the operation boundary.
    # In particular, a shared outer gate would block evidence.apply's writer.
    standalone = {"doctor", "ocr-audit", "restore", "backup", "storage-detach", "library", "entry", "evidence",
                  "field", "catalogue", "edition", "import", "task", "vector", "reader", "mark", "zotero"}
    with access(Path(library)) if library and args.cmd not in standalone else nullcontext():
        _dispatch(args)


def _dispatch(args):
    from src.log import setup_logging
    log_target = None if args.cmd in {"doctor", "ocr-audit", "restore", "backup", "storage-detach", "import", "fts", "task", "field", "evidence"} else getattr(args, "library", None)
    if args.cmd == 'embed' and args.dry_run:
        log_target = None
    log_file = setup_logging(log_target,
                             verbose=args.verbose)
    if args.verbose and log_file and not getattr(args, "json", False):
        print(f"文件日志: {log_file}")
    mutating = {"init", "ingest", "config", "embed", "job", "attach",
                "reocr", "delete", "ocr-edit", "pagelabel", "pagetime", "doctime",
                "bookmark", "meta", "tag"}
    library = getattr(args, "library", None)
    from src.processing import ModelError
    from src.llm.base import LLMError
    from src.search_expression import QuerySyntaxError
    from src.service_errors import ServiceError
    try:
        # The scanner and gap filler take short locks around their own writes.
        remote_scan = args.cmd == "pagetime" and args.action == "scan" and args.llm
        readonly_doctime = args.cmd == "doctime" and args.action == "get"
        chunk_business = False
        if args.cmd in {'ingest', 'embed'}:
            from src.cli_business import uses_business
            chunk_business = uses_business(args, args.cmd)
        if args.cmd in mutating and library and not remote_scan and not readonly_doctime and not chunk_business:
            from src.library_lock import library_lock
            with library_lock(library):
                args.fn(args)
        else:
            args.fn(args)
    except ServiceError as exc:
        if getattr(args, "json", False):
            _json_out({"error": exc.to_dict()})
        else:
            print(f"✗ [{exc.code}] {exc.message}", file=sys.stderr)
        raise SystemExit(exc.exit_code)
    except (ModelError, LLMError) as exc:
        _die(str(exc),args)
    except QuerySyntaxError as exc:
        _die(str(exc),args,code=2)


if __name__ == "__main__":
    main()
