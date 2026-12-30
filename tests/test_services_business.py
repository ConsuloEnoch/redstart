"""Single-model settings and library recipes; no actual provider is called."""
import copy
import json
import sqlite3
from pathlib import Path

import pytest

from src import processing
from src.config import save_config
from src.db import init_library
from src.model_access import business, services
from src.model_access.contracts import ModelError
from src.model_access.profiles import save_profile


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("SK_MODEL_PYTHON", str(tmp_path / "python.exe"))
    monkeypatch.setenv("PADDLE_PDX_CACHE_HOME", str(tmp_path / "paddle"))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "fastembed"))


def model(reference="service", kind="ocr", provider="custom", **extra):
    return {"schema_version": 3, "id": reference, "name": "Synthetic model",
            "type": kind, "provider": provider,
            "model": "text-embedding-v4" if provider == "qwen" else "PaddleOCR-VL-1.6" if provider == "paddleocr" else "vlm" if provider == "mineru" else "synthetic",
            "base_url": "https://synthetic.invalid/v1", **extra}


def test_empty_services_and_presets_do_not_create_a_default_model():
    assert services.list_services() == []
    assert services.service_errors() == []
    preset = services.service_presets()
    assert {p["provider"] for p in preset} == {
        "paddleocr", "mineru", "qwen", "qwen-ocr", "custom", "智谱开放平台", "硅基流动",
        "阿里云百炼", "百度智能云", "DeepSeek 官方", "Mistral AI", "Novita AI", "TextIn",
        "LlamaCloud", "Google Gemini", "DeepInfra", "火山方舟", "Voyage AI", "Cohere",
        "OpenAI", "Jina AI", "Google", "自建兼容服务",
    }
    assert len({p["id"] for p in preset}) == len(preset)
    assert not any(key in p for p in preset for key in ("key_ref", "key_env", "api_key", "test"))
    for row in preset:
        if not row["model"]:
            continue
        template = {k:row[k] for k in ("name", "provider", "model", "type", "base_url", "protocol", "region")}
        if not template["base_url"]:
            template["base_url"] = "https://synthetic.invalid/v1"
        if row["protocol"] == "textin-ocr":
            template["workspace_id"] = "mock-app"
        validated = services.validate_service(template)
        assert services.service_capabilities(validated) == row["capabilities"]
    assert services.list_services() == []
    assert not any(p["region"] == "ap-southeast-1" and p["model"].endswith("-flash") for p in preset if p["provider"] == "qwen")
    assert next(p for p in preset if p["model"] == "qwen3.7-text-embedding")["capabilities"]["max_input_tokens"] == 128000


@pytest.mark.parametrize("kind,protocol", [
    ("llm", "glm-ocr"), ("ocr", "voyage-embed"), ("embedding", "cohere-multimodal"),
    ("embedding", "cohere-rerank"), ("rerank", "openai-compatible"), ("multimodal_embedding", "dashscope"),
])
def test_preset_protocols_require_their_role(kind, protocol):
    with pytest.raises(ModelError, match="类型与业务|类型不匹配"):
        services.validate_service(model(kind=kind, protocol=protocol))


def test_saved_credentials_cannot_follow_a_preset_to_another_origin_or_protocol(monkeypatch):
    original = services.save_service(model(kind="embedding", key_env="SYNTHETIC_FIRST"))
    edited = services.save_service(original | {"base_url":"https://SYNTHETIC.invalid:443/another"})
    for change in ({"base_url":"https://other.invalid/v1"}, {"base_url":"https://synthetic.invalid:8443"},
                   {"protocol":"cohere-embed", "model":"embed-v5.0-fast"}):
        with pytest.raises(ModelError, match="新密钥"):
            services.save_service(edited | change)
        assert services.get_service(edited["id"])["key_env"] == "SYNTHETIC_FIRST"
    replacement = edited | {"base_url":"https://other.invalid/v1"}
    monkeypatch.setattr(processing, "store_secret", lambda key: "new-ref")
    updated = services.save_service(replacement, "synthetic-only")
    assert services.get_service(updated["id"])["key_ref"] == "new-ref"
    cleared = services.save_service(updated | {"base_url":original["base_url"]}, clear_key=True)
    assert not cleared["credential_present"]


def test_secret_reference_is_private_blank_keeps_and_clear_does_not_delete_vault(monkeypatch):
    calls = []
    monkeypatch.setattr(processing, "store_secret", lambda key: calls.append(key) or "protected-reference")
    public = services.save_service(model(), "SYNTHETIC-SECRET")
    assert public["credential_present"] and public["key_set"]
    assert "key_ref" not in public and "key_env" not in public
    assert "SYNTHETIC-SECRET" not in json.dumps(public)
    file = Path(public["source_path"])
    assert "SYNTHETIC-SECRET" not in file.read_text("utf-8")
    private = services.get_service(public["id"])
    assert private["key_ref"] == "protected-reference"
    changed = services.save_service(public | {"name": "Renamed"}, "", expected_revision=public["file_revision"])
    assert services.get_service(public["id"])["key_ref"] == "protected-reference"
    services.save_service(changed, clear_key=True, expected_revision=changed["file_revision"])
    assert "key_ref" not in services.get_service(public["id"])
    assert private["key_ref"] == "protected-reference"
    assert calls == ["SYNTHETIC-SECRET"]
    with pytest.raises(ModelError, match="同时"):
        services.save_service(model(), "another", clear_key=True)


