"""No live DNS, credential store, adapter lookup or supplier traffic in this suite."""
from contextlib import closing
from unittest.mock import Mock
import json
import socket
import ssl
import struct

import pytest
import requests

from src.model_access import bailian_direct as direct
from src.model_access import services
from src.model_access.cloud_transport import CloudTransport
from src.model_access.contracts import ModelError
from src.chunk_index import space_id


HOST = "synthetic.cn-beijing.maas.aliyuncs.com"
URL = f"https://{HOST}/api/v1"
SERVICE = dict(type="embedding", protocol="dashscope", provider="qwen", model="qwen3.7-text-embedding",
               id="synthetic", name="synthetic", base_url=URL, enabled=True)


@pytest.mark.parametrize("url", [
    "http://"+HOST, "https://127.0.0.1", "https://"+HOST+".invalid", URL+"?", URL+"#",
    "https://"+HOST+".", "https://"+HOST+":8443", "https://user:password@"+HOST,
    "https://"+HOST+"/path\\name", "https://"+HOST+"/a b", "https://-invalid.cn-beijing.maas.aliyuncs.com",
    "https://"+HOST+"@other.invalid", "https://@"+HOST,
])
def test_invalid_direct_targets_rejected_before_dns(url, monkeypatch):
    monkeypatch.setattr(direct, "_physical_interface", lambda: pytest.fail("interface lookup"))
    with pytest.raises(ModelError):
        direct.check_direct(url)
    with pytest.raises(ModelError):
        services.validate_service(SERVICE | dict(bailian_direct=True, base_url=url))


def test_route_changes_connection_revision_but_keeps_vector_space(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path))
    original = services.save_service(SERVICE)
    default = services.save_service(SERVICE | dict(bailian_direct=False))
    assert default["revision"] == original["revision"]
    switched = services.save_service(SERVICE | dict(bailian_direct=True))
    assert switched["revision"] != default["revision"]
    assert services.get_service("synthetic")["bailian_direct"] is True
    assert space_id(switched, 1024, {}) == space_id(default, 1024, {})
    again = services.save_service(SERVICE | dict(bailian_direct=False))
    assert again["revision"] == original["revision"]
    assert not services.get_service("synthetic").get("bailian_direct")
    with pytest.raises(ModelError):
        services.validate_service(SERVICE | dict(protocol="openai-compatible", bailian_direct=True))
    with pytest.raises(ModelError):
        services.validate_service(SERVICE | dict(bailian_direct="false"))


def test_private_dns_and_untrusted_data_are_not_used(monkeypatch):
    responses = [
        {"Status":0,"Answer":[{"type":1, "data":"198.18.0.1"},{"type":1, "data":"127.0.0.1"}]},
        {"Status":0,"Answer":[{"type":1, "data":"223.5.5.5","TTL":37},{"type":1,"data":"192.168.1.1"}]},
    ]
    def get(self, url, **kwargs):
        assert url == "https://223.5.5.5/resolve" and not self.trust_env
        assert kwargs["params"] == {"name":HOST,"type":"A"}
        assert not kwargs["allow_redirects"] and kwargs["verify"] is True
        assert not self.auth and "Authorization" not in self.headers
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(responses.pop(0)).encode()
        response._content_consumed = True
        return response
    monkeypatch.setattr(requests.Session, "get", get)
    with pytest.raises(ModelError):
        direct._resolve(HOST)
    assert direct._resolve(HOST) == (["223.5.5.5"], 37)


@pytest.mark.parametrize("service", [
    SERVICE,
    SERVICE | dict(type="ocr", provider="qwen-ocr", protocol="dashscope-ocr", model="qwen3.5-ocr"),
])
def test_direct_transport_keeps_host_and_ca_and_never_falls_back(monkeypatch, service):
    seen = []
    def send(self, request, **kwargs):
        assert not kwargs["proxies"] and kwargs["verify"] == direct.ca_bundle()
        conn = self.get_connection_with_tls_context(request, verify=kwargs["verify"])
        assert isinstance(conn, direct._DirectPool)
        assert conn.ConnectionCls is direct.DirectConnection and conn.host == HOST
        assert conn.cert_reqs == "CERT_REQUIRED"
        seen.append(request.url)
        raise requests.ConnectionError("synthetic disconnection")
    monkeypatch.setattr(direct.DirectAdapter, "send", send)
    monkeypatch.setenv("HTTPS_PROXY","http://127.0.0.1:1")
    with closing(CloudTransport(services.validate_service(service | dict(bailian_direct=True)))) as client:
        with pytest.raises(requests.ConnectionError):
            client.request("POST", URL)
        with pytest.raises(ModelError):
            client.request("POST", "https://dashscope.aliyuncs.com/api/v1")
        with pytest.raises(ModelError):
            client.request("GET", URL, authenticated=False)
    assert seen == [URL]
    with requests.Session() as session:
        assert not isinstance(session.get_adapter(URL), direct.DirectAdapter)


