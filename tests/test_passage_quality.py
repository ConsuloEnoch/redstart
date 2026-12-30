"""Contract checks for the synthetic passage metric and production-path observer."""
from dataclasses import replace
import os

from scripts import eval_passage_quality as bench


def test_labels_are_disjoint_exact_page_ranges_and_cover_the_required_cases():
    ids = set()
    total = 0
    for reserved in (False, True):
        issues = [bench.make_issue(i) for i in range(len(bench.PLACES)) if (i % 3 == 2) == reserved]
        by_id = {p.key: p for p in issues}
        assert ids.isdisjoint(by_id)
        ids.update(by_id)
        questions = bench.questions(issues)
        total += len(questions)
        assert {q.kind for q in questions} >= {
            'same_page', 'continuation', 'ocr_noise', 'modern_name', 'multiple_issues',
            'limited_scope', 'not_vectorized', 'withdrawn', 'excluded_year', 'empty_scope', 'no_answer'}
        for q in questions:
            for mark in q.gold:
                issue = by_id[mark.issue]
                assert q.scope is None or mark.issue in q.scope
                text = issue.pages[mark.page-1]
                assert 0 <= mark.start < mark.end <= len(text)
                assert issue.city in text[mark.start:mark.end]
            if q.kind == 'same_page':
                a, b = q.gold
                assert a.issue == b.issue and a.page == b.page and a.end < b.start
            if q.kind == 'continuation':
                assert {e.page for e in q.gold} == {1, 2}
    assert len(ids) == 24 and total == 108


def test_measurement_uses_one_to_one_original_locations_and_real_rank_positions():
    first = bench.Evidence('issue', 1, 5, 12)
    later = bench.Evidence('issue', 1, 32, 38)
    broad = replace(first, start=0, end=40)
    wrong_page = replace(first, page=2)
    wrong_issue = replace(first, issue='other')
    short = replace(first, end=11)
    assert bench.score((first, later), [(broad,)])['recallAt50'] == .5
    metrics = bench.score((first, later), [(wrong_issue,), (wrong_page,), (short,), (first,), (first,), (later,)])
    assert metrics['recallAt50'] == metrics['sameIssueCompleteAt10'] == 1
    assert metrics['reciprocalRank'] == .25 and metrics['duplicates'] == 2
    assert 0 < metrics['ndcgAt10'] < 1
    lower = bench.score((first, later), [(first,)] * 10 + [(later,)])
    assert lower['sameIssueCompleteAt10'] == 0 and lower['sameIssueRecallAt10'] == .5
    assert bench.score((first,), [(later,)] * 50 + [(first,)])['recallAt50'] == 0
    assert 'recallAt50' not in bench.score((), [])
    assert bench.score((first,), [])['zeroResults'] == 1


def test_audit_rejects_stale_out_of_scope_wrong_space_and_bad_locations():
    issue = bench.make_issue(0)
    question = bench.Question('空范围', 'empty_scope', (), scope=())
    pages = {7: dict(document_id=1, page_no=1, uuid='p', doc_uuid='d', lib_uuid='l', source_file_id=4)}
    passage = dict(chunkId='old', text='错误引文', spans=[dict(
        pageId=7, docId=1, pageNo=1, pageUuid='p', documentUuid='d', libraryUuid='l',
        sourceFileId=4, textVersion='old', bookPageLabel='第1版', ranges=[dict(start=0, end=10**6)])])
    counts = bench.Counter()
    bench._audit(question, [passage], pages, set(), {1: issue}, counts)
    assert counts['stale'] == counts['outOfScope'] == counts['wrongSpaceOrInactive'] == 1
    assert counts['badLocation'] >= 1


def test_offline_comparison_exercises_all_routes_and_restores_environment(tmp_path, monkeypatch):
    # Keep the unit run small. The CLI separately runs all 108 questions.
    runtime = tmp_path / 'unused-existing-runtime'
    monkeypatch.setenv('SK_RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(bench, 'PLACES', bench.PLACES[:6])
    result = bench.evaluate()
    assert os.environ['SK_RUNTIME_DIR'] == str(runtime) and not runtime.exists()
    assert result['synthetic'] and set(result['splits']) == {'development', 'holdout'}
    for split in result['splits'].values():
        assert split['queries'] == 4 * len(split['issues']) + 6
        assert set(split['metrics']) == set(bench.ROUTES)
        for route, metrics in split['metrics'].items():
            assert metrics['empty_scope']['rows'] == metrics['excluded_year']['rows'] == 0
            assert metrics['afterFold']['duplicates'] <= metrics['beforeFold']['duplicates']
            assert 0 <= metrics['afterFold']['ndcgAt10'] <= 1
            check = split['audit'][route]
            assert check['checked'] > 0
            assert not any(v for k, v in check.items() if k != 'checked')
        assert split['metrics']['vector']['not_vectorized']['recallAt50'] == 0
        assert split['metrics']['hybrid']['not_vectorized']['recallAt50'] > 0
        assert split['metrics']['vector']['beforeFold']['duplicates'] > 0
        assert split['metrics']['vector']['afterFold']['duplicates'] == 0
        assert any(q['results']['rerank']['rerankStatus'] == 'applied' for q in split['details'])
