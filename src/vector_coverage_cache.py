"""Disposable local coverage statistics, keyed by committed document revisions.

The library is always a read-only snapshot here. Only the cache file in the
desktop runtime is writable. No connections, pages or vectors survive a step.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
import struct
import uuid

from . import runtime_paths
from .db import LIB_DB_NAME
from .maintenance_gate import is_reparse


_LOG = logging.getLogger(__name__)
_FORMAT = 1
_MAX_PROFILES = 32
_FIELDS = ('eligiblePages', 'pendingOcrPages', 'vectorUnits', 'coveredDocs',
           'coveredPages', 'partialPages', 'timeExcludedPages', 'timeExcludedDocs',
           'uncoveredDocs', 'editionOnlyDocs')
_COUNTERS = struct.Struct(f'<{len(_FIELDS)}Q?')
_UNITS = struct.Struct('<Q')
_TRIGGERS = {'coverage_document_insert'} | {
    f'coverage_{table}_{operation}'
    for table in ('pages', 'version', 'times', 'file', 'set', 'chunk', 'span', 'vector', 'page_vector')
    for operation in ('insert', 'update', 'delete')
}


def _digest(*items) -> bytes:
    return hashlib.sha256(json.dumps(items, separators=(',', ':')).encode()).digest()


def _checksum(profile, did, token, payload):
    return hashlib.sha256(profile + struct.pack('<q', did) + token + payload).digest()


@dataclass(frozen=True)
class Cache:
    path: Path
    profile: bytes
    units: bytes

    def connect(self, *, repair=False):
        for suffix in ('', '-journal', '-wal', '-shm'):
            file = self.path.with_name(self.path.name + suffix)
            if file.is_symlink() or (file.exists() and (
                    is_reparse(file) or not file.is_file() or file.stat().st_nlink != 1)):
                raise OSError('Unsafe coverage cache path')
        db = sqlite3.connect(self.path, timeout=0.15)
        try:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('''CREATE TABLE IF NOT EXISTS counts (
                profile BLOB NOT NULL, doc INTEGER NOT NULL, token BLOB NOT NULL,
                payload BLOB NOT NULL, digest BLOB NOT NULL,
                PRIMARY KEY(profile,doc)) WITHOUT ROWID''')
            db.execute('''CREATE TABLE IF NOT EXISTS profiles (
                profile BLOB PRIMARY KEY, updated INTEGER NOT NULL)''')
            return db
        except sqlite3.Error as exc:
            db.close()
            # Leave the damaged file recoverable. Never rotate a busy, read-only
            # or actively journaled database, and never touch the library here.
            if (repair and getattr(exc, 'sqlite_errorcode', None) in
                    (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT) and
                    not any(self.path.with_name(self.path.name + suffix).exists()
                            for suffix in ('-journal', '-wal', '-shm'))):
                self.path.rename(self.path.with_suffix('.invalid-' + uuid.uuid4().hex))
                return self.connect()
            raise

    def records(self, db, profile, revisions):
        size = _UNITS.size if profile == self.units else _COUNTERS.size
        for did, token, payload, digest in db.execute(
                'SELECT doc,token,payload,digest FROM counts WHERE profile=? ORDER BY doc', (profile,)):
            if (did in revisions and revisions[did] == token and isinstance(payload, bytes) and len(payload) == size
                    and digest == _checksum(profile, did, token, payload)):
                yield did, payload

    def save(self, profile, records):
        # A failed writer never compromises the checked result. Another process
        # may also publish an older snapshot: its token cannot match newer data.
        try:
            with closing(self.connect()) as db, db:
                db.executemany('INSERT OR REPLACE INTO counts VALUES (?,?,?,?,?)', (
                    (profile, did, token, payload, _checksum(profile, did, token, payload))
                    for did, token, payload in records
                ))
                db.execute('INSERT OR REPLACE INTO profiles VALUES (?,unixepoch())', (profile,))
                for (old,) in db.execute(
                        'SELECT profile FROM profiles ORDER BY updated DESC,rowid DESC LIMIT -1 OFFSET ?',
                        (_MAX_PROFILES,)).fetchall():
                    db.execute('DELETE FROM counts WHERE profile=?', (old,))
                    db.execute('DELETE FROM profiles WHERE profile=?', (old,))
        except (OSError, sqlite3.Error):
            _LOG.debug('Coverage cache unavailable for writing', exc_info=True)

    def save_documents(self, docs, revisions):
        self.save(self.profile, (
            (did, revisions[did], _COUNTERS.pack(
                *(doc[k] for k in _FIELDS), bool(doc['embedCandidateIds'])))
            for did, doc in docs.items()
        ))


def _cache(root, library_uuid, kind, space, filters):
    root = root.resolve()
    stat = (root / LIB_DB_NAME).stat()
    folder = runtime_paths.runtime_dir()
    for name in ('cache', 'vector-coverage'):
        folder = folder / name
        if folder.is_symlink() or folder.resolve().is_relative_to(root):
            raise OSError('Coverage cache is not isolated')
        folder.mkdir(mode=0o700, exist_ok=True)
        if is_reparse(folder):
            raise OSError('Unsafe coverage cache directory')
    identity = _digest(_FORMAT, library_uuid, stat.st_dev, stat.st_ino)
    # Bibliographic filters and explicit scopes only change membership, which
    # is resolved on every snapshot. Page time changes the counts themselves.
    key = (kind, space, filters['timeFrom'], filters['timeTo'], filters['confirmedOnly'])
    return Cache(folder / (identity.hex() + '.sqlite3'), _digest(*key), _digest(kind, space))


def _count_units(conn, kind, space, ids):
    """Unfiltered library-wide units differ from eligible/valid vector counts."""
    if kind == 'chunk':
        source = """SELECT dv.document_id, count(*) FROM main.document_versions dv
            CROSS JOIN main.text_chunk_sets cs ON cs.version_id=dv.id AND cs.document_id=dv.document_id
            CROSS JOIN text_chunks c ON c.set_id=cs.id
            CROSS JOIN chunk_vectors v ON v.chunk_id=c.id
            WHERE v.space_id=? AND c.state='active' AND dv.is_adopted=1
              AND dv.document_id IN (SELECT value FROM json_each(?))
            GROUP BY dv.document_id"""
    else:
        source = """SELECT p.document_id, count(*) FROM pages p
            CROSS JOIN page_vectors v ON v.page_id=p.id
            WHERE v.model=? AND p.document_id IN (SELECT value FROM json_each(?))
            GROUP BY p.document_id"""
    return dict(conn.execute(source, (space, json.dumps(ids))))


def update_units(conn, cache, revisions, kind, space, ids):
    if not ids:
        return 0
    counts = _count_units(conn, kind, space, ids)
    cache.save(cache.units, ((did, revisions[did], _UNITS.pack(counts.get(did, 0))) for did in ids))
    return sum(counts.values())


def prepare(conn, root, library_uuid, kind, space, filters, allowed, limit):
    """Return a partial aggregate and the exact remaining work for this snapshot."""
    if not library_uuid or not conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='vector_coverage_revision'").fetchone():
        return None
    triggers = {row[0] for row in conn.execute(
        "SELECT name FROM main.sqlite_master WHERE type='trigger' AND name GLOB 'coverage_*'")}
    if not _TRIGGERS.issubset(triggers):
        return None
    revisions = dict(conn.execute('''SELECT d.id,r.token FROM main.documents d
                                     LEFT JOIN main.vector_coverage_revision r ON r.document_id=d.id'''))
    if any(not isinstance(t, bytes) or len(t) != 16 for t in revisions.values()):
        return None
    pending = revisions.copy() if allowed is None else {i: revisions[i] for i in allowed if i in revisions}
    if allowed is not None and len(pending) != len(allowed):
        return None
    summary = dict.fromkeys(_FIELDS, 0)
    summary.update(totalDocs=0, libraryVectorUnits=0, embedCandidateIds=[], embedCandidatesTruncated=False)
    missing_units = set(revisions) if space else set()
    try:
        cache = _cache(root, library_uuid, kind, space, filters)
        with closing(cache.connect(repair=True)) as db:
            for did, payload in cache.records(db, cache.profile, pending):
                del pending[did]
                values = _COUNTERS.unpack(payload)
                summary['totalDocs'] += 1
                for k, v in zip(_FIELDS, values):
                    summary[k] += v
                if values[-1]:
                    if len(summary['embedCandidateIds']) < limit:
                        summary['embedCandidateIds'].append(did)
                    else:
                        summary['embedCandidatesTruncated'] = True
            if space:
                for did, payload in cache.records(db, cache.units, revisions):
                    summary['libraryVectorUnits'] += _UNITS.unpack(payload)[0]
                    missing_units.remove(did)
    except (OSError, sqlite3.Error):
        _LOG.debug('Coverage cache unavailable, falling back to live counts', exc_info=True)
        return None
    # Count units in the selected documents as each batch finishes. This
    # avoids a full vector join before the first progress notification.
    outside = missing_units.difference(pending)
    if outside:
        summary['libraryVectorUnits'] += update_units(conn, cache, revisions, kind, space, sorted(outside))
        missing_units.difference_update(outside)
    summary['partialCoverage'] = bool((summary['coveredPages'] or summary['partialPages'])
                                      and summary['uncoveredDocs'])
    return cache, pending, summary, missing_units
