"""Opt-in MinerU transport with fake routes and synthetic resources only."""
from contextlib import closing
import json
import ssl
from urllib.parse import urlsplit

import pytest
import requests

from src.model_access import bailian_direct as direct
from src.model_access import cloud_protocols as protocols
from src.model_access.cloud_transport import CloudTransport
from src.model_access.contracts import ModelError
from test_cloud_protocols import business, library, pdf, service, zip_result


ROOT = "https://mineru.net/api/v4"
CREATE = ROOT + "/file-urls/batch"
POLL = ROOT + "/extract-results/batch/one"
UPLOAD = "https://mineru.oss-cn-shanghai.aliyuncs.com/api-upload/extract/one?Signature=synthetic%2Btoken"
DOWNLOAD = "https://cdn-mineru.openxlab.org.cn/pdf/one.zip?test=synthetic"
MODEL = service({"url": "https://mineru.net"}, "mineru") | {"mineru_direct": True}


def response(data):
    value = requests.Response()
    value.status_code = 200
    value._content = data if isinstance(data, bytes) else json.dumps(data).encode()
    value._content_consumed = True
    return value


@pytest.fixture(autouse=True)
def isolated_route(monkeypatch):
    monkeypatch.setattr(direct, "_cache", {})
    monkeypatch.setattr(direct, "_physical_interface", lambda: pytest.fail("unexpected interface lookup"))
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", lambda *_a, **_kw: pytest.fail("unexpected request"))


@pytest.mark.parametrize("address", [
    "http://mineru.net/api/v4", "https://mineru.net:444/api/v4", "https://mineru.net.invalid",
    "https://mineru.net./api/v4", "https://api.mineru.net", "https://@mineru.net",
    "https://user:private@mineru.net/api/v4", "https://mineru.net/custom", ROOT + "?private",
    ROOT + "#private", "https://mineru.net\\@other.invalid", UPLOAD, DOWNLOAD,
])
def test_invalid_api_before_route_or_credentials(address):
    with pytest.raises(ModelError) as exc:
        direct.check_mineru_direct(address)
    assert "private" not in str(exc.value)
    with pytest.raises(ModelError):
        CloudTransport(MODEL | {"base_url": address})


@pytest.mark.parametrize("overrides", [
    {"type": "embedding"}, {"protocol": "openai-compatible"}, {"bailian_direct": True},
])
def test_mineru_flag_cannot_be_used_by_another_role(overrides):
    with pytest.raises(ModelError):
        CloudTransport(MODEL | overrides)


def test_probe_api_and_upload_tls_only(monkeypatch):
    checked = []

    def connect(conn):
        assert conn.cert_reqs == ssl.CERT_REQUIRED and conn.port == 443
        checked.append(conn.host)
        conn.is_verified = True

    monkeypatch.setattr(direct.DirectConnection, "connect", connect)
    monkeypatch.setattr(direct.DirectConnection, "request", lambda *_a, **_kw: pytest.fail("unexpected HTTP"))
    monkeypatch.setattr("src.processing.secret", lambda *_: pytest.fail("credential lookup"))
    assert direct.mineru_host("https://mineru.net:443") == "mineru.net"
    assert direct.check_mineru_direct(ROOT + "/")["ok"]
    assert checked == ["mineru.net", urlsplit(UPLOAD).hostname]

    def bad_cert(conn):
        if conn.host == "mineru.net":
            return connect(conn)
        raise ssl.SSLCertVerificationError("private")

    monkeypatch.setattr(direct.DirectConnection, "connect", bad_cert)
    failure = direct.check_mineru_direct(ROOT)
    assert not failure["ok"] and "上传" in failure["message"] and "证书" in failure["message"]
    assert "private" not in failure["message"]


@pytest.mark.parametrize("method,url,auth", [
    ("GET", POLL, False), ("GET", DOWNLOAD, True), ("PUT", UPLOAD, True),
    ("GET", UPLOAD, False), ("PUT", DOWNLOAD, False), ("POST", UPLOAD, False),
    ("PUT", UPLOAD.replace("https:", "http:"), False),
    ("PUT", UPLOAD.replace("mineru.", "another."), False),
    ("PUT", UPLOAD.replace(".com/", ".com:8443/"), False),
    ("PUT", UPLOAD.replace(".com/", ".com.invalid/"), False),
    ("PUT", UPLOAD.replace("https://", "https://private@"), False),
    ("GET", DOWNLOAD + "#private", False), ("GET", "https://127.0.0.1/result", False),
    ("POST", CREATE.replace("mineru.net", "dashscope.aliyuncs.com"), True),
    ("POST", CREATE + "?private", True),
])
def test_no_fallback_or_signed_url_in_error(method, url, auth):
    with closing(CloudTransport(MODEL)) as client, pytest.raises(ModelError) as exc:
        client.request(method, url, authenticated=auth)
    assert all(value not in str(exc.value) for value in ("private", "Signature", "synthetic", url))


