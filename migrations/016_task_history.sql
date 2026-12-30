-- Keep the durable job payload and all its dependants in place. The CLI
-- archives only completed entries, so undo never needs to allocate new IDs.
ALTER TABLE jobs ADD COLUMN archived_at TEXT;
CREATE INDEX jobs_history ON jobs(archived_at, id DESC) WHERE kind!='gui-submission';
CREATE INDEX jobs_receipts ON jobs(engine) WHERE kind='gui-submission';
CREATE INDEX jobs_unfinished ON jobs(status, id) WHERE status IN ('pending','running');
ALTER TABLE ingest_log ADD COLUMN job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL;
ALTER TABLE ingest_log ADD COLUMN page_no INTEGER;
CREATE INDEX ingest_log_by_job ON ingest_log(job_id, id DESC) WHERE job_id IS NOT NULL;
CREATE INDEX job_items_source ON job_items(job_id, file_id);

-- Polling must never open source manifests, OCR targets or full model snapshots.
-- Project only public labels and routing keys, once per params change.
CREATE TABLE job_history (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    task_id TEXT,
    submission_id TEXT,
    lineage_id INTEGER NOT NULL,
    dismissed INTEGER NOT NULL,
    summary TEXT NOT NULL
);
CREATE INDEX job_history_lineage ON job_history(lineage_id,job_id DESC);
CREATE INDEX job_history_task ON job_history(task_id) WHERE task_id IS NOT NULL;
CREATE INDEX job_history_submission ON job_history(submission_id,job_id DESC) WHERE submission_id IS NOT NULL;
CREATE INDEX job_history_attention ON job_history(job_id DESC)
    WHERE dismissed=0 AND status IN ('pending','running','failed','partial')
    AND kind IN ('ingest','reocr','embed','attach');

CREATE VIEW job_projection AS
SELECT id AS job_id, kind, status,
       p->>'$.task_id' AS task_id, p->>'$.submission_id' AS submission_id,
       coalesce(CASE WHEN json_type(p,'$.task_progress.lineage_id')='integer'
                      AND p->>'$.task_progress.lineage_id'>0 THEN p->>'$.task_progress.lineage_id' END,
                CASE WHEN json_type(p,'$.resume_of')='integer'
                      AND p->>'$.resume_of'>0 AND p->>'$.resume_of'<id THEN p->>'$.resume_of' END,
                id) AS lineage_id,
       coalesce(p->>'$.task_progress.dismissed',0) AS dismissed,
       json_object(
           'task_id',p->>'$.task_id', 'logical_task_id',p->>'$.logical_task_id',
           'submission_id',p->>'$.submission_id',
           'task_progress',json_object('intent',p->>'$.task_progress.intent',
                                      'split_children',coalesce(json_array_length(p,'$.task_progress.split_children'),0)),
           'titles',(SELECT json_group_array(substr(value,1,500)) FROM json_each(p,'$.titles')
                     WHERE type='text' AND key<3),
           'doc_ids',CASE WHEN json_type(p,'$.doc_ids')='array' AND json_array_length(p,'$.doc_ids')>0
                          THEN p->'$.doc_ids'
                          WHEN json_type(p,'$.doc_id')='integer' THEN json_array(p->>'$.doc_id')
                          ELSE (SELECT json_group_array(DISTINCT value->>'$.document_id')
                                FROM json_each(p,'$.file_progress') WHERE type='object' AND value->>'$.document_id' IS NOT NULL) END,
           'file_count',coalesce(json_array_length(p,'$.file_progress'),json_array_length(p,'$.source_hashes'),0),
           'model_business',CASE WHEN json_type(p,'$.model_business')='object'
                THEN json_object('services',(SELECT json_group_object(key,json_object(
                    'model',value->>'$.model','base_url',value->>'$.base_url'))
                    FROM json_each(p,'$.model_business.services') WHERE type='object')) END,
           'processing',CASE WHEN json_type(p,'$.processing')='object' THEN json_object(
                'vectorize',p->>'$.processing.vectorize',
                'vision',CASE WHEN json_type(p,'$.processing.vision')='object' THEN json_object(
                   'adapter',p->>'$.processing.vision.adapter','model',p->>'$.processing.vision.model',
                   'device',coalesce(p->>'$.processing.vision.device','remote')) END,
                'embedding',CASE WHEN json_type(p,'$.processing.embedding')='object' THEN json_object(
                   'adapter',p->>'$.processing.embedding.adapter','model',p->>'$.processing.embedding.model') END) END
       ) AS summary
FROM (SELECT id,kind,status,CASE WHEN json_valid(params) THEN params ELSE '{}' END AS p
      FROM jobs WHERE kind!='gui-submission');

INSERT INTO job_history SELECT * FROM job_projection;
-- Some early retries recorded only their immediate predecessor.
WITH RECURSIVE roots(id,root) AS (
    SELECT job_id,lineage_id FROM job_history h
    WHERE lineage_id>=job_id OR NOT EXISTS(SELECT 1 FROM job_history WHERE job_id=h.lineage_id)
    UNION ALL
    SELECT child.job_id, roots.root FROM roots JOIN job_history child ON child.lineage_id=roots.id
    WHERE child.job_id>roots.id
)
UPDATE job_history SET lineage_id=(SELECT root FROM roots WHERE roots.id=job_history.job_id)
WHERE lineage_id<job_id;

CREATE TRIGGER job_history_insert AFTER INSERT ON jobs WHEN NEW.kind!='gui-submission' BEGIN
    INSERT INTO job_history SELECT * FROM job_projection WHERE job_id=NEW.id;
    UPDATE job_history SET lineage_id=coalesce((SELECT parent.lineage_id FROM job_history parent
        WHERE parent.job_id=job_history.lineage_id),lineage_id) WHERE job_id=NEW.id AND lineage_id<job_id;
END;
CREATE TRIGGER job_history_params AFTER UPDATE OF params,kind ON jobs BEGIN
    DELETE FROM job_history WHERE job_id=NEW.id;
    INSERT INTO job_history SELECT * FROM job_projection WHERE job_id=NEW.id;
    UPDATE job_history SET lineage_id=coalesce((SELECT parent.lineage_id FROM job_history parent
        WHERE parent.job_id=job_history.lineage_id),lineage_id) WHERE job_id=NEW.id AND lineage_id<job_id;
END;
CREATE TRIGGER job_history_status AFTER UPDATE OF status ON jobs BEGIN
    UPDATE job_history SET status=NEW.status WHERE job_id=NEW.id;
END;
-- An archived successful descendant still suppresses its superseded ancestors.
CREATE VIEW pending_jobs AS
SELECT h.job_id,h.kind,h.status,h.task_id,h.submission_id,h.lineage_id,h.summary
FROM job_history h
WHERE h.dismissed=0 AND h.status IN ('pending','running','failed','partial')
  AND h.kind IN ('ingest','reocr','embed','attach')
  AND NOT EXISTS(SELECT 1 FROM job_history newer
      WHERE newer.lineage_id=h.lineage_id AND newer.job_id>h.job_id);
