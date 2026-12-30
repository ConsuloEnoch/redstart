"""Manage known local embedding recipes without changing future import choices."""
from __future__ import annotations

import json

from .chunk_index import space_id
from .model_access.business import load_library_defaults, save_library_defaults
from .model_access.contracts import ModelError
from .model_access.services import get_service, service_capabilities


def require_catalogue(conn):
    if not conn.execute("SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='vector_spaces'").fetchone():
        raise ModelError('使用细分索引或切换检索空间前，请先备份并升级资料库。')


def register_candidate(conn, space, config):
    """Register a build in its acceptance transaction. Never select it here."""
    require_catalogue(conn)
    conn.execute("""INSERT INTO vector_spaces(space_id,config_json) VALUES(?,?)
                    ON CONFLICT(space_id) DO UPDATE SET config_json=excluded.config_json""",
                 (space, json.dumps(config, ensure_ascii=False, sort_keys=True)))


def _describe(space, raw, current, counts):
    row = dict(spaceId=space, selected=space == current, available=False, reason='',
               modelId='', dimension=0, mode='', size=0, overlap=0, assisted=False, activeChunks=0)
    try:
        config = json.loads(raw)
        recipe = config['text_chunking']
        dim = config['dimension']
        row.update(modelId=config['model_id'], dimension=dim, mode=recipe['mode'], size=recipe['size'],
                   overlap=recipe['overlap'], assisted=bool(recipe.get('segmenter')),
                   activeChunks=counts.get((space, dim), 0))
        service = get_service(config['model_id'])
        if (service['type'] != 'embedding' or not service.get('enabled')
                or (service.get('legacy') or {}).get('paused')):
            raise ModelError('向量服务已停用、暂停或类型不匹配。')
        service['capabilities'] = service_capabilities(service)
        if space_id(service, dim, recipe, config.get('max_input_tokens')) != space:
            raise ModelError('向量服务或编码配置已改变，无法匹配旧索引。')
        if not row['activeChunks']:
            raise ModelError('采用版尚无已发布的向量块。')
        row['available'] = True
    except ModelError as exc:
        row['reason'] = str(exc)
    except (KeyError, TypeError, ValueError, AttributeError):
        row['reason'] = '保存的向量配置不完整，请重新建立索引。'
    return row


def list_spaces(conn):
    """Show published chunks in the adopted editions, excluding pending work."""
    require_catalogue(conn)
    current = load_library_defaults(conn)['index_space_id']
    counts = {(space, dim): count for space, dim, count in conn.execute("""
        SELECT cs.space_id, v.dim, count(*) FROM main.text_chunk_sets cs
        JOIN main.document_versions dv ON dv.id=cs.version_id AND dv.document_id=cs.document_id
        JOIN text_chunks c ON c.set_id=cs.id
        JOIN chunk_vectors v ON v.chunk_id=c.id AND v.space_id=cs.space_id
        WHERE dv.is_adopted=1 AND c.state='active' AND length(v.vec)=4*v.dim
        GROUP BY cs.space_id,v.dim
    """)}
    spaces = [_describe(space, raw, current, counts) for space, raw in conn.execute(
        'SELECT space_id,config_json FROM vector_spaces ORDER BY space_id')]
    return {'currentSpaceId': current, 'spaces': spaces}


def select_space(conn, space_id):
    """Switch only the retrieval recipe. Caller owns the write lock and commit."""
    if not isinstance(space_id, str) or not space_id.strip():
        raise ModelError('请选择可用的向量索引。')
    if not conn.in_transaction:
        conn.execute('BEGIN IMMEDIATE')
    result = list_spaces(conn)
    selected = next((row for row in result['spaces'] if row['spaceId'] == space_id), None)
    if selected is None:
        raise ModelError('该向量索引不属于当前资料库。')
    if not selected['available']:
        raise ModelError(selected['reason'])
    if result['currentSpaceId'] != space_id:
        if not conn.execute('SELECT 1 FROM library_ingestion_defaults WHERE singleton=1').fetchone():
            save_library_defaults(conn, load_library_defaults(conn)['config'])
        conn.execute("""UPDATE library_ingestion_defaults SET index_space_id=?,
                        index_config_json=(SELECT config_json FROM vector_spaces WHERE space_id=?),
                        updated_at=datetime('now') WHERE singleton=1""", (space_id, space_id))
        result['currentSpaceId'] = space_id
        for row in result['spaces']:
            row['selected'] = row is selected
    return result
