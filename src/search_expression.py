"""Shared full-text expression parser for the desktop service and CLI.

Every leaf is quoted after Chinese normalization/tokenization. User input is
never passed through as SQLite MATCH syntax. NEAR distributes boolean groups
with a fixed budget instead of discarding their boolean meaning.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re

from .textnorm import SUPPLEMENT, cjk_bigrams, mixed_edges, normalize, query_terms

MAX_LENGTH = 2048
MAX_TOKENS = 256
MAX_NESTING = 16
MAX_NEAR_BRANCHES = 64


class QuerySyntaxError(ValueError):
    """Invalid or over-budget expression; callers must keep old results."""


@dataclass(frozen=True)
class Term:
    value: str
    phrase: bool = False
    match_character: bool = False
    implicit_near: int | None = None


@dataclass(frozen=True)
class Binary:
    op: str
    left: Expression
    right: Expression
    distance: int = 5


Expression = Term | Binary


def _syntax_boundary(char: str) -> bool:
    return not char or char.isspace() or char in '()"' or '\u3400' <= char <= '\u9fff'


def _operator_end(raw: str, index: int) -> int | None:
    """Chinese can adjoin an operator; Latin words such as BRAND stay literal."""
    if index and not _syntax_boundary(raw[index - 1]):
        return None
    match = re.match(r'(?:AND|OR|NEAR|NOT|XOR|&&|\|\||[&|!+])', raw[index:], re.I)
    if match is None:
        return None
    end = index + len(match[0])
    if raw[end:end + 1] == '/':
        end += 1
        while end < len(raw) and not _syntax_boundary(raw[end]):
            end += 1
    return end if _syntax_boundary(raw[end:end + 1]) else None


def _literal_word(value: str) -> bool:
    # A mixed Chinese/Latin atom must not bypass literal validation merely
    # because it includes an acronym or an operator-looking Latin word.
    return bool(re.search(r'[\u3400-\u9fff]', value) and not any(char.isspace() for char in value))


def _tokens(raw: str) -> list[Term | str]:
    tokens: list[Term | str] = []
    index = 0
    while index < len(raw):
        char = raw[index]
        if char.isspace():
            index += 1
            continue
        if char in '()':
            tokens.append(char)
            index += 1
        elif char == '"':
            index += 1
            value = []
            while index < len(raw):
                if raw[index] == '"':
                    if index + 1 < len(raw) and raw[index + 1] == '"':
                        value.append('"')
                        index += 2
                        continue
                    break
                value.append(raw[index])
                index += 1
            if index == len(raw):
                raise QuerySyntaxError('双引号未闭合。')
            if not ''.join(value).strip():
                raise QuerySyntaxError('双引号内请填写关键词。')
            tokens.append(Term(''.join(value), phrase=True))
            index += 1
        else:
            end = _operator_end(raw, index)
            if end is None:
                end = index + 1
                while end < len(raw) and not raw[end].isspace() and raw[end] not in '()"' and _operator_end(raw, end) is None:
                    end += 1
            value = raw[index:end]
            upper = value.upper()
            if upper in {'AND', 'OR', 'NEAR'} or upper.startswith('NEAR/'):
                if upper.startswith('NEAR/'):
                    distance = upper[5:]
                    if not re.fullmatch(r'[0-9]{1,3}', distance) or not 1 <= int(distance) <= 100:
                        raise QuerySyntaxError('NEAR 距离须为 1–100。')
                tokens.append(upper)
            elif upper in {'NOT', 'XOR', '&&', '||', '&', '|', '!', '+'} or upper.startswith(('AND/', 'OR/')):
                raise QuerySyntaxError('全文运算符仅支持 AND、OR、NEAR/1–100；检索字面值请加双引号。')
            else:
                tokens.append(Term(value))
            index = end
        if len(tokens) > MAX_TOKENS:
            raise QuerySyntaxError('检索式最多支持 256 个词、运算符和括号。')
    return tokens


def parse_expression(raw: str | Expression, *, mode: str = 'or', near: int = 5) -> Expression | None:
    # A validated query can carry its expanded tree through candidate lookup,
    # paragraph checks, highlighting and counts without serializing user text.
    if isinstance(raw, (Binary, Term)):
        return raw
    if not isinstance(raw, str) or len(raw) > MAX_LENGTH:
        raise QuerySyntaxError('检索式最多支持 2048 个字符。')
    if mode not in {'or', 'all', 'near'}:
        raise QuerySyntaxError('检索模式无效。')
    if type(near) is not int or not 1 <= near <= 100:
        raise QuerySyntaxError('NEAR 距离须为 1–100。')
    source = _tokens(raw)
    if not source:
        return None
    tokens: list[Term | str] = []
    implicit = {'or': 'OR', 'all': 'AND', 'near': f'NEAR/{near}'}[mode]
    for token in source:
        if tokens and (isinstance(tokens[-1], Term) or tokens[-1] == ')') and (isinstance(token, Term) or token == '('):
            tokens.append(implicit)
        tokens.append(token)
    position = 0
    precedence = {'OR': 1, 'AND': 2, 'NEAR': 3}

    def parse(minimum: int = 1, depth: int = 0) -> Expression:
        nonlocal position
        if depth > MAX_NESTING:
            raise QuerySyntaxError('括号嵌套最多支持 16 层。')
        if position == len(tokens):
            raise QuerySyntaxError('检索式缺少关键词，不能以运算符结尾。')
        token = tokens[position]
        position += 1
        if isinstance(token, Term):
            left: Expression = token
        elif token == '(':
            if position < len(tokens) and tokens[position] == ')':
                raise QuerySyntaxError('括号内请填写检索条件。')
            left = parse(depth=depth + 1)
            if position == len(tokens) or tokens[position] != ')':
                raise QuerySyntaxError('缺少右括号。')
            position += 1
        elif token == ')':
            raise QuerySyntaxError('右括号前缺少关键词或对应的左括号。')
        else:
            raise QuerySyntaxError('检索式中的关键词与运算符顺序无效。')
        while position < len(tokens) and isinstance(tokens[position], str) and tokens[position] != ')':
            operator = str(tokens[position])
            op = operator.split('/')[0]
            if precedence.get(op, 0) < minimum:
                break
            position += 1
            right = parse(precedence[op] + 1, depth)
            distance = int(operator.split('/')[1]) if '/' in operator else near if op == 'NEAR' else 5
            left = Binary(op, left, right, distance)
        return left

    result = parse()
    if position != len(tokens):
        raise QuerySyntaxError('多余的右括号。')
    return result


@lru_cache(maxsize=1)
def _variant_converters():
    from opencc import OpenCC

    # Use the regional character tables only, without vocabulary substitution.
    return tuple(OpenCC(name) for name in ('s2tw', 's2hk', 'tw2s', 'hk2s'))


def expand_script_variants(raw: str, *, mode: str = 'or', near: int = 5) -> Expression:
    """Expand individual operands, keeping quoted phrases and NEAR distances intact."""
    expression = parse_expression(raw, mode=mode, near=near)
    if expression is None:
        raise QuerySyntaxError('请填写检索条件。')
    # A lone unquoted operand in mode=near applies the distance to its own
    # token sequence. Preserve that behavior when it expands into an OR.
    single_near = near if mode == 'near' and isinstance(expression, Term) and not expression.phrase else None

    def visit(node: Expression, positional: bool) -> Expression:
        if isinstance(node, Binary):
            positional |= node.op == 'NEAR'
            return Binary(node.op, visit(node.left, positional), visit(node.right, positional), node.distance)
        if not re.search(r'[\u3400-\u9fff]', node.value):
            return node
        # Ordinary indexes are already t2s. Collapse equivalent forms *before*
        # constructing the OR, so e.g. 禮拜/礼拜 never increase BM25 or counts.
        spellings = dict.fromkeys(c.convert(node.value) for c in _variant_converters())
        spellings.pop(node.value, None)
        if not spellings:
            return node
        character = not (positional or node.phrase or single_near) and len(node.value) == 1
        seen = {normalize(node.value)}
        result: Expression = Term(node.value, node.phrase, character, single_near)
        for value in spellings:
            normalized = normalize(value)
            if normalized not in seen:
                seen.add(normalized)
                result = Binary('OR', result, Term(value, node.phrase, character, single_near))
        return result

    return visit(expression, False)


@lru_cache(maxsize=1)
def _words_by_final_character() -> dict[str, list[str]]:
    """References into the same local lexicon that produced the primary tokens."""
    import jieba

    jieba.initialize()
    words: dict[str, list[str]] = {}
    han = re.compile(r'[\u3400-\u9fff]+')
    for word, frequency in jieba.dt.FREQ.items():
        if frequency and len(word) > 1 and han.fullmatch(word):
            words.setdefault(word[-1], []).append(word)
    return words


def _character_match(value: str) -> str:
    # A single Han character need not be a standalone jieba token. Prefixes cover leading
    # characters and the supplemental bigrams, dictionary endings cover 報紙.
    # Keep unknown endings subject to the available index; never scan OCR blobs.
    parts = [_quote(value) + '*', _quote(SUPPLEMENT + value) + '*']
    parts.extend(_quote(word) for word in _words_by_final_character().get(value, ()))
    return ' OR '.join(parts)


def _quote(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _words(term: Term) -> list[str]:
    return [_quote(word) for word in query_terms(term.value)] or ['""']


def _near_options(expression: Expression) -> list[tuple[list[str], list[str]]]:
    """(required phrases, nested distance guards), with bounded distribution."""
    if isinstance(expression, Term):
        words = _words(expression)
        return [([' + '.join(words)] if expression.phrase else words, [])]
    left, right = _near_options(expression.left), _near_options(expression.right)
    count = len(left) + len(right) if expression.op == 'OR' else len(left) * len(right)
    if count > MAX_NEAR_BRANCHES:
        raise QuerySyntaxError('NEAR 分组展开超过 64 个分支，请拆分检索式。')
    if expression.op == 'OR':
        return left + right
    options = []
    for left_words, left_guards in left:
        for right_words, right_guards in right:
            words = left_words + right_words
            guards = left_guards + right_guards
            if expression.op == 'NEAR':
                # A wider group at the same distance implies its subgroups;
                # keep a single NEAR for the existing flat --near mode.
                guards = [guard for guard in guards if not guard.endswith(f', {expression.distance})')]
                guards = [*guards, f"NEAR({' '.join(words)}, {expression.distance})"]
            options.append((words, guards))
    return options


def _compound_cjk_bigrams(term: Term) -> list[str]:
    """Use Chinese anchors only. ASCII substrings need not be whole tokens."""
    if term.phrase or not _literal_word(term.value):
        return []
    norm = normalize(term.value)
    return list(dict.fromkeys(cjk_bigrams(norm) or mixed_edges(norm)))


def _render(expression: Expression, mode: str, *, legacy: bool = False, preview: bool = False) -> tuple[str, int]:
    """SQL and effective FTS precedence; only emit necessary parentheses."""
    if isinstance(expression, Term):
        words = _words(expression)
        if expression.implicit_near is not None:
            return f"NEAR({' '.join(words)}, {expression.implicit_near})", 4
        if expression.phrase:
            return ' + '.join(words), 4
        if preview and _literal_word(expression.value):
            # A literal is one logical operand. Alternative index spellings
            # must not appear as user-entered ORs or private-use characters.
            return _quote(normalize(expression.value)), 4
        if expression.match_character:
            return _character_match(normalize(expression.value)), 1
        anchors = _compound_cjk_bigrams(expression)
        if anchors:
            # A bigram is in either the primary or the supplemental namespace.
            # Only the primary stream is addressed by phrase / NEAR expressions.
            parts = [f'({_quote(w)} OR {_quote(SUPPLEMENT + w)})' for w in anchors]
            if legacy and (len(words) > 1 or len(anchors) > 1):
                # Pre-bigram rows may only share a subset of jieba tokens with
                # the query. The full literal guard still excludes false hits.
                primary = ' OR '.join(words)
                return primary + ' OR (' + ' AND '.join(parts) + ')', 1
            return ' AND '.join(parts), 2 if len(parts) > 1 else 4
        op = 'AND' if mode in {'all', 'near'} else 'OR'
        return f' {op} '.join(words), 4 if len(words) == 1 else 2 if op == 'AND' else 1
    if expression.op == 'NEAR':
        options = _near_options(expression)
        if len(options) == 1 and len(options[0][1]) == 1:
            return options[0][1][0], 4
        branches = [' AND '.join(dict.fromkeys(guards)) for _, guards in options]
        return ' OR '.join(branches), 1 if len(branches) > 1 else 2
    # AND/OR are associative. Flatten their runs rather than serializing a
    # left-deep AST into hundreds of parentheses (FTS has a bounded parser
    # stack even when the input is within our token/character budgets).
    children: list[Expression] = []

    def collect(node: Expression) -> None:
        if isinstance(node, Binary) and node.op == expression.op:
            collect(node.left)
            collect(node.right)
        else:
            children.append(node)

    collect(expression)
    precedence = 2 if expression.op == 'AND' else 1
    parts = []
    for child in children:
        sql, child_precedence = _render(child, mode, legacy=legacy, preview=preview)
        parts.append(f'({sql})' if child_precedence < precedence else sql)
    return f' {expression.op} '.join(parts), precedence


def compile_expression(raw: str | Expression, *, mode: str = 'or', near: int = 5, legacy: bool = False,
                       preview: bool = False) -> str:
    expression = parse_expression(raw, mode=mode, near=near)
    if expression is None:
        return '""'
    if isinstance(expression, Term) and not expression.phrase and mode == 'near':
        return f"NEAR({' '.join(_words(expression))}, {near})"
    match, _ = _render(expression, mode, legacy=legacy)
    if len(match) > 65_536:
        raise QuerySyntaxError('检索式展开过长，请拆分检索式。')
    if preview:
        return _render(expression, mode, preview=True)[0]
    return match


def _position_verifier(conn):
    """Verify candidates from the old unmarked tail against jieba positions."""
    import sqlite3
    from .textnorm import primary_terms

    memory = sqlite3.connect(":memory:")
    memory.execute("CREATE VIRTUAL TABLE original USING fts5(body)")

    def check(normalized, match):
        memory.execute("DELETE FROM original")
        memory.execute("INSERT INTO original(rowid,body) VALUES(1,?)",
                       (" ".join(primary_terms(normalized or "")),))
        return memory.execute("SELECT 1 FROM original WHERE original MATCH ?", (match,)).fetchone() is not None

    conn.create_function("sk_primary_match", 2, check, deterministic=True)


def match_parts(conn, raw, *, mode='or', near=5):
    """Return the MATCH and its page predicate together for all real entry points."""
    from .db import has_legacy_segments
    legacy = has_legacy_segments(conn)
    guard, params = literal_filter(raw, mode=mode, near=near, legacy=legacy)
    if 'sk_primary_match(' in guard:
        _position_verifier(conn)
    return compile_expression(raw, mode=mode, near=near, legacy=legacy), guard, params


def literal_filter(raw: str | Expression, *, mode: str = 'or', near: int = 5, legacy: bool = False) -> tuple[str, list[str]]:
    """Refine candidate tokens against normalized text with the same Boolean AST."""
    expression = parse_expression(raw, mode=mode, near=near)
    if expression is None:
        return '', []
    params = []

    def guard_term(term):
        if term.phrase or not _literal_word(term.value):
            return False
        value = normalize(term.value)
        # A two-character Chinese token or its marked duplicate proves
        # contiguity, so high-frequency words stay on the covering index.
        return (len(query_terms(term.value)) > 1 or
                bool(_compound_cjk_bigrams(term) and not re.fullmatch(r'[\u3400-\u9fff]{2}', value)))

    single_near = isinstance(expression, Term) and not expression.phrase and mode == 'near'

    def positional(node):
        return (node.phrase or single_near or node.implicit_near is not None) if isinstance(node, Term) else node.op == 'NEAR'

    def guarded(node):
        if legacy and positional(node):
            return True
        if isinstance(node, Term):
            return guard_term(node)
        return guarded(node.left) or guarded(node.right)

    if not guarded(expression):
        return '', []

    def fts(node):
        match = compile_expression(raw, mode=mode, near=near, legacy=legacy) if single_near else _render(node, mode, legacy=legacy)[0]
        params.append(match)
        sql = 'p.id IN (SELECT rowid FROM pages_fts WHERE pages_fts MATCH ?)'
        if legacy and positional(node):
            params.append(match)
            sql += (" AND CASE WHEN substr(p.ocr_text_seg,1,1)=char(8291) THEN 1 "
                    "ELSE sk_primary_match(p.ocr_text_norm,?) END")
        return '(' + sql + ')'

    def render(node):
        if isinstance(node, Term):
            if not guard_term(node):
                return fts(node)
            value = normalize(node.value)
            if re.search(r'[A-Za-z]', value):
                params.append(value.translate(str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')))
                sql = "instr(lower(COALESCE(p.ocr_text_norm,'')),?)>0"
            else:
                params.append(value)
                sql = "instr(COALESCE(p.ocr_text_norm,''),?)>0"
            return '(' + sql + ' AND ' + fts(node) + ')' if legacy and (single_near or node.implicit_near is not None) else sql
        if node.op == 'NEAR':
            tests = [fts(node)]
            for child in (node.left, node.right):
                if guarded(child):
                    tests.append(render(child))
            return '(' + ' AND '.join(tests) + ')'
        # Keep each associative run flat. SQLite's parser stack can overflow
        # at ~40 parenthesized terms despite the supported 256-input budget.
        parts = []
        def collect(child):
            if isinstance(child, Binary) and child.op == node.op:
                collect(child.left)
                collect(child.right)
            else:
                parts.append(render(child))
        collect(node)
        return '(' + f' {node.op} '.join(parts) + ')'

    return render(expression), params


def expression_terms(raw: str | Expression) -> list[str]:
    """Normalized highlight words, without operators or grouping punctuation."""
    expression = parse_expression(raw)

    def visit(node: Expression) -> list[str]:
        if isinstance(node, Term):
            from .textnorm import normalize
            return [normalize(node.value)] if _literal_word(node.value) else query_terms(node.value)
        return visit(node.left) + visit(node.right)

    return list(dict.fromkeys(visit(expression))) if expression else []