def test_comment_revision_guard_archive_and_immutable_type():
    saved = services.save_service(model())
    file = Path(saved["source_path"])
    file.write_text("# User comment\n" + file.read_text("utf-8"), encoding="utf-8")
    with pytest.raises(ModelError, match="外部修改"):
        services.save_service(saved, expected_revision=saved["file_revision"])
    fresh = services.public_service(services.get_service(saved["id"]))
    services.save_service(fresh | {"name": "Edited"}, expected_revision=fresh["file_revision"])
    assert "# User comment" in file.read_text("utf-8")
    with pytest.raises(ModelError, match="类型不可修改"):
        services.save_service(fresh | {"type": "embedding"})
    assert services.archive_service(saved["id"]) == {"id": saved["id"], "archived": True}
    assert services.list_services() == []
    assert services.get_service(saved["id"], include_archived=True)["archived"]
    with pytest.raises(ModelError, match="归档"):
        services.get_service(saved["id"])


def test_qwen_workspace_region_and_model_dimensions():
    value = model("qwen", "embedding", "qwen", workspace_id="workspace-unit", base_url="")
    saved = services.save_service(value)
    assert saved["base_url"] == "https://workspace-unit.cn-beijing.maas.aliyuncs.com/api/v1"
    assert saved["capabilities"]["supported_dimensions"] == [2048, 1536, 1024, 768, 512, 256, 128, 64]
    with pytest.raises(ModelError, match="新加坡"):
        services.validate_service(value | {"region": "ap-southeast-1", "model": "qwen3.7-text-embedding-flash"})
    with pytest.raises(ModelError):
        services.validate_service(value | {"protocol": "arbitrary-import"})


def test_legacy_pair_splits_stably_keeps_original_and_local_stays_paused(tmp_path):
    old = save_profile({"id": "old-pair", "name": "Legacy", "vectorize": False,
                        "vision": {"adapter": "cloud-vision", "model": "vision",
                                   "base_url": "https://synthetic.invalid/v1", "key_ref": "old-reference"},
                        "embedding": {"adapter": "fastembed", "model": "BAAI/bge-small-zh-v1.5",
                                      "python": str(tmp_path / "python.exe"), "cache_dir": str(tmp_path / "cache"),
                                      "dim": 512, "max_tokens": 512}})
    from src.model_access.profiles import public_file_metadata
    source = Path(public_file_metadata(old)["source_path"])
    original = source.read_bytes()
    first = services.list_services()
    assert len(first) == 2
    assert source.read_bytes() == original
    ocr = services.get_service(services.legacy_service_id("old-pair", "vision"))
    vector = services.get_service(services.legacy_service_id("old-pair", "embedding"))
    assert ocr["key_ref"] == "old-reference" and ocr["enabled"]
    assert not vector["enabled"] and services.public_service(vector)["paused"]
    # Removing derived metadata in an editor cannot make archived local settings executable.
    services.save_service({key: value for key, value in services.public_service(vector).items() if key != "legacy"} |
                          {"enabled": True, "base_url": "https://synthetic.invalid/v1"})
    assert not services.get_service(vector["id"])["enabled"]
    assert {s["id"] for s in services.list_services()} == {s["id"] for s in first}
    assert source.read_bytes() == original


def test_custom_test_metadata_calibrates_dimensions_without_changing_revision():
    saved = services.save_service(model("custom-vector", "embedding"))
    assert saved["capabilities"]["supported_dimensions"] == []
    updated = services.record_test_result(saved["id"], {"success": True, "actual_dim": 3,
                                                        "message": "SYNTHETIC-SENSITIVE-RAW-BODY"},
                                          expected_revision=saved["revision"])
    assert updated["revision"] == saved["revision"]
    assert updated["file_revision"] != saved["file_revision"]
    assert updated["capabilities"]["supported_dimensions"] == [3]
    assert "SYNTHETIC-SENSITIVE-RAW-BODY" not in json.dumps(updated)
    changed = services.save_service(updated | {"model": "different"})
    assert changed["capabilities"]["supported_dimensions"] == []
    with pytest.raises(ModelError, match="测试期间"):
        services.record_test_result(saved["id"], {"success": True}, expected_revision=saved["revision"])


def test_bad_service_does_not_block_new_settings_and_import_keeps_comments(tmp_path):
    services.list_services()
    (services.services_dir() / "bad.toml").write_text("[broken", encoding="utf-8")
    saved = services.save_service(model())
    assert len(services.list_services()) == 1 and services.service_errors()
    external = tmp_path / "import.toml"
    external.write_text('''# External explanation
schema_version=3
id="imported"
name="Imported"
type="ocr"
provider="custom"
model="synthetic"
base_url="https://synthetic.invalid/v1"
''', encoding="utf-8")
    original = external.read_bytes()
    imported = services.import_service(external)["services"][0]
    assert "# External explanation" in Path(imported["source_path"]).read_text("utf-8")
    assert external.read_bytes() == original