def test_interface_option_and_tls_only_probe(monkeypatch):
    sock = Mock()
    monkeypatch.setattr(direct, "_route", lambda host: (123, ["223.5.5.5"]))
    monkeypatch.setattr(socket, "socket", lambda *args: sock)
    connection = direct.DirectConnection(HOST, port=443, timeout=5)
    assert connection._new_conn() is sock
    sock.setsockopt.assert_any_call(socket.IPPROTO_IP, getattr(socket, "IP_UNICAST_IF", 31), struct.pack("!I",123))
    sock.connect.assert_called_once_with(("223.5.5.5", 443))
    assert connection.host == HOST
    def connect(self):
        assert self.cert_reqs == ssl.CERT_REQUIRED
        self.is_verified = True
    monkeypatch.setattr(direct.DirectConnection,"connect",connect)
    monkeypatch.setattr(direct.DirectConnection,"request",lambda *_:pytest.fail("must not send HTTP"))
    assert direct.check_direct(URL)["ok"]
    monkeypatch.setattr(direct.DirectConnection, "connect", Mock(side_effect=ssl.SSLCertVerificationError("secret")))
    result = direct.check_direct(URL)
    assert not result["ok"] and "证书" in result["message"] and "secret" not in result["message"]


@pytest.mark.parametrize("failure", ["interface", "dns"])
def test_route_unavailable_is_inconclusive_and_halts_batches_until_explicit_recovery(tmp_path, monkeypatch, failure):
    from src import chunk_index, service_test
    from src.db import init_library
    from src.model_access.cloud_protocols import ProtocolHTTPError
    from src.vector_search import _classify_model_error
    from test_chunk_index import add_text

    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(direct, "_cache", {})
    monkeypatch.setattr(socket, "socket", lambda *_a, **_kw: pytest.fail("unexpected network"))
    route_attempts = []

    def interface():
        route_attempts.append("interface")
        if failure == "interface":
            raise ModelError("未找到可用的实体网卡。")
        return 1

    def unavailable(*_args, **_kwargs):
        raise requests.ConnectionError("secret")

    monkeypatch.setattr(direct, "_physical_interface", interface)
    monkeypatch.setattr(requests.Session, "get", unavailable)
    settings = services.save_service(SERVICE | {"bailian_direct": True, "model": "text-embedding-v4"})
    with pytest.raises(ProtocolHTTPError) as caught:
        service_test.test_service(settings)
    error = caught.value
    assert error.temporarily_unavailable and _classify_model_error(error).code == "network_error"
    assert ("实体网卡" if failure == "interface" else "DNS") in str(error) and "secret" not in str(error)
    assert error.public_result["inconclusive"] and not error.public_result.get("pending_recovery")
    assert services.get_service(settings["id"])["test"]["inconclusive"]
    assert len(route_attempts) == 1

    root = tmp_path / "library"
    init_library(root)[0].close()
    add_text(root, "abcd" * 31)
    recipe = {"dimension": 64, "text_chunking": {"mode": "custom", "size": 4, "overlap": 0}}
    with closing(chunk_index.ChunkEmbedder(settings, recipe)) as embedder:
        first = chunk_index.embed_missing(root, embedder)
        assert first["failed_chunks"] == 10 and first["embedded"] == 0
        assert len(route_attempts) == 2

        def recovered(adapter, request, **kwargs):
            texts = json.loads(request.body)["input"]["texts"]
            rows = [{"text_index": i, "embedding": [1.] * 64} for i in range(len(texts))]
            response = requests.Response()
            response.status_code = 200
            response._content = json.dumps({"output": {"embeddings": rows}}).encode()
            response._content_consumed = True
            return response

        monkeypatch.setattr(direct.DirectAdapter, "send", recovered)
        resumed = chunk_index.embed_missing(root, embedder)
        assert resumed["failed_chunks"] == 0 and resumed["embedded"] == 31
