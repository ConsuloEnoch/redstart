"""An explicit unknown resubmission creates one scoped, durable new attempt."""
import copy
from contextlib import closing
import json
import threading
import uuid

import pytest

from src.db import LIB_DB_NAME,connect,init_library
from src.model_access import cloud_protocols as protocols
from src.model_access import business as configs,services
from src.model_access.contracts import ModelError
from src.model_access.parser_jobs import file_digest
from test_cloud_protocols import server,pdf,service,business


@pytest.fixture
def library(tmp_path,monkeypatch):
    monkeypatch.setenv('SK_RUNTIME_DIR',str(tmp_path/'runtime'))
    monkeypatch.setenv('NATIVE_TOKEN','synthetic-native-token')
    monkeypatch.setenv('NO_PROXY','127.0.0.1,localhost')
    root=tmp_path/'library';conn,_=init_library(root);conn.close();return root


def snapshot(model,settings,scope=None):
    config=configs.default_ingestion_config();config['parser'].update(model_id=model['id'],page_range=scope)
    return {'config':config,'services':{'parser':copy.deepcopy(model)},'effective':{'parser':copy.deepcopy(settings)}}


def job(root,value,hashes,*,parent=None):
    params={'model_business':value,'source_hashes':hashes}
    if parent is not None:params['resume_of']=parent
    with closing(connect(root/LIB_DB_NAME)) as conn,conn:
        return conn.execute("INSERT INTO jobs(kind,status,params) VALUES('ingest','partial',?)",(json.dumps(params),)).lastrowid


def recovery(root,parent_snapshot,source,parent,*,explicit=True):
    policy={'resubmit_unknown':explicit,'attempt_id':uuid.uuid4().hex,'parent_job_id':parent}
    value=copy.deepcopy(parent_snapshot);value['recovery_policy']=policy
    child=job(root,value,[file_digest(source)],parent=parent)
    settings=copy.deepcopy(value['effective']['parser']);settings['_recovery_policy']=policy
    return child,policy,settings


def unknown(root,source,model,settings,parent,pages):
    parser=protocols.create_parser(model,settings,root,job_id=parent)
    try:
        row=parser.store.ensure(source=source,source_hash=file_digest(source),service=model,revision=parser.revision,
            pages=pages,recipe=parser.recipe,job_id=parent,part={'page_sizes':[[200,100] for _ in pages]})
        parser.store.begin_submission(row['id'])
        return parser.store.update(row['id'],state='unknown',error='synthetic original ambiguous creation')
    finally:parser.close()


def test_explicit_unknown_new_attempt_preserves_audit_and_success_cache(library,tmp_path):
    source=pdf(tmp_path/'source.pdf',4)
    with server() as state:
        model=service(state,'mineru');settings=business()['parser'];value=snapshot(model,settings)
        parent=job(library,value,[file_digest(source)])
        old=unknown(library,source,model,settings,parent,[1,2])
        parser=protocols.create_parser(model,settings,library,job_id=parent);parser.configure_file(source,[3,4])
        try:assert parser.ocr_file_page(source,3).text=='Physical 3'
        finally:parser.close()
        child,policy,retry=recovery(library,value,source,parent)
        for _ in range(2):
            parser=protocols.create_parser(model,retry,library,job_id=child);parser.configure_file(source,[1,2,3,4])
            try:
                assert parser.ocr_file_page(source,1).text=='Physical 1'
                assert parser.ocr_file_page(source,4).text=='Physical 4'
                assert parser.store.get(old['id'])==old
            finally:parser.close()
        assert len(state['batches'])==2  # Prior success plus exactly one new inference.
        with closing(connect(library/LIB_DB_NAME)) as conn:
            rows=conn.execute('SELECT state,remote_json FROM parse_requests WHERE job_id=?',(child,)).fetchall()
            assert len(rows)==1 and rows[0]['state']=='done'
            assert json.loads(rows[0]['remote_json'])['recovery_attempt_id']==policy['attempt_id']


def test_partial_explicit_retry_uploads_only_selected_original_pages(library,tmp_path):
    source=pdf(tmp_path/'partial.pdf',6)
    with server() as state:
        model=service(state,'mineru');settings=business(pages=4)['parser'];settings['page_range']='2-5'
        value=snapshot(model,settings,'2-5');parent=job(library,value,[file_digest(source)])
        old=unknown(library,source,model,settings,parent,[2,3,4,5])
        child,policy,retry=recovery(library,value,source,parent)
        parser=protocols.create_parser(model,retry,library,job_id=child);parser.configure_file(source,[3])
        try:
            assert parser.ocr_file_page(source,3).text=='Physical 3'
            assert parser.store.get(old['id'])==old
        finally:parser.close()
        assert [row['values'] for row in state['batches'].values()]==[['Physical 3']]


