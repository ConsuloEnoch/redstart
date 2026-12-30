"""Offline newspaper passage evaluation with independent source-interval labels.

Run with python scripts/eval_passage_quality.py --output report.json. This
script never opens an existing library. The generated questions and source
labels exercise retrieval mechanics, not the quality of any deployed model.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import socket
from statistics import fmean
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.eval_vector_retrieval import OfflineBowRawProvider
from src import chunk_index, db, repo, vector_ai, vector_retrieval as retrieval, vector_search, vector_spaces
from src.business_pipeline import bind_index
from src.model_access.services import save_service, service_capabilities
from src.textnorm import normalize, prepare_for_index


PLACES = ('松江', '南通', '嘉兴', '常熟', '宜兴', '镇江', '芜湖', '扬州',
          '湖州', '安庆', '昆山', '无锡', '杭州', '宁波', '苏州', '常州',
          '绍兴', '金华', '合肥', '江阴', '太仓', '南京', '高邮', '淮安')
# Shared templates intentionally allow hard negatives in other issues.
NOTICES = (
    ('輪船停航', '港口因风闭航', '积存货物运费照退', '郵局', '邮政网点'),
    ('鐵路改點', '上行快车提前一刻', '夜班车加停北站', '學堂', '学校'),
    ('棉紗跌價', '洋行暂缓开盘', '纱厂联席议减产', '錢莊', '银行'),
    ('書展開幕', '新书列于二楼', '学生凭证免收门票', '電報局', '电信营业厅'),
    ('市集遷址', '菜市移至城东', '原摊位租金减半', '巡捕房', '警察局'),
    ('電燈限時', '夜间十二时停电', '医院另备发电机', '醫館', '诊所'),
    ('賑災募捐', '商会首捐五百元', '女校募集冬衣', '義塾', '免费学校'),
    ('新橋通車', '行人由东侧通过', '车马须依次放行', '驛站', '邮驿机构'),
)
ROUTES = ('lexical', 'vector', 'hybrid', 'rerank')


@dataclass(frozen=True, order=True)
class Evidence:
    issue: str
    page: int
    start: int
    end: int


@dataclass
class Question:
    text: str
    kind: str
    gold: tuple[Evidence, ...]
    filters: dict = field(default_factory=dict)
    scope: tuple[str, ...] | None = None


@dataclass
class Issue:
    key: str
    city: str
    year: int
    pages: tuple[str, ...]
    anchors: dict[str, Evidence]


def make_issue(i: int) -> Issue:
    """Mark short verbatim evidence when composing a page, before chunking."""
    key, city = f'issue-{i+1:02d}', PLACES[i]
    title, first, second, historical, _ = NOTICES[i % len(NOTICES)]
    pages = ['', '', '', '']
    anchors = {}

    def add(page, prefix, quote, suffix='', label=None):
        if pages[page-1]:
            pages[page-1] += '\n\n'
        start = len(pages[page-1]) + len(prefix)
        pages[page-1] += prefix + quote + suffix
        if label:
            anchors[label] = Evidence(key, page, start, start + len(quote))

    add(1, '# ', '本埠要闻')
    add(1, '【晨讯】', f'{city}{title}，{first}', '。详情见公所布告。', 'first')
    add(1, '【广告】', '新到各色花布，按码零售。')
    add(1, '【午后续讯】', f'{city}{title}，{second}', '。', 'second')
    add(1, '【市政纪事上篇】', f'{city}堤工议决增筑石岸', '，勘测事项详见次版。', 'works')
    add(1, '【会务】', '同业公会迁移办公地点，议事时间仍旧。')
    add(2, '【旧闻】', f'{city}{historical}增设分所', '，下月初一开办。', 'old')
    add(2, '【省讯】', f'{city}水利会计核销工款', '，收支逐月公开。', 'regional')
    add(2, '【演说】', '青年团体发起演讲，请各校同学参加。')
    # A short overlapping tail carries the same claim as the preceding
    # window. Score the claim only once, whatever the index boundaries are.
    prefix = '【市政纪事下篇】' + ('委员逐户核计工料并将往来公函分册存档，' * 15)
    add(2, prefix[:216], f'{city}堤工复测河道宽度', '，议定工程按期完成并登报周知。', 'survey')
    # This page deliberately has no vector. The last page is corrected after
    # indexing, so the withdrawn original must not appear in any result.
    add(3, '【补录】', f'{city}夜校图书券发放', '，限本周领取。', 'supplement')
    add(3, '【待核】', f'{city}{historical}增设分所一说尚待核准。')
    add(4, '【更正】', f'{city}本栏前稿已撤回。')
    return Issue(key, city, 1920 + i % 6, tuple(pages), anchors)


def questions(issues):
    result = []
    for issue in issues:
        i = PLACES.index(issue.city)
        title, _, _, _, modern = NOTICES[i % len(NOTICES)]
        a = issue.anchors
        result.append(Question(f'{issue.city} {normalize(title)}', 'same_page', (a['first'], a['second'])))
        result.append(Question(f'{issue.city} 堤工 石岸 复测', 'continuation', (a['works'], a['survey'])))
        # A pending copy on page 3 must never pass this date/confidence filter.
        reading = modern if i % 2 else NOTICES[i % len(NOTICES)][3].replace('局', '扃').replace('館', '舘')
        if i % 2 == 0 and reading == NOTICES[i % len(NOTICES)][3]:
            reading = reading[:-1] + '□'
        result.append(Question(f'{issue.city} {reading} 分所', 'modern_name' if i % 2 else 'ocr_noise',
                               (a['old'],), dict(timeFrom=str(issue.year), timeTo=str(issue.year), confirmedOnly=True)))
        result.append(Question(f'{issue.city} 夜校 图书券', 'not_vectorized', (a['supplement'],)))

    pair = tuple(issues[:2])
    result += [
        Question('水利会计 核销工款', 'multiple_issues', tuple(p.anchors['regional'] for p in issues)),
        Question('水利会计 核销工款', 'limited_scope', tuple(p.anchors['regional'] for p in pair),
                 scope=tuple(p.key for p in pair)),
        Question('撤销旧契券', 'withdrawn', ()),
        Question('隕石碎片考古勘探', 'no_answer', ()),
        Question('水利会计', 'empty_scope', (), scope=()),
        Question('堤工复测', 'excluded_year', (), filters={'pubFrom': '2008'}),
    ]
    return result


def _hash(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _fill(conn, page_id, text):
    norm, seg = prepare_for_index(text)
    repo.fill_page(conn, page_id, text=text, norm=norm, seg=seg, engine='synthetic', conf=1.)


def populate(library, issues):
    conn, _ = db.init_library(library)
    docs = {}
    service = save_service(dict(id='synthetic-bow', name='合成词袋', model='offline-hash', type='embedding',
                                provider='custom', protocol='openai-compatible', base_url='http://127.0.0.1:9999/v1',
                                capabilities={'max_input_tokens': 8192}))
    service['capabilities'] = service_capabilities(service)
    model = dict(dimension=256, max_input_tokens=8192, text_chunking=dict(mode='structured', size=240, overlap=30))
    engine = chunk_index.ChunkEmbedder(service, model, raw=OfflineBowRawProvider(model['dimension']))
    with closing(conn), conn:
        for p in issues:
            did = docs[p.key] = repo.create_document(conn, f'合成报 {p.key}')
            repo.apply_meta(conn, did, {'pub_year': str(p.year + 5), 'doc_type': '报纸'}, 'manual')
            fid = repo.add_file(conn, did, 'source', f'storage/{p.key}.txt', '.txt', _hash(p.key))
            for page, text in enumerate(p.pages, 1):
                repo.ensure_page_placeholder(conn, did, page, fid)
                pid = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=?', (did, page)).fetchone()[0]
                _fill(conn, pid, '撤销旧契券，原单作废。' if page == 4 else text)
                conn.execute("""INSERT INTO page_times(document_id,scan_page_no,year_int,confidence)
                                VALUES(?,?,?,?)""", (did, page, p.year, 'pending' if page == 3 else 'confirmed'))
                conn.execute('INSERT INTO page_labels(document_id,scan_page_no,book_page_label) VALUES(?,?,?)',
                             (did, page, f'第{page}版'))
            repo.update_document_status(conn, did)
        bind_index(conn, {'config': {'parser': {'enabled': False}, 'embedding': {
            'enabled': True, 'model_id': service['id'], **model}}, 'services': {'embedding': service}})
    # A coexisting legacy recipe gives the wrong-space guard real distractors.
    other = chunk_index.ChunkEmbedder(service, {**model, 'text_chunking': dict(mode='custom', size=100, overlap=10)},
                                      raw=OfflineBowRawProvider(model['dimension']))
    for index in (other, engine):
        result = chunk_index.embed_missing(library, index, page_selection='1-2,4')
        if result['failed_stages'] or not result['embedded']:
            raise AssertionError('Synthetic index failed to publish')
    with closing(db.connect(library / db.LIB_DB_NAME)) as conn, conn:
        vector_spaces.select_space(conn, engine.name)
        for issue in issues:
            pid = conn.execute('SELECT id FROM pages WHERE document_id=? AND page_no=4',
                               (docs[issue.key],)).fetchone()[0]
            _fill(conn, pid, issue.pages[3])
    return docs, engine


def _rerank(self, method, url, **kwargs):
    """A deterministic test transport. It sees only query and candidate excerpts."""
    data = kwargs['json']
    assert method == 'POST' and kwargs['replayable'] is False
    assert set(data) == {'model', 'query', 'documents', 'top_n'}
    terms = normalize(data['query']).split()
    results = []
    for index, text in enumerate(data['documents']):
        source = normalize(text)
        score = sum(t in source for t in terms) / len(terms)
        results.append({'index': index, 'relevance_score': score})
    return {'results': results}


def _search(conn, prepared, vector, route, reranker):
    """Capture the input of the last production fold without changing its decisions."""
    orders = []

    class ObservedGroups(retrieval._Groups):
        def __init__(self, capacity):
            super().__init__(capacity)
            self.before = []
            orders.append(self.before)

        def add(self, item):
            self.before.append(item.passage)
            super().add(item)

    if prepared.allowed_doc_ids == [] or prepared.scope == []:
        return [], [], [], 'off'
    params = dict(query=prepared.query, retrieval='vector' if route == 'vector' else 'hybrid')
    if route == 'rerank':
        params.update(allow_rerank=True, rerank_service_id=reranker['id'], rerank_limit=50)
    opts = retrieval.SearchOptions.parse(params, 'passage')
    if prepared.short_circuit_empty and not opts.fulltext_only(prepared):
        return [], [], [], 'off'
    # Supplying no query vector exercises the production FTS-only branch,
    # including the same location mapping as hybrid retrieval.
    with patch.object(retrieval, '_Groups', ObservedGroups):
        with conn:
            conn.execute('BEGIN')
            result = vector_search.scan_ranked_documents(
                conn, prepared, None if route == 'lexical' else vector,
                rank_by='passage', max_docs=50, options=opts)
        retrieval.finish_rerank(result, prepared.query, opts)
    if route == 'rerank' and vector is not None and result['rankedDocs'] and result['rerankStatus'] != 'applied':
        raise AssertionError('Synthetic reranker did not run')
    representatives = [row['bestPassage'] for row in result['rankedDocs']]
    members = [item for group in result['passageGroups'].values() for item in group]
    return orders[-1][:50], representatives, members, result['rerankStatus']


def _ranges(passage, issue_names):
    return tuple(Evidence(issue_names.get(span['docId'], '?'), span['pageNo'], r['start'], r['end'])
                 for span in passage['spans'] for r in span['ranges'])


def _overlap(left, right):
    shared = sum(max(0, min(a.end, b.end) - max(a.start, b.start))
                 for a in left for b in right if (a.issue, a.page) == (b.issue, b.page))
    shorter = min(sum(r.end - r.start for r in group) for group in (left, right))
    return shorter > 0 and 5 * shared >= 4 * shorter


def score(gold, ranked):
    """Give at most one credit per row and per gold passage, using source offsets."""
    gains = []
    found = {}
    duplicates = 0
    for rank, row in enumerate(ranked[:50], 1):
        duplicates += int(any(_overlap(row, other) for other in ranked[:rank-1]))
        hit = next((e for e in gold if e not in found and any(
            (e.issue, e.page) == (r.issue, r.page) and r.start <= e.start < e.end <= r.end for r in row)), None)
        gains.append(int(hit is not None))
        if hit is not None:
            found[hit] = rank
    same_issue = Counter(e.issue for e in gold)
    multi = [issue for issue, count in same_issue.items() if count > 1]
    top_ten = Counter(e.issue for e, rank in found.items() if rank <= 10)
    output = dict(rows=len(gains), duplicates=duplicates, zeroResults=int(not gains))
    if gold:
        dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains[:10]))
        ideal = sum(1 / math.log2(i + 2) for i in range(min(10, len(gold))))
        output.update(recallAt50=len(found) / len(gold), ndcgAt10=dcg / ideal,
                      reciprocalRank=1 / min(found.values()) if found else 0.)
    if multi:
        output.update(sameIssueRecallAt10=fmean(top_ten[i] / same_issue[i] for i in multi),
                      sameIssueCompleteAt10=fmean(top_ten[i] == same_issue[i] for i in multi))
    return output


def summarize(rows):
    counts = sum(r['rows'] for r in rows)
    metrics = {'queries': len(rows), 'rows': counts, 'zeroResults': sum(r['zeroResults'] for r in rows),
               'positiveQueries': sum('recallAt50' in r for r in rows),
               'positiveZeroResults': sum(r['zeroResults'] for r in rows if 'recallAt50' in r),
               'sameIssueQueries': sum('sameIssueRecallAt10' in r for r in rows),
               'duplicates': sum(r['duplicates'] for r in rows)}
    metrics['duplicateRateAt50'] = round(metrics['duplicates'] / counts, 5) if counts else None
    for key in ('recallAt50', 'ndcgAt10', 'reciprocalRank', 'sameIssueRecallAt10', 'sameIssueCompleteAt10'):
        values = [r[key] for r in rows if key in r]
        metrics[key] = round(fmean(values), 5) if values else None
    return metrics


def _audit(question, passages, pages, active, issues, counts):
    # Validate both cached overlap members and displayed representatives.
    # Scope, dates and confidence come from the fixture, not ranking SQL.
    filters = question.filters
    for passage in passages:
        counts['checked'] += 1
        if passage['chunkId'] and passage['chunkId'] not in active:
            counts['wrongSpaceOrInactive'] += 1
        texts = []
        for span in passage['spans']:
            page = pages.get(span['pageId'])
            if page is None:
                counts['badLocation'] += 1
                continue
            issue = issues[page['document_id']]
            number = page['page_no']
            text = issue.pages[number-1]
            if (span['docId'] != page['document_id'] or span['pageNo'] != number
                    or span['pageUuid'] != page['uuid'] or span['documentUuid'] != page['doc_uuid']
                    or span['libraryUuid'] != page['lib_uuid'] or span['sourceFileId'] != page['source_file_id']
                    or span['bookPageLabel'] != f'第{number}版' or not span['ranges']):
                counts['badLocation'] += 1
            if span['textVersion'] != _hash(text) or '撤销旧契券' in passage['text']:
                counts['stale'] += 1
            if ((question.scope is not None and issue.key not in question.scope)
                    or issue.year < int(filters.get('timeFrom', 1)) or issue.year > int(filters.get('timeTo', 9999))
                    or issue.year + 5 < int(filters.get('pubFrom', 1))
                    or (filters.get('confirmedOnly') and number == 3)):
                counts['outOfScope'] += 1
            for r in span['ranges']:
                if not 0 <= r['start'] < r['end'] <= len(text):
                    counts['badLocation'] += 1
                texts.append(text[r['start']:r['end']])
        # Every fixture uses a single-page source and at most 240 characters.
        if not texts or ' '.join(passage['text'].split()) != ' '.join(' '.join(texts).split()):
            counts['badLocation'] += 1


def evaluate_split(folder, issues, reranker):
    docs, engine = populate(folder, issues)
    by_id = {docs[p.key]: p for p in issues}
    names = {i: p.key for i, p in by_id.items()}
    tasks = questions(issues)
    details = []
    summaries = {route: defaultdict(list) for route in ROUTES}
    audit = {route: Counter(checked=0, stale=0, badLocation=0, wrongSpaceOrInactive=0, outOfScope=0)
             for route in ROUTES}
    with closing(db.connect(folder / db.LIB_DB_NAME)) as conn:
        pages = {p['id']: p for p in conn.execute("""
            SELECT p.*, d.uuid doc_uuid, li.library_uuid lib_uuid FROM adopted_pages p
            JOIN documents d ON d.id=p.document_id CROSS JOIN library_identity li
        """)}
        active = {row[0] for row in conn.execute("""SELECT c.id FROM text_chunks c JOIN text_chunk_sets cs
            ON cs.id=c.set_id WHERE c.state='active' AND cs.space_id=?""", (engine.name,))}
        for question in tasks:
            scope = [docs[k] for k in question.scope] if question.scope is not None else None
            prepared = vector_search.prepare_vector_query(conn, folder, question.text, filters=question.filters,
                                                          scope=scope, query_preflight=True)
            vector = None
            if not prepared.short_circuit_empty:
                vector, _ = vector_search.encode_query_vector(prepared, embedder=engine)
            record = dict(**asdict(question), results={})
            for route in ROUTES:
                before, after, members, status = _search(conn, prepared, vector, route, reranker)
                observed = {id(passage): passage for passage in before + after + members}
                _audit(question, observed.values(), pages, active, by_id, audit[route])
                entry = dict(foldedMembers=len(members), rerankStatus=status)
                for stage, hits in (('beforeFold', before), ('afterFold', after)):
                    positions = [_ranges(passage, names) for passage in hits]
                    metric = score(question.gold, positions)
                    entry[stage] = metric
                    summaries[route][stage].append(metric)
                    if stage == 'afterFold':
                        summaries[route][question.kind].append(metric)
                        entry['top10'] = [[asdict(r) for r in row] for row in positions[:10]]
                record['results'][route] = entry
            details.append(record)
    engine.close()
    return dict(issues=list(docs), sources={p.key: p.pages for p in issues},
                queries=len(tasks), positiveQueries=sum(bool(q.gold) for q in tasks),
                annotations=sum(len(q.gold) for q in tasks), activeChunks=len(active),
                metrics={name: {stage: summarize(items) for stage, items in table.items()}
                         for name, table in summaries.items()}, audit=audit, details=details)


def evaluate():
    def block_network(*args, **kwargs):
        raise AssertionError('No network calls are allowed in the synthetic evaluator')

    with tempfile.TemporaryDirectory(prefix='synthetic-passages-') as path, \
            patch.dict(os.environ, {'SK_RUNTIME_DIR': str(Path(path) / 'runtime')}), \
            patch.object(socket.socket, 'connect', block_network), \
            patch.object(vector_ai.CloudHTTP, 'json', _rerank):
        service = save_service(dict(id='synthetic-rerank', name='本机模拟重排', type='rerank', provider='Cohere',
                                    protocol='cohere-rerank', base_url='http://127.0.0.1:9876/v2',
                                    model='rerank-v4.0-fast'))
        results = {}
        for name, holdout in (('development', False), ('holdout', True)):
            issues = [make_issue(i) for i in range(len(PLACES)) if (i % 3 == 2) == holdout]
            results[name] = evaluate_split(Path(path) / name, issues, service)
    return {
        'synthetic': True,
        'method': 'Generated news and source quotes in disjoint libraries. Character n-gram hash vectors and a '
                  'simulated reranker using only query-term coverage. No vendor or historical accuracy claim.',
        'scoring': 'Macro positive-query recall@50, nDCG@10 and MRR. Credit one fully contained gold interval '
                   'per result once. Same-issue metrics cover questions with several gold intervals in an issue. '
                   'Duplicate rate counts top-50 rows overlapping a prior row by at least 80% of the shorter source. '
                   'No-answer and excluded-scope questions are reported separately, without a relevance threshold.',
        'splits': results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='Write the full report including evidence and top-ten positions')
    args = parser.parse_args()
    report = evaluate()
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    for split in report['splits'].values():
        split.pop('details')
        split.pop('sources')
        split['metrics'] = {route: {key: rows[key] for key in ('beforeFold', 'afterFold')}
                            for route, rows in split['metrics'].items()}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(any(value for s in report['splits'].values() for audit in s['audit'].values()
                   for key, value in audit.items() if key != 'checked'))


if __name__ == '__main__':
    raise SystemExit(main())
