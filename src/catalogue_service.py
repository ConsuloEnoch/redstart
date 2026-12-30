"""统一全目只读适配：真实字段、FTS、全结果统计、分页及 OCR 文本。"""
from __future__ import annotations
from collections import Counter, defaultdict
import json
import re
from src import item_time
from src.filters import DocFilter,FieldCond,resolve_doc_ids,parse_pub_year
from src.textnorm import normalize,query_terms,find_ranges
from src.search_expression import compile_expression,expression_terms,expand_script_variants

FIELDS={'title':'title','author':'author','publisher':'publisher','place':'pub_place','archive':'source_archive','identifier':'identifier'}
SORTS={'id','title','author','publisher','place','type','year','itemTime','pages','ocr','vector','tag','relevance','hits','occurrences'}
MAX_IDS=200_000
_SPACE_UNSET=object()

def bounded(value):
    if len(json.dumps(value,ensure_ascii=False,separators=(',', ':')).encode('utf-8'))>3_800_000:raise ValueError('结果清单过大，请缩小文献范围后重试；未截断结果。')
    return value


def publication_rows(years):
    """Keep the small-response contract, aggregate large timelines by year."""
    if len(years) <= 512:
        return [{'year': year} for year in years]
    return [{'year': year, 'count': n} for year, n in Counter(years).items()]

def validate(query,scope,offset,limit,sort):
    if not isinstance(query,dict) or not isinstance(sort,str) or (sort not in SORTS and not re.fullmatch(r'custom\.[a-f0-9]{32}',sort)):raise ValueError('查询或排序无效。')
    if query.get('matchUnit','page') not in ('page','paragraph'):raise ValueError('匹配范围请选择同页或同段落。')
    for flag in ('confirmedOnly','unknownYearOnly','scriptVariants'):
        if flag in query and type(query[flag]) is not bool:raise ValueError('查询开关必须是布尔值。')
    if not isinstance(offset,int) or offset<0 or limit not in (20,50,100):raise ValueError('分页参数无效。')
    if scope is not None and (not isinstance(scope,list) or len(scope)>MAX_IDS or any(type(item) is not int or item<1 for item in scope)):raise ValueError('圈定范围无效。')
    for start,end,label in (('pubFrom','pubTo','出版年'),('timeFrom','timeTo','页面年代')):
        for name in (start,end):
            value=query.get(name,'')
            if value and (not isinstance(value,str) or not re.fullmatch(r'[0-9]{1,4}',value) or int(value)<1):raise ValueError(f'{label}请输入 1–9999 年。')
        if query.get(start) and query.get(end) and int(query[start])>int(query[end]):raise ValueError(f'{label}起始年不能大于结束年。')
    if query.get('itemTimeFrom') or query.get('itemTimeTo'):
        item_time.parse_item_time_filter(query.get('itemTimeFrom',''),query.get('itemTimeTo',''))
    isbn=str(query.get('isbn','')).replace('-','').replace(' ','')
    if isbn and not re.fullmatch(r'(?:[0-9]{13}|[0-9]{9}[0-9Xx])',isbn):raise ValueError('ISBN 格式无效。')
    rows=query.get('conditions',[])
    if not isinstance(rows,list) or len(rows)>32:raise ValueError('最多支持 32 个字段条件。')
    main=query.get('keyword','')
    if not isinstance(main,str) or len(main)>2048:raise ValueError('关键词过长。')
    if main.strip():
        rows=[{'field':query.get('keywordField','fulltext'),'op':query.get('keywordOp','contains'),
               'value':main,'junction':'AND','mode':query.get('keywordMode','or'),
               'near':query.get('keywordNear',5)},*rows]
    validated = []
    for row in rows:
        if not isinstance(row,dict) or row.get('field') not in {*FIELDS,'fulltext'} or row.get('op') not in {'contains','not','eq','prefix'} or row.get('junction','AND') not in {'AND','OR','NOT'}:raise ValueError('字段条件无效。')
        if not isinstance(row.get('value'),str) or not row['value'].strip() or len(row['value'])>2048:raise ValueError('字段值缺失或过长。')
        if row['field']=='fulltext' and row['op'] in {'contains','not'}:
            if query.get('scriptVariants'):
                tree = expand_script_variants(row['value'], mode=row.get('mode','or'), near=row.get('near',5))
                row = dict(row, value=tree)
            compile_expression(row['value'], mode=row.get('mode','or'), near=row.get('near',5))
        validated.append(row)
    return validated

