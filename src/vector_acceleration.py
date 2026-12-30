"""Optional lossless, read-only-at-query-time matrix for adopted chunk vectors.

SQLite owns the publication pointer and per-space generation. A query either
uses one immutable, verified file from its SQLite snapshot or lets the caller
run the ordinary SQLite scan. Page text and query vectors never enter the file.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing, suppress
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import struct
import threading

from . import capacity, db, edition_scope
from .library_inspection import validate_schema
from .library_lock import library_lock
from .maintenance_gate import access, is_reparse


INDEX_DIR = '.shiliao-vector-index'
_NAME = re.compile(r'[a-f0-9]{32}-[a-f0-9]{32}\.skv')
_MAGIC = b'ShiliaoVectorV1!'
_HEADER = struct.Struct('<16sQ32s32s')  # magic, payload bytes, name hash, payload hash
_READ_SIZE = 4 << 20
_DELTA_LIMIT = 1024
_ORDER_PREFIX = 256
_VERIFIED = OrderedDict()
_GUARD = threading.Lock()


def clear_verification_cache():
    """Force a fresh checksum on the next read, without changing any library."""
    with _GUARD:
        _VERIFIED.clear()


def _check(cancel):
    if cancel is not None and cancel.is_set():
        from .vector_search import VectorSearchError
        raise VectorSearchError('cancelled', '快速索引操作已取消。')


def _prefix(space_id):
    return hashlib.sha256(space_id.encode()).hexdigest()[:32] + '-'


def _directory(root):
    folder = root / INDEX_DIR
    if folder.is_symlink() or (folder.exists() and (is_reparse(folder) or not folder.is_dir())):
        raise ValueError('快速索引位置被占用或包含重解析点。')
    return folder


def _header(name, size, digest):
    return _HEADER.pack(_MAGIC, size - _HEADER.size, hashlib.sha256(name.encode()).digest(), digest)


def is_index_file(path: Path) -> bool:
    """Only skip our own files during transfer, never a whole user directory."""
    name = path.name.removesuffix('.partial')
    if path.parent.name != INDEX_DIR or not _NAME.fullmatch(name):
        return False
    if not path.is_file() or is_reparse(path) or path.stat().st_nlink != 1:
        return False
    with path.open('rb') as stream:
        header = stream.read(_HEADER.size)
        size = os.fstat(stream.fileno()).st_size
    if len(header) != _HEADER.size:
        return False
    magic, length, name_hash, _ = _HEADER.unpack(header)
    complete = length > 0 and length + _HEADER.size == size
    partial = path.name != name and size <= length + _HEADER.size
    return magic == _MAGIC and name_hash == hashlib.sha256(name.encode()).digest() and (complete or partial)


def discard_indexes(root: Path, *, space_id=None, keep=None):
    """Best effort after a successful publication, removal or restore.

    A Windows reader may still own an older mapping. Its file can safely
    remain until the next maintenance operation.
    """
    skipped = 0
    try:
        folder = _directory(root)
        if not folder.is_dir():
            return 0
        for path in folder.iterdir():
            if path.name == keep or (space_id and not path.name.startswith(_prefix(space_id))):
                continue
            try:
                if is_index_file(path):
                    path.unlink()
            except OSError:
                skipped += 1
    except (ValueError, OSError):
        skipped += 1
    return skipped


def _identity(root):
    st = (root / db.LIB_DB_NAME).stat()
    # Snapshot restore swaps the database file even for the same library UUID.
    return [st.st_dev, st.st_ino]


def _library_uuid(conn):
    return conn.execute('SELECT library_uuid FROM main.library_identity WHERE singleton=1').fetchone()[0]


def _supported(conn):
    return conn.execute(
        "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='vector_index_generation'"
    ).fetchone() is not None


def _generation(conn, space_id):
    return conn.execute('SELECT token, manifest_json FROM main.vector_index_generation WHERE space_id=?',
                        (space_id,)).fetchone()


def _changed_keys(conn, space_id):
    """A missing ledger, overflow sentinel or invalid entry forces an exact scan."""
    rows = conn.execute(
        'SELECT chunk_id FROM main.vector_index_delta WHERE space_id=? ORDER BY chunk_id LIMIT ?',
        (space_id, _DELTA_LIMIT + 1),
    ).fetchall()
    if not rows or len(rows) > _DELTA_LIMIT:
        return None
    changes = tuple(row[0] for row in rows)
    if any(not isinstance(cid, str) or not cid or '\x00' in cid for cid in changes):
        return None
    return changes


def _key_dtype(width):
    import numpy as np
    return np.dtype([('doc', '<i8'), ('page', '<i8'), ('start', '<i8'), ('id', f'S{width}')])


def _size(count, dim, width):
    # Matrix, source keys, then a permutation for deterministic tie breaking.
    return _HEADER.size + count * (dim * 4 + 24 + width + 8)


def _manifest(conn, root, space_id):
    if not _supported(conn):
        return 'unsupported', '当前资料库结构不支持快速索引。', None
    row = _generation(conn, space_id)
    if not row or not row[1]:
        return 'missing', '此向量空间尚未建立快速索引。', None
    try:
        info = json.loads(row[1])
        if (not isinstance(info, dict) or info['format'] != 1 or info['space'] != space_id
                or not _NAME.fullmatch(info['name']) or not info['name'].startswith(_prefix(space_id))
                or not re.fullmatch(r'[a-f0-9]{64}', info['digest'])
                or any(type(info[k]) is not int or info[k] < 1 for k in ('units', 'dimension', 'width'))
                or info['width'] > 256 or info['size'] != _size(info['units'], info['dimension'], info['width'])):
            raise ValueError
        if info['uuid'] != _library_uuid(conn) or info['database'] != _identity(root):
            return 'stale', '资料库身份已变化，请重建快速索引。', info
        info['currentToken'] = row[0]
        info['changes'] = ()
        if info['token'] != row[0]:
            changes = _changed_keys(conn, space_id) if info.get('deltaVersion') == 1 else None
            if not changes:
                return 'stale', '采用版变更、增量超限或记录不完整，请重建快速索引。', info
            info['changes'] = changes
        path = _directory(root) / info['name']
        if not path.exists():
            return 'missing', '快速索引文件缺失，请重建。', info
        if not is_index_file(path) or path.stat().st_mtime_ns != info['mtime'] or path.stat().st_size != info['size']:
            raise ValueError
        return 'ready', '', info
    except (TypeError, KeyError, ValueError, OSError, OverflowError, sqlite3.Error):
        return 'corrupt', '快速索引文件或清单异常，请重建。', None


def published_unit_count(conn, space_id):
    """Use the recorded build count only in its unchanged SQLite generation.

    This is the library-wide active vector count, never the number of covered
    pages. A pending delta or unknown identity requires the ordinary SQL count.
    """
    try:
        main = next(row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main')
        if main and Path(main).name == db.LIB_DB_NAME:
            state, _, info = _manifest(conn, Path(main).parent, space_id)
            if state == 'ready' and info['currentToken'] == info['token']:
                return info['units']
    except (OSError, ValueError, sqlite3.Error):
        pass
    return None


def _verify(stream, info, cancel, *, force=False, progress=None):
    """Cold reads and explicit verification check the whole file.

    Warm reads check both the SQLite manifest and the opened file identity.
    No file handles, vectors or personal data are held in the verification cache.
    """
    st = os.fstat(stream.fileno())
    key = (info['name'], st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, info['digest'])
    if (st.st_size != info['size'] or st.st_mtime_ns != info['mtime']
            or stream.read(_HEADER.size) != _header(info['name'], st.st_size, bytes.fromhex(info['digest']))):
        raise ValueError('快速索引文件与清单不符。')
    with _GUARD:
        if not force and key in _VERIFIED:
            return
        _VERIFIED.pop(key, None)
    digest = hashlib.sha256()
    while block := stream.read(_READ_SIZE):
        _check(cancel)
        digest.update(block)
        if progress:
            progress(stream.tell(), st.st_size)
    if digest.hexdigest() != info['digest'] or os.fstat(stream.fileno()).st_mtime_ns != st.st_mtime_ns:
        raise ValueError('快速索引校验失败，请重建。')
    with _GUARD:
        _VERIFIED[key] = True
        if len(_VERIFIED) > 32:
            _VERIFIED.popitem(last=False)


def _layout(conn, space_id):
    from .vector_search import _chunk_source
    n, dim, largest, width = conn.execute(
        'SELECT count(*), min(v.dim), max(v.dim), max(length(CAST(c.id AS BLOB))) '
        + _chunk_source(scoped=False) + "WHERE v.space_id=? AND c.state='active'", (space_id,),
    ).fetchone()
    if not n:
        return None
    if dim != largest or type(dim) is not int or dim < 1 or not 1 <= width <= 256:
        raise ValueError('向量维度或片段标识不一致，请先检查索引。')
    return dict(units=n, dimension=dim, width=width, size=_size(n, dim, width))


def _write_matrix(conn, stream, info, cancel, progress):
    import numpy as np
    from .vector_search import _chunk_order_source, SCAN_BATCH_SIZE
    count, dim = info['units'], info['dimension']
    keys = np.empty(count, dtype=_key_dtype(info['width']))
    cursor = conn.execute(
        'SELECT v.vec, cs.document_id, coalesce(p0.page_no, 2147483647), '
        'coalesce(s0.page_start, 2147483647), c.id '
        + _chunk_order_source(conn, scoped=False)
        + "WHERE v.space_id=? AND c.state='active'", (info['space'],))
    digest = hashlib.sha256()
    # Even a crash mid-write leaves a recognisable, never-published partial.
    stream.write(_header(info['name'], info['size'], bytes(32)))
    pos = 0
    unit_norms = True
    while batch := cursor.fetchmany(SCAN_BATCH_SIZE):
        _check(cancel)
        blobs = []
        for vec, did, page, start, cid in batch:
            if len(vec) != dim * 4 or not cid or '\x00' in cid:
                raise ValueError('向量长度或片段标识异常。')
            keys[pos] = did, page, start, cid.encode()
            blobs.append(vec)
            pos += 1
        block = b''.join(blobs)
        matrix = np.frombuffer(block, dtype='<f4').reshape(-1, dim)
        norms = np.einsum('ij,ij->i', matrix, matrix, dtype=np.float64)
        if not np.isfinite(norms).all() or (norms <= 1e-24).any():
            raise ValueError('索引含零向量或非有限值，请先补向量。')
        # Same tolerance as processing.cosine_scores. If even one row needs
        # correction, preserve its original per-batch normalisation path.
        if (np.abs(norms - 1) > 1e-5).any():
            unit_norms = False
        stream.write(block)
        digest.update(block)
        if progress:
            progress(stream.tell(), 2 * info['size'])
    if pos != count:
        raise ValueError('向量清单已变化，请重新构建。')
    _check(cancel)
    ties = np.lexsort((keys['id'], keys['start'], keys['page'], keys['doc'])).astype('<i8', copy=False)
    for array in (keys, ties):
        _check(cancel)
        stream.write(array)
        digest.update(array)
    info['digest'] = digest.hexdigest()
    info['unitNorms'] = unit_norms
    stream.seek(0)
    stream.write(_header(info['name'], info['size'], digest.digest()))
    stream.flush()
    os.fsync(stream.fileno())


def _publish(conn, root, layout, space_id, cancel, progress):
    folder = _directory(root)
    folder.mkdir(exist_ok=True)
    name = _prefix(space_id) + secrets.token_hex(16) + '.skv'
    target = folder / name
    staging = folder / (name + '.partial')
    info = dict(layout, format=1, deltaVersion=1, space=space_id, name=name, uuid=_library_uuid(conn),
                database=_identity(root), token=_generation(conn, space_id)[0])
    if target.exists() or target.is_symlink():
        raise FileExistsError('索引文件名已占用，请重试。')
    owned = None
    try:
        with staging.open('xb') as stream:
            owned = staging
            _write_matrix(conn, stream, info, cancel, progress)
        # Windows finalises file timestamps when the last writer closes.
        info['mtime'] = staging.stat().st_mtime_ns
        with staging.open('rb') as stream:
            callback = (lambda done, total: progress(total + done, 2 * total)) if progress else None
            _verify(stream, info, cancel, force=True, progress=callback)
        _check(cancel)
        conn.rollback()  # release the build snapshot before checking for intervening writes
        with conn:
            conn.execute('BEGIN IMMEDIATE')
            current = _generation(conn, space_id)
            if (not current or current[0] != info['token'] or _identity(root) != info['database']
                    or _library_uuid(conn) != info['uuid']):
                raise ValueError('生成期间向量或资料库已改变，未发布快速索引。')
            _check(cancel)
            staging.replace(target)
            owned = target
            conn.execute('DELETE FROM vector_index_delta WHERE space_id=?', (space_id,))
            conn.execute('UPDATE vector_index_generation SET manifest_json=? WHERE space_id=?',
                         (json.dumps(info, separators=(',', ':')), space_id))
        owned = None
        return discard_indexes(root, space_id=space_id, keep=name)
    finally:
        if owned is not None:
            with suppress(OSError):
                owned.unlink(missing_ok=True)


def maintain_index(library, action='status', *, space_id=None, cancel_event=None, progress=None):
    """Operate on one space. Only explicit build and remove actions write."""
    if action not in ('status', 'estimate', 'build', 'verify', 'remove'):
        raise ValueError('未知快速索引维护操作。')
    if space_id is not None and (not isinstance(space_id, str) or not space_id.strip()):
        raise ValueError('向量空间标识无效。')
    _check(cancel_event)
    root = Path(library).resolve(strict=True)
    database = root / db.LIB_DB_NAME
    if not database.is_file() or is_reparse(database):
        raise ValueError('无法确认资料库数据库。')
    writing = action in ('build', 'remove')
    gate = library_lock if writing else access
    mode = 'rw' if writing else 'ro'
    result = dict(action=action, backend='numpy_mmap', state='empty', ready=False, spaceId=space_id,
                  dimension=0, units=0, indexBytes=0, requiredBytes=0, freeBytes=0, verified=False,
                  reason='当前没有可用的分块向量。', pendingCleanup=0, deltaUnits=0)
    with gate(root, control=lambda: _check(cancel_event) or True), closing(
            sqlite3.connect(database.as_uri() + '?mode=' + mode, uri=True)) as conn:
        if not _supported(conn):
            return result | dict(state='unsupported', reason='当前资料库结构不支持快速索引。')
        if writing:
            validate_schema(conn, allow_pending=False)
            conn.execute('PRAGMA foreign_keys=ON')
        if space_id is None:
            row = conn.execute('SELECT index_space_id FROM library_ingestion_defaults WHERE singleton=1').fetchone()
            if not row or not row[0]:
                return result
            space_id = result['spaceId'] = row[0]
        if action == 'remove':
            _directory(root)
            with conn:
                conn.execute('DELETE FROM vector_index_generation WHERE space_id=?', (space_id,))
            result['pendingCleanup'] = discard_indexes(root, space_id=space_id)
        if action in ('estimate', 'build'):
            edition_scope.read_scope(conn)
            if writing:
                _directory(root)
                if not conn.execute('SELECT 1 FROM text_chunk_sets WHERE space_id=? LIMIT 1', (space_id,)).fetchone():
                    return result
                with conn:
                    conn.execute('INSERT OR IGNORE INTO vector_index_generation(space_id, token) '
                                 'VALUES(?, lower(hex(randomblob(16))))', (space_id,))
            conn.execute('BEGIN')
            if cancel_event is not None:
                conn.set_progress_handler(cancel_event.is_set, 10000)
            try:
                layout = _layout(conn, space_id)
            except sqlite3.OperationalError:
                _check(cancel_event)
                raise
            finally:
                conn.set_progress_handler(None, 0)
            if not layout:
                return result
            plan = capacity.plan_space((root, '快速索引', layout['size']))
            result.update(dimension=layout['dimension'], units=layout['units'],
                          freeBytes=plan[0]['free_bytes'], requiredBytes=plan[0]['required_bytes'])
            if writing:
                capacity.require_space(plan)
                result['pendingCleanup'] = _publish(conn, root, layout, space_id, cancel_event, progress)
                result['verified'] = True
        state, reason, info = _manifest(conn, root, space_id)
        if info:
            result['indexBytes'] = info['size']
            result['deltaUnits'] = len(info.get('changes', ()))
            if action != 'estimate':
                result.update(dimension=info['dimension'], units=info['units'])
        if action == 'verify' and state == 'ready':
            from .vector_search import VectorSearchError
            try:
                with (_directory(root) / info['name']).open('rb') as stream:
                    _verify(stream, info, cancel_event, force=True, progress=progress)
                _check(cancel_event)
                state, reason, current = _manifest(conn, root, space_id)
                if current != info:
                    state, reason = 'stale', '核验期间索引已改变，请重新检查。'
                result['verified'] = state == 'ready'
            except VectorSearchError:
                raise
            except (ValueError, OSError):
                state, reason = 'corrupt', '快速索引校验失败，请重建。'
        return result | dict(state=state, reason=reason, ready=state == 'ready')


def _delta_candidates(conn, info, query_vector, allowed, cancel):
    """Re-read changed source keys and the *current* vectors in the same snapshot.

    Keys alone never prove a vector is unchanged. Changed rows are always
    removed from the base matrix, including deleted and newly inactive rows.
    """
    import numpy as np
    from .vector_search import _chunk_order_source, _scores
    if not info['changes']:
        return []
    fields = ('SELECT v.vec, v.dim, cs.document_id, coalesce(p0.page_no,2147483647), '
              'coalesce(s0.page_start,2147483647), c.id ')
    where = ("WHERE v.space_id=? AND c.state='active' AND "
             "v.chunk_id IN (SELECT value FROM json_each(?))")
    args = [info['space'], json.dumps(info['changes'])]
    if allowed is not None:
        where += ' AND cs.document_id IN (SELECT value FROM json_each(?))'
        args.append(json.dumps(allowed))
    rows = conn.execute(fields + _chunk_order_source(conn, scoped=False) + where, args)
    blobs, keys = [], []
    for vec, dim, did, page, start, cid in rows:
        _check(cancel)
        if dim != info['dimension'] or len(vec) != dim * 4:
            raise ValueError('增量向量维度不一致。')
        blobs.append(vec)
        keys.append((did, page, start, cid))
    if not keys:
        return []
    matrix = np.frombuffer(b''.join(blobs), dtype='<f4').reshape(-1, info['dimension'])
    scores = _scores(matrix, query_vector)
    return sorted((-float(score), *key) for score, key in zip(scores, keys, strict=True))


def _ordered_positions(values, cancel=None):
    """Stable descending positions for scores already arranged in source order.

    Partition establishes only the cutoff. It does not decide which equally
    scored records belong in the prefix. Keep the source order on both sides
    of this boundary, including when every score is identical.
    """
    import numpy as np
    _check(cancel)
    if len(values) <= _ORDER_PREFIX:
        return iter(np.argsort(-values, kind='stable'))
    pivot = len(values) - _ORDER_PREFIX
    cutoff = np.partition(values, pivot)[pivot]
    above = np.flatnonzero(values > cutoff)
    tied = np.flatnonzero(values == cutoff)[:_ORDER_PREFIX - len(above)]
    first = np.concatenate((above[np.argsort(-values[above], kind='stable')], tied))
    _check(cancel)

    def ordered():
        yield from first
        # Only a request for more candidates (e.g. stale or heavily overlapping
        # hits) pays to order the tail. Do not reopen or rescore the matrix.
        _check(cancel)
        remaining = np.ones(len(values), dtype=bool)
        remaining[first] = False
        rest = np.flatnonzero(remaining)
        tail = rest[np.argsort(-values[rest], kind='stable')]
        _check(cancel)
        yield from tail

    return ordered()


def _score_file(stream, info, query_vector, allowed, cancel, *, exact=False):
    """Both modes score every selected row, independently of previous queries.

    Exact mode checks norms on the original float32 rows and orders the whole
    set. Fast mode can use the verified unit-norm invariant and a lazy tail.
    """
    import numpy as np
    from .vector_search import _scores, SCAN_BATCH_SIZE
    count, dim = info['units'], info['dimension']
    stream.seek(_HEADER.size + count * dim * 4)
    keys = np.fromfile(stream, _key_dtype(info['width']), count)
    ties = np.fromfile(stream, '<i8', count)
    if len(keys) != count or len(ties) != count:
        raise ValueError('快速索引文件不完整。')
    subset = None
    if allowed is not None or info['changes']:
        mask = np.isin(keys['doc'], allowed) if allowed is not None else np.ones(count, dtype=bool)
        if info['changes']:
            mask &= ~np.isin(keys['id'], [cid.encode() for cid in info['changes']])
        subset = np.flatnonzero(mask)
        ties = ties[mask[ties]]
        if not len(ties):
            # The entire requested scope may be in the SQLite delta.
            return 0, iter(())
    _check(cancel)
    direct = not exact and info.get('unitNorms') is True
    # Do not widen raw float32 dot products. Keep full precision for any
    # corrections performed by the reference cosine implementation.
    dtype = np.float32 if direct and np.asarray(query_vector).dtype == np.float32 else np.float64
    scores = np.empty(count, dtype=dtype)
    matrix = np.memmap(stream, dtype='<f4', mode='r', offset=_HEADER.size, shape=(count, dim))
    try:
        for start in range(0, len(ties), SCAN_BATCH_SIZE):
            _check(cancel)
            batch = slice(start, start + SCAN_BATCH_SIZE)
            positions = batch if subset is None else subset[batch]
            if subset is not None and positions[-1] - positions[0] == len(positions) - 1:
                positions = slice(positions[0], positions[-1] + 1)
            if direct:
                scores[positions] = matrix[positions] @ query_vector
            else:
                scores[positions] = _scores(matrix[positions], query_vector)
    finally:
        # Never leave a mapping in the candidate iterator or the traceback of
        # a cancelled query. Windows must be able to replace/remove the file.
        del matrix
    _check(cancel)
    values = scores[ties]
    del scores
    if not np.isfinite(values).all():
        raise ValueError('非有限的向量分数。')
    order = iter(np.argsort(-values, kind='stable')) if exact else _ordered_positions(values, cancel)
    _check(cancel)

    def candidates():
        for pos in order:
            _check(cancel)
            did, page, start, cid = keys[ties[pos]]
            yield (-float(values[pos]), int(did), int(page), int(start), cid.decode())

    return len(values), candidates()


def ranked_candidates(conn, prepared, query_vector, cancel_event=None, *, exact=False):
    """Return freshly scored candidates across the active scope or a SQLite fallback reason."""
    from .vector_search import VectorSearchError

    def fallback(reason):
        return dict(backend='sqlite', fallbackReason=reason, scannedUnits=0), None

    _check(cancel_event)
    if prepared.index_kind != 'chunk':
        return fallback('旧页级向量使用精确扫描。')
    if any(prepared.filters.get(key) for key in ('timeFrom', 'timeTo', 'confirmedOnly')):
        return fallback('页面年代筛选需要逐段核对全部来源页。')
    try:
        path = next(row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main')
        if not path or Path(path).name != db.LIB_DB_NAME:
            return fallback('无法确认快速索引所属资料库。')
        root = Path(path).parent
        state, reason, info = _manifest(conn, root, prepared.space_id)
        if state != 'ready':
            return fallback(reason)
        if info['uuid'] != prepared.library_uuid or info['dimension'] != prepared.dimension:
            return fallback('快速索引的资料库或维度不匹配。')
        with (_directory(root) / info['name']).open('rb') as stream:
            _verify(stream, info, cancel_event)
            count, candidates = _score_file(stream, info, query_vector, prepared.allowed_doc_ids, cancel_event,
                                            exact=exact)
        changed = _delta_candidates(conn, info, query_vector, prepared.allowed_doc_ids, cancel_event)
        current = _generation(conn, info['space'])
        if not current or current[0] != info['currentToken']:
            return fallback('读取期间向量空间发生变化。')
        return (dict(backend='numpy_mmap', fallbackReason=None, scannedUnits=count + len(changed),
                     deltaUnits=len(info['changes'])), heapq.merge(candidates, changed))
    except VectorSearchError:
        raise
    except (ImportError, OSError, ValueError, IndexError, OverflowError, MemoryError, sqlite3.Error):
        _check(cancel_event)
        return fallback('快速索引不可用或校验失败，请检查并重建。')