def test_business_defaults_and_pure_text_do_not_require_a_model():
    default = business.default_ingestion_config()
    assert default["parser"]["model_id"] is None and not default["embedding"]["enabled"]
    assert business.resolve_ingestion_config(default, needs_parser=False)["services"] == {}
    with pytest.raises(ModelError, match="选择解析模型"):
        business.resolve_ingestion_config(default)
    with pytest.raises(ModelError, match="不支持字段"):
        business.validate_ingestion_config({"parser": {"api_key": "never-in-business"}})


def test_effective_parser_omits_unsupported_defaults_and_validates_explicit_force():
    service = services.save_service(model("paddle", "ocr", "paddleocr"))
    config = {"parser": {"model_id": service["id"]}}
    resolved = business.resolve_ingestion_config(config)
    assert set(resolved["services"]) == {"parser"}
    effective = resolved["effective"]["parser"]
    assert "language" not in effective and "enable_table" not in effective and "ocr_mode" not in effective
    assert effective["request_chunking"]["pages_per_chunk"] == 20
    assert resolved["services"]["parser"]["revision"] == service["revision"]
    with pytest.raises(ModelError, match="OCR 模式"):
        business.resolve_ingestion_config({"parser": {"model_id": service["id"], "ocr_mode": "force"}})
    with pytest.raises(ModelError, match="页数限制"):
        business.resolve_ingestion_config({"parser": {"model_id": service["id"],
            "request_chunking": {"mode": "custom", "pages_per_chunk": 1000}}} |
            {"parser": {"model_id": services.save_service(model("miner", "ocr", "mineru"))["id"],
             "request_chunking": {"mode": "custom", "pages_per_chunk": 201}}})


def test_business_dim_infers_only_missing_value_and_snapshots_do_not_mutate():
    saved = services.save_service(model("vector", "embedding"))
    services.record_test_result(saved["id"], {"success": True, "actual_dim": 3})
    value = {"parser": {"enabled": False}, "embedding": {"enabled": True, "model_id": saved["id"]}}
    resolved = business.resolve_ingestion_config(value, needs_parser=False)
    assert resolved["config"]["embedding"]["dimension"] == 3
    assert resolved["effective"]["embedding"]["text_type"] == "document"
    assert resolved["effective"]["embedding"]["text_chunking"] == {"mode": "auto", "size": 124, "overlap": 15}
    snapshot = copy.deepcopy(resolved["services"]["embedding"])
    services.save_service(services.public_service(services.get_service(saved["id"])) | {"name": "Renamed"})
    assert snapshot["name"] == "Synthetic model"
    with pytest.raises(ModelError, match="向量维度"):
        business.resolve_ingestion_config({"embedding": value["embedding"] | {"dimension": 1024}}, needs_parser=False)
    with pytest.raises(ModelError, match="已变化"):
        business.resolve_ingestion_config(value, needs_parser=False,
                                          expected_revisions={saved["id"]: "stale"})


def test_library_defaults_and_accepted_job_share_transaction_and_off_retains_index(tmp_path):
    conn, _ = init_library(tmp_path / "library")
    try:
        job = conn.execute("INSERT INTO jobs(kind) VALUES('ingest')").lastrowid
        config = {"embedding": {"enabled": True, "model_id": "chosen", "dimension": 1024}}
        business.save_library_defaults(conn, config, accepted_job_id=job, index_space_id="space-one")
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
        assert business.load_library_defaults(conn)["index_space_id"] is None
        with conn:
            job = conn.execute("INSERT INTO jobs(kind) VALUES('ingest')").lastrowid
            business.save_library_defaults(conn, config, accepted_job_id=job, index_space_id="space-one")
        with conn:
            business.save_library_defaults(conn, {"embedding": {"enabled": False, "model_id": "another"}}, accepted_job_id=job)
        current = business.load_library_defaults(conn)
        assert current["index_space_id"] == "space-one"
        assert current["index_config"]["model_id"] == "chosen"
        assert current["config"]["embedding"]["model_id"] == "another"
    finally:conn.close()


def test_old_library_defaults_read_legacy_reference_without_creating_a_default(tmp_path):
    saved = save_profile({"id": "legacy", "name": "Legacy", "vision": {
        "adapter": "cloud-vision", "model": "synthetic", "base_url": "https://synthetic.invalid/v1"}})
    folder = tmp_path / "old-library"
    folder.mkdir()
    save_config(folder, {"processing": {"profile": saved["id"]}})
    conn = sqlite3.connect(folder / "library.sqlite3")
    try:
        loaded = business.load_library_defaults(conn)
        assert loaded["config"]["parser"]["model_id"] == services.legacy_service_id(saved["id"], "vision")
        assert loaded["index_space_id"] is None
    finally:conn.close()