def _selected_space(conn):
    """Read the selected space on this connection; browsing must not open a writer."""
    from pathlib import Path
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name='library_ingestion_defaults'").fetchone():
        row = conn.execute('SELECT index_space_id FROM library_ingestion_defaults WHERE singleton=1').fetchone()
        if row is not None:
            return row[0]
    root = Path(conn.execute('PRAGMA database_list').fetchone()[2]).parent
    # Most libraries have no legacy profile at all. Do not import the model
    # facade, initialise native numerical libraries or migrate model settings
    # merely to discover that no embedding space has been selected.
    from src.config import load_config
    try:
        section = load_config(root).get('processing', {})
    except (SystemExit, OSError, ValueError):
        return None
    if not isinstance(section, dict) or not section.get('profile'):
        return None
    from src.processing import resolve_profile, vector_space, ModelError
    try:
        settings = resolve_profile(library=root).get('embedding')
        return vector_space(settings) if settings else None
    except (ModelError, OSError):
        return None


def _document_coverage(conn, space, doc_id, check_cancel):
    """Single-document compatibility view, including eligible uncovered pages."""
    from .catalogue_status import PageStatus
    from .chunk_index import available
    from .db import NONBLANK_TEXT
    if not available(conn):
        return {}
    coverage = {row[0]: 0.0 for row in conn.execute(
        f"SELECT id FROM pages WHERE document_id=? AND ocr_status='done' AND {NONBLANK_TEXT}", (doc_id,))}
    for _, page, ratio in PageStatus(conn).chunk_ratios([doc_id], space, check_cancel):
        coverage[page] = ratio
    return coverage


def basic_metadata(conn, doc_ids=None):
    """Document fields only: never inspect OCR bodies or vector coverage."""
    if doc_ids == []:return {}
    where=' WHERE d.id IN (SELECT value FROM json_each(?))' if doc_ids is not None else ''
    params=(json.dumps(doc_ids),) if doc_ids is not None else ()
    rows=conn.execute('SELECT d.* FROM documents d'+where,params).fetchall()
    times=item_time.get_item_times(conn,[row['id'] for row in rows])
    tags=defaultdict(list)
    tag_where=' WHERE dt.document_id IN (SELECT value FROM json_each(?))' if doc_ids is not None else ''
    for row in conn.execute('SELECT dt.document_id,t.name FROM document_tags dt JOIN tags t ON t.id=dt.tag_id'+tag_where+' ORDER BY t.name',params):tags[row[0]].append(row[1])
    return {row['id']:{'id':row['id'],**({'uuid':row['uuid']} if 'uuid' in row.keys() and row['uuid'] else {}),
        'readerRevision':row['reader_revision'] if 'reader_revision' in row.keys() else 0,
        'entryOrigin':row['entry_origin'] if 'entry_origin' in row.keys() else 'import',
        'itemTime':times.get(row['id']),
        'title':row['title'],'author':row['author'] or '', 'publisher':row['publisher'] or '',
        'place':row['pub_place'] or '', 'archive':row['source_archive'] or '',
        'identifier':row['identifier'] or '', 'isbn':row['isbn'] or '', 'type':row['doc_type'] or '',
        'year':year if year and 1<=year<=9999 else None, 'pages':row['page_count'] or 0,
        'ocrDone':0,'vectorDone':0,'tag':', '.join(tags[row['id']]),'tags':tags[row['id']],
        'confirmed':False,'body':'','searchPages':[]} for row in rows for year in [parse_pub_year(row['pub_year'])]}


def metadata(conn, doc_id=None, *, doc_ids=None, selected_space=_SPACE_UNSET, check_cancel=lambda:None,
             all_eligible_covered=False):
    from .catalogue_status import PageStatus

    docs = basic_metadata(conn, [doc_id] if doc_id is not None else doc_ids)
    if not docs:
        return {}
    ids = list(docs)
    space = _selected_space(conn) if selected_space is _SPACE_UNSET else selected_space
    status = PageStatus(conn)
    counts, eligible = status.visible_counts(ids)
    # Only the vector reader can supply a complete, same-snapshot census.
    # Preserve the ordinary path whenever coverage is unknown or incomplete.
    full, partial = (eligible, {}) if all_eligible_covered else status.vector_counts(ids, space, check_cancel)
    for did, doc in docs.items():
        check_cancel()
        pages, done = counts.get(did, (0, 0))
        vectors, target = full.get(did, 0), eligible.get(did, 0)
        doc.update(pages=pages, ocrDone=done, vectorDone=vectors, vectorEligible=target,
                   vectorSkipped=done-target, vectorPartial=partial.get(did, 0),
                   vectorComplete=bool(pages and done == pages and vectors == target))
    return docs


