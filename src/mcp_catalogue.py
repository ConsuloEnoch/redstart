"""Publication filters, issue navigation and workload limits for MCP reads."""
from __future__ import annotations

from .publication_dates import parse_pub_date, publication_values
from .service_errors import ServiceError

MAX_PARAGRAPH_CANDIDATES = 256
CHRONOLOGICAL = ("issue_no", "pub_date")


def _date_range(args):
    try:
        lo = parse_pub_date(args["pubDateFrom"]) if "pubDateFrom" in args else None
        hi = parse_pub_date(args["pubDateTo"]) if "pubDateTo" in args else None
    except ValueError as exc:
        raise ServiceError("invalid_input", str(exc)) from exc
    if lo and hi and lo > hi:
        raise ServiceError("invalid_input", "出版日期起点不能晚于终点。")
    return lo, hi


def _check_paragraphs(count):
    if count > MAX_PARAGRAPH_CANDIDATES:
        raise ServiceError("search_limit_exceeded", "同段候选过多，请先按页检索，再用年份、日期或 scope 缩小范围。",
                           details={"candidates": count, "maximum": MAX_PARAGRAPH_CANDIDATES})


def _ordered_ids(ids, docs, values, sort, descending, around):
    ids = sorted(ids)
    known = [i for i in ids if sort in values.get(i, {})]
    if around is not None and around not in known:
        return []
    if sort == "issue_no":
        # Some serials reset their numbering every year. Never substitute an
        # import ID for a missing year or issue number.
        def year(i):
            return int(values[i]["pub_date"][:4]) if "pub_date" in values[i] else docs[i]["year"]

        if around is not None:
            known = [i for i in known if bool(year(i)) == bool(year(around))]
        keys = {i: (year(i) or 0, values[i]["issue_no"]) for i in known}
        known.sort(key=keys.get, reverse=descending)
        known.sort(key=lambda i: not year(i))
    else:
        keys = {i: (values[i]["pub_date"], values[i].get("issue_no", 0)) for i in known}
        known.sort(key=keys.get, reverse=descending)
    if around is not None:
        pos = known.index(around)
        # Check both outside edges too. An ID tie-breaker is fine for a
        # reproducible listing, but cannot establish which edition came next.
        for i in range(max(0, pos - 2), min(len(known) - 1, pos + 2)):
            if keys[known[i]] == keys[known[i + 1]]:
                raise ServiceError("ambiguous_issue", "本期或邻期有重号，请圈定同刊同版或改用另一种排序。")
        return known[max(0, pos - 1):pos + 2]
    return known + [i for i in ids if sort not in values.get(i, {})]


def execute_catalogue(conn, args, query, check, *, analysis=None):
    from gui import catalogue_query

    search = analysis is not None
    scope = args.get("scope")
    around = args.get("around_doc_id")
    sort = args.get("sort", "issue_no" if around is not None else "relevance" if search else "id")
    descending = args.get("descending", False)
    offset, limit = args.get("offset", 0), args.get("limit", 20)
    if type(offset) is not int or type(limit) is not int or type(descending) is not bool:
        raise ServiceError("invalid_input", "offset、limit 须为整数，descending 须为布尔值。")
    if "around_doc_id" in args and (search or type(around) is not int or around < 1 or offset or
                                   descending or sort not in CHRONOLOGICAL):
        raise ServiceError("invalid_input", "前后期定位需提供正整数文献 ID，按期号或日期升序且不偏移。")
    chronological = sort in CHRONOLOGICAL
    base_sort = "id" if chronological else sort
    lo, hi = _date_range(args)
    identifier = args.get("identifier") if not search else None
    if identifier is not None or lo or hi or chronological:
        catalogue_query.validate(query, scope, offset, limit, base_sort)
    if identifier is not None:
        # Archive identifiers require literal equality, including case and zeros.
        selected = set(scope) if scope is not None else None
        matches = conn.execute("SELECT id FROM documents WHERE identifier = ? COLLATE BINARY", (identifier,))
        scope = [r[0] for r in matches if selected is None or r[0] in selected]
    values = None
    if lo or hi:
        values = publication_values(conn, scope, check_cancel=check)
        scope = [i for i, v in values.items() if (day := v.get("pub_date"))
                 and (not lo or day >= lo) and (not hi or day <= hi)]

    def order(ids, docs):
        nonlocal values
        if values is None:
            values = publication_values(conn, ids, check_cancel=check)
        return _ordered_ids(ids, docs, values, sort, descending, around)

    result = catalogue_query.execute(conn, query, scope, offset, limit, base_sort, descending,
                                     analysis=analysis, check_cancel=check, check_paragraphs=_check_paragraphs,
                                     order_ids=order if chronological else None)
    if around is not None:
        if not result["ids"]:
            raise ServiceError("not_found", "当前筛选范围内没有该篇或缺少指定的期号／出版日期。")
        result["publication"] = [{"year": row["year"]} for row in result["rows"]]
    if values is None:
        values = publication_values(conn, [r["id"] for r in result["rows"]], check_cancel=check)
    for row in result["rows"]:
        row.update(pub_date=None, issue_no=None, textPages=row["vectorEligible"], emptyTextPages=row["vectorSkipped"])
        row.update(values.get(row["id"], {}))
    check()
    return result