def test_full_mineru_direct_flow_preserves_signatures_and_separates_api_credentials(library, tmp_path, monkeypatch):
    calls = []
    pools = {}

    def send(adapter, request, **kwargs):
        pool = adapter.get_connection_with_tls_context(request, verify=kwargs["verify"])
        assert isinstance(pool, direct._DirectPool) and pool.ConnectionCls is direct.DirectConnection
        assert pool.host == urlsplit(request.url).hostname
        assert not kwargs["proxies"] and kwargs["verify"] == direct.ca_bundle()
        assert request.headers.get("Authorization") == ("Bearer synthetic-native-token" if request.url in {CREATE, POLL} else None)
        assert "Cookie" not in request.headers and "Proxy-Authorization" not in request.headers
        calls.append((request.method, request.url))
        pools[request.url] = pool
        if request.url == CREATE:
            return response({"data": {"batch_id": "one", "file_urls": [UPLOAD]}})
        if request.url == UPLOAD:
            assert request.body.read().startswith(b"%PDF")
            return response(b"")
        if request.url == POLL:
            return response({"data": {"extract_result": [{"state": "done", "full_zip_url": DOWNLOAD}]}})
        assert request.url == DOWNLOAD
        return response(zip_result(["synthetic OCR"]))

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    monkeypatch.setattr(direct.DirectAdapter, "send", send)
    source = pdf(tmp_path / "synthetic.pdf", 1)
    with closing(protocols.create_parser(MODEL, business(1), library)) as parser:
        assert parser.ocr_file_page(source, 1).text == "synthetic OCR"
    assert calls == [("POST", CREATE), ("PUT", UPLOAD), ("GET", POLL), ("GET", DOWNLOAD)]
    assert pools[CREATE] is pools[POLL] and len(set(pools.values())) == 3


@pytest.mark.parametrize("accepted", [False, True])
def test_resume_on_direct_route_checks_original_batch_before_upload(library, tmp_path, monkeypatch, accepted):
    calls = []
    pages = ["first", "second", "third"]
    source = pdf(tmp_path / "synthetic.pdf", len(pages))

    def normal(adapter, request, **kwargs):
        calls.append(request.url)
        if request.url == CREATE:
            return response({"data": {"batch_id": "one", "file_urls": [UPLOAD]}})
        assert request.url == UPLOAD
        raise requests.exceptions.SSLError("synthetic loss")

    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", normal)
    with closing(protocols.create_parser(MODEL | {"mineru_direct": False}, business(3), library)) as parser:
        with pytest.raises(protocols.ProtocolHTTPError, match="上传原件分片"):
            parser.ocr_file_page(source, 1)
    assert calls == [CREATE, UPLOAD]

    def recover(adapter, request, **kwargs):
        calls.append(request.url)
        if request.url == POLL:
            state = "done" if accepted or calls.count(UPLOAD) == 2 else "waiting-file"
            return response({"data": {"extract_result": [{"state": state, "full_zip_url": DOWNLOAD}]}})
        if request.url == UPLOAD:
            assert not accepted and request.body.read().startswith(b"%PDF")
            return response(b"")
        assert request.url == DOWNLOAD
        return response(zip_result(pages))

    monkeypatch.setattr(direct.DirectAdapter, "send", recover)
    with closing(protocols.create_parser(MODEL, business(3), library)) as parser:
        assert [parser.ocr_file_page(source, i).text for i in range(1, 4)] == pages
    assert calls == [CREATE, UPLOAD, POLL] + ([] if accepted else [UPLOAD, POLL]) + [DOWNLOAD]


def test_resource_failure_invalidates_its_own_route_only(library, monkeypatch):
    host = urlsplit(UPLOAD).hostname
    direct._cache.update({"mineru.net": (), host: ()})

    def reject(adapter, request, **kwargs):
        assert not {"authorization", "cookie", "proxy-authorization"}.intersection(k.lower() for k in request.headers)
        raise requests.exceptions.SSLError(UPLOAD)

    monkeypatch.setattr(direct.DirectAdapter, "send", reject)
    with closing(protocols.CloudHTTP(MODEL)) as client, pytest.raises(protocols.ProtocolHTTPError) as exc:
        client.request("PUT", UPLOAD, auth=False, phase="upload", creation=True,
                       headers={"Authorization": "private", "COOKIE": "private", "Proxy-Authorization": "private"})
    assert exc.value.uncertain and exc.value.network == "SSLError" and "上传原件分片" in str(exc.value)
    assert "Signature" not in str(exc.value) and "synthetic" not in str(exc.value)
    assert set(direct._cache) == {"mineru.net"}