def eligible_keys(conn,query,doc_ids,all_keys):
    if not (query.get('timeFrom') or query.get('timeTo') or query.get('confirmedOnly')):return all_keys
    lo=int(query.get('timeFrom') or 1);hi=int(query.get('timeTo') or 9999)
    conf="= 'confirmed'" if query.get('confirmedOnly') else "IN ('confirmed','pending')"
    return {(row[0],row[1]) for row in conn.execute(f'''SELECT DISTINCT document_id,scan_page_no FROM page_times
        WHERE year_int<=? AND COALESCE(year_end_int,year_int)>=? AND confidence {conf}''',(hi,lo)) if row[0] in doc_ids}&all_keys

def segments(text,terms):
    ranges=sorted(find_ranges(text,terms,ignore_ascii_case=True));merged=[]
    for start,end in ranges:
        if merged and start<=merged[-1][1]:merged[-1]=(merged[-1][0],max(end,merged[-1][1]))
        else:merged.append((start,end))
    out=[];pos=0
    for start,end in merged:
        if start>pos:out.append({'text':text[pos:start],'hit':False})
        out.append({'text':text[start:end],'hit':True});pos=end
    if pos<len(text):out.append({'text':text[pos:],'hit':False})
    return out

def positive_terms(rows):
    out=[]
    for row in rows:
        if row['field']=='fulltext' and row['op']!='not' and row.get('junction')!='NOT':
            out.extend(expression_terms(row['value']) if row['op']=='contains' else query_terms(row['value']))
    return list(dict.fromkeys(out))

def query_catalogue(conn,query,scope=None,offset=0,limit=50,sort='id',descending=False,*,metadata_cache=None,analysis=None,check_cancel=lambda:None,sort_progress=False):
    from gui.catalogue_query import execute
    return execute(conn,query,scope,offset,limit,sort,descending,metadata_cache,analysis,check_cancel=check_cancel,sort_progress=sort_progress)


def reader_document_summary(conn, doc_id):
    """Reader header only: no OCR body scans, vector coverage or model settings."""
    row = conn.execute('SELECT id,title,page_count,reader_revision FROM documents WHERE id=?', (doc_id,)).fetchone()
    if row is None:
        return None
    # The composite document/page index answers MAX without scanning page bodies.
    # It also keeps direct/legacy imports with a stale cached count navigable.
    last_page = conn.execute('SELECT MAX(page_no) FROM pages WHERE document_id=?', (doc_id,)).fetchone()[0] or 0
    return {'id': row['id'], 'title': row['title'], 'pages': max(row['page_count'] or 0, last_page),
            'readerRevision': row['reader_revision'], 'itemTime': item_time.get_item_time(conn, doc_id)}


def read_page(conn,doc_id,page_no,query,offset=0,limit=60_000,version=None,*,check_cancel=lambda:None,summary_only=False):
    import hashlib
    if type(doc_id) is not int or doc_id<1 or type(page_no) is not int or page_no<1 or type(offset) is not int or offset<0:raise ValueError('文献或页号无效。')
    check_cancel()
    doc=reader_document_summary(conn,doc_id) if summary_only else metadata(conn,doc_id,check_cancel=check_cancel).get(doc_id)
    if not doc:raise ValueError('文献不存在或已删除。')
    row=conn.execute('SELECT ocr_text,ocr_status FROM pages WHERE document_id=? AND page_no=?',(doc_id,page_no)).fetchone()
    if not row:raise ValueError('该扫描页不存在。')
    text=row[0] or '';hasher=hashlib.sha256()
    for start in range(0,len(text),60_000):
        check_cancel();hasher.update(text[start:start+60_000].encode('utf-8'))
    digest=hasher.hexdigest()
    if version and version!=digest:raise ValueError('正文已改变，请重新载入，未拼接不同版本的文本。')
    rows=validate(query,None,0,50,'id');terms=positive_terms(rows);end=min(len(text),offset+min(limit,60_000))
    # 带前后重叠定位跨 chunk 的词，再裁剪为当前窗口。
    pad=max((len(term) for term in terms),default=0);start=max(0,offset-pad);stop=min(len(text),end+pad)
    raw_segments=segments(text[start:stop],terms);clipped=[];pos=start
    for item in raw_segments:
        right=pos+len(item['text']);a=max(pos,offset);b=min(right,end)
        if b>a:clipped.append({'text':item['text'][a-pos:b-pos],'hit':item['hit']})
        pos=right
    label=conn.execute('SELECT book_page_label FROM page_labels WHERE document_id=? AND scan_page_no=?',(doc_id,page_no)).fetchone()
    check_cancel()
    return bounded({'doc':doc,'page':page_no,'label':label[0] if label else None,'status':row[1],'segments':clipped,
        'totalChars':len(text),'nextOffset':end,'textVersion':digest})