def test_default_recovery_does_not_repost_unknown_or_erase_first_error(library,tmp_path):
    source=pdf(tmp_path/'safe.pdf',1)
    with server() as state:
        model=service(state,'mineru');settings=business()['parser'];value=snapshot(model,settings)
        parent=job(library,value,[file_digest(source)])
        old=unknown(library,source,model,settings,parent,[1])
        child,policy,retry=recovery(library,value,source,parent,explicit=False)
        parser=protocols.create_parser(model,retry,library,job_id=child);parser.configure_file(source,[1])
        try:
            with pytest.raises(ModelError,match='batch_id'):parser.ocr_file_page(source,1)
            assert parser.store.get(old['id'])['error']==old['error']
        finally:parser.close()
        assert not state['calls']


def test_same_attempt_unknown_again_is_not_reposted_but_new_explicit_action_can_retry(library,tmp_path,monkeypatch):
    source=pdf(tmp_path/'twice.pdf',1)
    with server() as state:
        model=service(state,'mineru');settings=business()['parser'];value=snapshot(model,settings)
        parent=job(library,value,[file_digest(source)]);old=unknown(library,source,model,settings,parent,[1])
        child,policy,retry=recovery(library,value,source,parent)
        original=protocols.send_request;lost=True
        def request(method,url,**kwargs):
            nonlocal lost
            response=original(method,url,**kwargs)
            if method=='POST' and lost:lost=False;response.close();raise protocols.requests.ReadTimeout('synthetic lost response')
            return response
        monkeypatch.setattr(protocols,'send_request',request)
        for _ in range(2):
            parser=protocols.create_parser(model,retry,library,job_id=child);parser.configure_file(source,[1])
            try:
                with pytest.raises(ModelError):parser.ocr_file_page(source,1)
            finally:parser.close()
        assert len(state['batches'])==1
        follow=copy.deepcopy(value);follow['recovery_policy']=policy
        next_job,next_policy,next_retry=recovery(library,follow,source,child)
        parser=protocols.create_parser(model,next_retry,library,job_id=next_job);parser.configure_file(source,[1])
        try:assert parser.ocr_file_page(source,1).text=='Physical 1'
        finally:parser.close()
        assert len(state['batches'])==2


def test_default_resume_prefers_new_known_id_over_preserved_unknown(library,tmp_path,monkeypatch):
    source=pdf(tmp_path/'known.pdf',1)
    with server() as state:
        model=service(state,'mineru');settings=business()['parser'];value=snapshot(model,settings)
        parent=job(library,value,[file_digest(source)]);old=unknown(library,source,model,settings,parent,[1])
        child,policy,retry=recovery(library,value,source,parent)
        original=protocols.send_request;lost=True
        def request(method,url,**kwargs):
            nonlocal lost
            if method=='PUT' and lost:lost=False;raise protocols.requests.ReadTimeout('synthetic before signed PUT')
            return original(method,url,**kwargs)
        monkeypatch.setattr(protocols,'send_request',request)
        parser=protocols.create_parser(model,retry,library,job_id=child);parser.configure_file(source,[1])
        try:
            with pytest.raises(ModelError):parser.ocr_file_page(source,1)
        finally:parser.close()
        parser=protocols.create_parser(model,settings,library);parser.configure_file(source,[1])
        try:
            assert parser.ocr_file_page(source,1).text=='Physical 1'
            assert parser.store.get(old['id'])==old
        finally:parser.close()
        assert len(state['batches'])==1


@pytest.mark.parametrize('bad',['source','pages','binding'])
def test_explicit_policy_rejects_scope_or_acceptance_mismatch_before_requests(library,tmp_path,bad):
    source=pdf(tmp_path/'scope.pdf',3)
    with server() as state:
        model=service(state,'mineru');settings=business()['parser'];value=snapshot(model,settings,'2')
        parent=job(library,value,['not-the-source'] if bad=='source' else [file_digest(source)])
        child,policy,retry=recovery(library,value,source,parent)
        if bad=='binding':retry['_recovery_policy']['attempt_id']=uuid.uuid4().hex
        retry['page_range']=None
        parser=protocols.create_parser(model,retry,library,job_id=child);parser.configure_file(source,[1] if bad=='pages' else [2])
        try:
            with pytest.raises(ModelError):parser.ocr_file_page(source,1 if bad=='pages' else 2)
        finally:parser.close()
        assert not state['calls']
