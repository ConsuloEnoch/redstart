"""Shared TOML profiles; all state is synthetic and isolated from user libraries."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import tomllib

import pytest

from src import processing
from src.config import load_config, save_config
from src.model_access import profiles as storage


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("SK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("SK_MODEL_PYTHON", str(tmp_path / "environment" / "python.exe"))
    monkeypatch.setenv("PADDLE_PDX_CACHE_HOME", str(tmp_path / "paddle-cache"))
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "embed-cache"))


def ocr_config(reference="synthetic-ocr"):
    return {
        "schema_version": 2, "id": reference, "name": "合成 OCR 配置",
        "vectorize": False,
        "ocr": {"deployment": "local", "adapter": "openai-vision",
                "model": "synthetic-vision", "base_url": "http://127.0.0.1:9999/v1",
                "timeout": 5},
    }


def old_gui_config(tmp_path):
    """Exact shared role shape produced by the old setKind form."""
    common = {
        "timeout": 120, "device": "auto",
        "python": str(tmp_path / "environment" / "python.exe"),
        "cache_dir": str(tmp_path / "existing-model-cache"),
        "dim": 512, "max_tokens": 512, "chunk_pages": 50, "chunk_mb": 100,
        "render_dpi": 300, "batch_size": 16, "concurrency": 1,
    }
    return {
        "id": "legacy-gui", "name": "Previous GUI configuration",
        "workers": 2, "local_instances": 1, "vectorize": False,
        "vision": common | {
            "adapter": "cloud-vision", "model": "synthetic-vision",
            "base_url": "https://synthetic.invalid/v1", "key_env": "SYNTHETIC_VISION_KEY",
        },
        "embedding": common | {
            "adapter": "cloud-embed", "model": "synthetic-embed",
            "base_url": "https://synthetic.invalid/v1", "key_ref": "opaque-previous-reference",
        },
    }


def cloud_config(reference="synthetic-cloud"):
    p = ocr_config(reference)
    p["ocr"].update(deployment="cloud", base_url="https://synthetic.invalid/v1")
    return p


def test_empty_catalogue_never_creates_or_selects_local_or_arbitrary_cloud():
    assert storage.profiles() == []
    assert storage.profile_errors() == []
    assert not storage.profile_path("builtin-local").exists()
    with pytest.raises(processing.ModelError, match="未选择云端模型"):
        storage.resolve_profile()
    cloud = storage.save_profile(cloud_config())
    with pytest.raises(processing.ModelError, match="未选择云端模型"):
        storage.resolve_profile()
    assert storage.resolve_profile(cloud["id"])["vision"]["model"] == "synthetic-vision"


def test_existing_local_file_is_preserved_and_public_metadata_is_paused(tmp_path):
    folder = storage.models_dir()
    folder.mkdir()
    file = folder / "builtin-local.toml"
    original = f'''# Archived local configuration must remain untouched
schema_version=2
id="builtin-local"
name="Existing local"
[ocr]
adapter="ppocr"
model="ppocr"
python='{tmp_path / "environment" / "python.exe"}'
cache_dir='{tmp_path / "paddle-cache"}'
'''.encode("utf-8")
    file.write_bytes(original)
    local = storage.resolve_profile("builtin-local")
    public = processing.public_profile(local)
    assert public["paused"] and public["role_paused"]["vision"]
    assert file.read_bytes() == original
    # Derived pause/status metadata must not contaminate a later explicit save.
    stored = storage.save_profile(public)
    assert "paused" not in stored and "role_status_message" not in stored
    assert "# Archived local configuration" in file.read_text("utf-8")


def test_blank_secret_keeps_credentials_and_explicit_clear_removes_references():
    p = cloud_config("credentials")
    p["ocr"].update(key_ref="opaque-existing-reference", key_env="SYNTHETIC_KEY_ENV")
    saved = storage.save_profile(p)
    snapshot = copy.deepcopy(saved)
    blank = cloud_config("credentials")
    preserved = storage.save_profile(blank, {"vision": ""})
    assert preserved["vision"]["key_ref"] == "opaque-existing-reference"
    assert preserved["vision"]["key_env"] == "SYNTHETIC_KEY_ENV"
    cleared = storage.save_profile(preserved, {"vision": ""}, clear_keys=["ocr"])
    assert "key_ref" not in cleared["vision"] and "key_env" not in cleared["vision"]
    assert snapshot["vision"]["key_ref"] == "opaque-existing-reference"


def test_secret_replacement_uses_protected_store_and_clear_conflict_is_rejected(monkeypatch):
    calls = []
    def protected(value):
        calls.append(value)
        return "opaque-protected-replacement"
    monkeypatch.setattr(processing, "store_secret", protected)
    p = cloud_config("replace-credential")
    p["ocr"]["key_env"] = "OLD_ENV"
    saved = storage.save_profile(p, {"vision": "SYNTHETIC-NEW-KEY"})
    assert saved["vision"]["key_ref"] == "opaque-protected-replacement"
    assert "key_env" not in saved["vision"]
    assert calls == ["SYNTHETIC-NEW-KEY"]
    assert "SYNTHETIC-NEW-KEY" not in storage.profile_path(saved["id"]).read_text("utf-8")
    with pytest.raises(processing.ModelError, match="同时清除"):
        storage.save_profile(saved, {"vision": "SYNTHETIC-CONFLICT"}, clear_keys=["vision"])
    assert calls == ["SYNTHETIC-NEW-KEY"]


def test_invalid_profile_is_isolated_and_import_can_repair_its_original_path(tmp_path):
    storage.profiles()
    damaged = storage.models_dir() / "custom-malformed.toml"
    original = b'''schema_version=2
id="broken"
name="Broken"
[ocr]
adapter="openai-vision"
model="synthetic"
base_url="https://synthetic.invalid/v1"
api_key="SYNTHETIC-DO-NOT-EXPOSE"
'''
    damaged.write_bytes(original)
    good = storage.save_profile(cloud_config("good"))
    assert [p["id"] for p in storage.profiles()] == [good["id"]]
    errors = storage.profile_errors()
    assert errors[0]["id"] == "broken" and errors[0]["source_path"] == str(damaged.resolve())
    assert "SYNTHETIC-DO-NOT-EXPOSE" not in json.dumps(errors)
    with pytest.raises(processing.ModelError, match="所选模型配置不可用"):
        storage.resolve_profile("broken")
    assert damaged.read_bytes() == original
    source = tmp_path / "replacement.toml"
    source.write_text('''# Valid replacement, imported deliberately
schema_version=2
id="broken"
name="Repaired"
[ocr]
provider="synthetic-provider"
model="synthetic"
base_url="https://synthetic.invalid/v1"
''', encoding="utf-8")
    repaired = storage.import_profile(source)
    assert storage.public_file_metadata(repaired)["source_path"] == str(damaged.resolve())
    assert not storage.profile_path("broken").exists()
    assert damaged.with_name(damaged.name + ".bak").read_bytes() == original
    assert storage.profile_errors() == []


def test_unparseable_toml_and_duplicate_ids_do_not_block_unrelated_cloud_registration():
    storage.profiles()
    folder = storage.models_dir()
    malformed = folder / "malformed.toml"
    malformed.write_text("[ocr\nbroken", encoding="utf-8")
    text = '''schema_version=2
id="duplicate"
name="Duplicate"
[ocr]
provider="synthetic"
model="synthetic"
base_url="https://synthetic.invalid/v1"
'''
    (folder / "first.toml").write_text(text, encoding="utf-8")
    (folder / "second.toml").write_text(text, encoding="utf-8")
    storage.save_profile(cloud_config("unrelated"))
    assert [p["id"] for p in storage.profiles()] == ["unrelated"]
    duplicates = [item for item in storage.profile_errors() if item["id"] == "duplicate"]
    assert len({item["source_path"] for item in duplicates}) == 2
    with pytest.raises(processing.ModelError, match="重复"):
        storage.save_profile(cloud_config("duplicate"))
    assert malformed.read_text("utf-8") == "[ocr\nbroken"


def test_bad_legacy_entry_keeps_original_and_does_not_block_new_cloud(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    bad = old_gui_config(tmp_path)
    bad["vision"]["api_key"] = "SYNTHETIC-LEGACY-SECRET"
    legacy = root / "processing-profiles.v1.json"
    original = json.dumps([bad]).encode("utf-8")
    legacy.write_bytes(original)
    assert storage.profiles() == []
    assert "SYNTHETIC-LEGACY-SECRET" not in json.dumps(storage.profile_errors())
    assert legacy.read_bytes() == legacy.with_name(legacy.name + ".bak").read_bytes() == original
    storage.save_profile(cloud_config("new-cloud"))
    assert storage.resolve_profile("new-cloud")["id"] == "new-cloud"
    with pytest.raises(processing.ModelError, match="所选模型配置不可用"):
        storage.resolve_profile(bad["id"])


def test_legacy_gui_shared_role_shape_migrates_without_changing_original(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    old = old_gui_config(tmp_path)
    original = json.dumps([old], ensure_ascii=False, indent=2).encode("utf-8")
    legacy = root / "processing-profiles.v1.json"
    legacy.write_bytes(original)
    migrated = storage.resolve_profile(old["id"])
    assert migrated["schema_version"] == 2
    assert migrated["id"] == old["id"] and migrated["name"] == old["name"]
    assert migrated["workers"] == 2
    assert migrated["vision"]["adapter"] == "openai-vision"
    assert migrated["embedding"]["adapter"] == "openai-embed"
    assert migrated["vision"]["key_env"] == "SYNTHETIC_VISION_KEY"
    assert migrated["embedding"]["key_ref"] == "opaque-previous-reference"
    for field in ("dim", "max_tokens", "batch_size"):
        assert field not in migrated["vision"]
    for field in ("chunk_pages", "chunk_mb", "render_dpi"):
        assert field not in migrated["embedding"]
    assert migrated["vision"]["chunk_pages"] == 50
    assert migrated["vision"]["render_dpi"] == 300
    assert migrated["embedding"]["dim"] == 512
    assert migrated["embedding"]["max_tokens"] == 512
    assert migrated["embedding"]["batch_size"] == 16
    assert migrated["embedding"]["python"] == old["embedding"]["python"]
    assert legacy.read_bytes() == original
    assert legacy.with_name(legacy.name + ".bak").read_bytes() == original
    assert storage.resolve_profile(old["id"]) == migrated


def test_legacy_embedding_ocr_fields_are_removed_but_embedding_parameters_survive(tmp_path):
    old = old_gui_config(tmp_path)
    old["embedding"].update({
        "lang": "chinese_cht", "det_model_dir": str(tmp_path / "det"),
        "rec_model_dir": str(tmp_path / "rec"), "det_model_name": "ignored-det",
        "rec_model_name": "ignored-rec", "cpu_threads": 2, "det_limit_side_len": 960,
    })
    normalized = storage.normalize_profile(old)
    inert = {"lang", "det_model_dir", "rec_model_dir", "det_model_name", "rec_model_name",
             "cpu_threads", "det_limit_side_len", "chunk_pages", "chunk_mb", "render_dpi"}
    assert not inert.intersection(normalized["embedding"])
    assert normalized["embedding"]["model"] == "synthetic-embed"
    assert normalized["embedding"]["dim"] == 512


def test_legacy_compatibility_does_not_relax_schema_two_unknown_fields(tmp_path):
    with pytest.raises(processing.ModelError):
        storage.normalize_profile(old_gui_config(tmp_path) | {"schema_version": 2})
    bad = old_gui_config(tmp_path)
    bad["vision"]["unregistered_parameter"] = "unknown"
    with pytest.raises(processing.ModelError):
        storage.normalize_profile(bad)


@pytest.mark.parametrize("version", [1, 2])
def test_plaintext_secret_stays_rejected_during_legacy_compatibility(tmp_path, version):
    old = old_gui_config(tmp_path)
    # First remove only inert form fields so the failure necessarily concerns
    # the plaintext secret, rather than another v2 role mismatch.
    for field in ("dim", "max_tokens", "batch_size"):
        old["vision"].pop(field)
    for field in ("chunk_pages", "chunk_mb", "render_dpi"):
        old["embedding"].pop(field)
    old["schema_version"] = version
    old["vision"]["api_key"] = "SYNTHETIC-SECRET-MUST-STAY-OUT-OF-ERRORS"
    with pytest.raises(processing.ModelError) as caught:
        storage.normalize_profile(old)
    assert "SYNTHETIC-SECRET-MUST-STAY-OUT-OF-ERRORS" not in str(caught.value)


def test_toml_is_the_source_for_next_task_and_snapshot_is_detached():
    saved = storage.save_profile(ocr_config())
    metadata = storage.public_file_metadata(saved)
    file = Path(metadata["source_path"])
    assert file.parent == storage.models_dir()
    assert file.suffix == ".toml"
    assert "vision" not in tomllib.loads(file.read_text("utf-8"))
    assert "ocr" in tomllib.loads(file.read_text("utf-8"))
    snapshot = storage.snapshot_profile(saved)
    file.write_text(file.read_text("utf-8").replace("synthetic-vision", "replacement-model"), encoding="utf-8")
    assert storage.resolve_profile(saved["id"])["vision"]["model"] == "replacement-model"
    assert snapshot["vision"]["model"] == "synthetic-vision"
    assert storage.public_file_metadata(snapshot)["file_revision"] == metadata["file_revision"]
    assert storage.profile_metadata(saved["id"])["file_revision"] != metadata["file_revision"]


def test_save_preserves_comments_and_refuses_stale_revision(tmp_path):
    source = tmp_path / "input.toml"
    source.write_text('''# User explanation stays here
schema_version = 2
id = "commented"
name = "Before" # profile explanation

[ocr]
deployment = "local"
adapter = "openai-vision"
model = "synthetic-vision" # model explanation
base_url = "http://127.0.0.1:9999/v1"
timeout = 5
''', encoding="utf-8")
    p = storage.import_profile(source)
    metadata = storage.public_file_metadata(p)
    path = Path(metadata["source_path"])
    assert path != source
    changed = copy.deepcopy(p)
    changed["name"] = "After"
    saved = storage.save_profile(changed, expected_revision=metadata["file_revision"])
    current_revision = storage.public_file_metadata(saved)["file_revision"]
    contents = path.read_text("utf-8")
    assert "# User explanation stays here" in contents
    assert "# model explanation" in contents
    assert "# profile explanation" in contents
    assert path.with_name(path.name + ".bak").is_file()
    path.write_text(contents + "\n# User edited the file\n", encoding="utf-8")
    with pytest.raises(processing.ModelError, match="修改"):
        storage.save_profile(changed, expected_revision=current_revision)
    assert "# User edited the file" in path.read_text("utf-8")


def test_relative_paths_are_resolved_beside_config_and_import_keeps_meaning(tmp_path):
    folder = tmp_path / "external"
    folder.mkdir()
    source = folder / "native.toml"
    source.write_text('''# Existing local environment
schema_version = 2
id = "native"
name = "Local"
[runtime]
python = "../environment/python.exe"
cache_dir = "./weights"
device = "cpu"
[ocr]
deployment = "local"
adapter = "ppocr"
model = "ppocr"
[ocr.options]
text_detection_model_dir = "./det"
''', encoding="utf-8")
    p = storage.load_profile(source)
    assert Path(p["vision"]["python"]) == (folder / "../environment/python.exe").resolve()
    assert Path(p["vision"]["cache_dir"]) == (folder / "weights").resolve()
    imported = storage.import_profile(source)
    assert storage.resolve_profile(imported["id"])["vision"]["python"] == p["vision"]["python"]
    managed = Path(storage.public_file_metadata(imported)["source_path"])
    assert "# Existing local environment" in managed.read_text("utf-8")
    assert "det_model_dir" not in tomllib.loads(managed.read_text("utf-8"))["ocr"]
    # Changing just the native option must not conflict with a copied alias.
    managed.write_text(managed.read_text("utf-8").replace('det"', 'other-det"'), encoding="utf-8")
    assert storage.resolve_profile(imported["id"])["vision"]["det_model_dir"] == str(folder / "other-det")


def test_legacy_json_migrates_once_keeps_ids_credentials_and_registered_python(tmp_path, monkeypatch):
    root = tmp_path / "runtime"
    root.mkdir()
    old = {
        "id": "legacy/unsafe-id", "name": "Original", "vectorize": False,
        "vision": {"adapter": "ppocr", "model": "ppocr", "device": "cpu",
                   "python": str(tmp_path / "environment" / "python.exe"),
                   "cache_dir": str(tmp_path / "paddle-cache"), "offline": True},
    }
    old["vision"]["key_ref"] = "opaque-existing-reference"
    legacy = root / "processing-profiles.v1.json"
    legacy.write_text(json.dumps([old]), encoding="utf-8")
    values = storage.profiles()
    migrated = next(p for p in values if p["id"] == old["id"])
    assert migrated["vision"]["key_ref"] == "opaque-existing-reference"
    assert Path(storage.public_file_metadata(migrated)["source_path"]).parent == storage.models_dir()
    assert legacy.with_name(legacy.name + ".bak").read_bytes() == legacy.read_bytes()
    first_python = storage.resolve_profile(old["id"])["vision"]["python"]
    monkeypatch.setenv("SK_MODEL_PYTHON", str(tmp_path / "different" / "python.exe"))
    assert storage.resolve_profile(old["id"])["vision"]["python"] == first_python
    assert not storage.profile_path("builtin-local").exists()
    old["name"] = "Changed stale JSON"
    legacy.write_text(json.dumps([old]), encoding="utf-8")
    assert storage.resolve_profile(old["id"])["name"] == "Original"


def test_external_file_metadata_does_not_use_registered_same_id(tmp_path):
    saved = storage.save_profile(ocr_config("same-id"))
    external = tmp_path / "same-id.toml"
    external.write_text('''schema_version=2
id="same-id"
name="Different external source"
[ocr]
deployment="local"
adapter="openai-vision"
model="different-model"
base_url="http://127.0.0.1:9999/v1"
''', encoding="utf-8")
    current = storage.resolve_profile(config_file=external)
    assert storage.public_file_metadata(current)["source_path"] == str(external.resolve())
    assert storage.public_file_metadata(saved)["source_path"] != str(external.resolve())


def test_save_handwritten_profile_uses_its_managed_filename_and_preserves_comments():
    storage.profiles()
    file = storage.models_dir() / "custom-name.toml"
    file.write_text('''# Handwritten source remains authoritative
schema_version=2
id="handwritten"
name="Handwritten"
[ocr]
deployment="local"
adapter="openai-vision"
model="original-model" # Keep model note
base_url="http://127.0.0.1:9999/v1"
''', encoding="utf-8")
    p = storage.resolve_profile("handwritten")
    revision = storage.public_file_metadata(p)["file_revision"]
    p["vision"]["model"] = "changed-model"
    saved = storage.save_profile(p, expected_revision=revision)
    assert storage.public_file_metadata(saved)["source_path"] == str(file.resolve())
    assert "changed-model" in file.read_text("utf-8")
    assert "# Keep model note" in file.read_text("utf-8")
    assert "# Handwritten source remains authoritative" in file.read_text("utf-8")
    assert not storage.profile_path("handwritten").exists()
    assert sum(p["id"] == "handwritten" for p in storage.profiles()) == 1


def test_handwritten_profile_without_id_uses_stable_filename_id_and_saves():
    storage.profiles()
    file = storage.models_dir() / "without-id.toml"
    file.write_text('''# No explicit ID needed for a handwritten file
schema_version=2
name="Without ID"
[ocr]
deployment="local"
adapter="openai-vision"
model="synthetic"
base_url="http://127.0.0.1:9999/v1"
timeout=5
''', encoding="utf-8")
    assert storage.load_profile(file)["id"] == storage.load_profile(file)["id"] == "without-id"
    p = storage.resolve_profile("without-id")
    revision = storage.public_file_metadata(p)["file_revision"]
    p["vision"]["timeout"] = 7
    saved = storage.save_profile(p, expected_revision=revision)
    assert saved["id"] == storage.resolve_profile("without-id")["id"] == "without-id"
    assert tomllib.loads(file.read_text("utf-8"))["ocr"]["timeout"] == 7
    assert "# No explicit ID needed" in file.read_text("utf-8")


def test_external_same_id_save_and_import_only_update_managed_source(tmp_path):
    saved = storage.save_profile(ocr_config("canonical"))
    managed = storage.profile_path("canonical")
    external = tmp_path / "external-config.toml"
    external.write_text('''# External file must not be overwritten
schema_version=2
id="canonical"
name="External"
[ocr]
deployment="local"
adapter="openai-vision"
model="external-model"
base_url="http://127.0.0.1:9999/v1"
''', encoding="utf-8")
    original = external.read_bytes()
    p = storage.load_profile(external)
    current_revision = storage.public_file_metadata(saved)["file_revision"]
    written = storage.save_profile(p, expected_revision=current_revision)
    assert storage.public_file_metadata(written)["source_path"] == str(managed.resolve())
    assert external.read_bytes() == original
    assert storage.resolve_profile("canonical")["vision"]["model"] == "external-model"
    imported = storage.import_profile(external)
    assert storage.public_file_metadata(imported)["source_path"] == str(managed.resolve())
    assert external.read_bytes() == original
    assert "# External file must not be overwritten" in managed.read_text("utf-8")
    assert sum(p["id"] == "canonical" for p in storage.profiles()) == 1


def test_ocr_only_embedding_only_invalid_version_and_plaintext_secret():
    assert "embedding" not in storage.normalize_profile(ocr_config())
    vector = {"schema_version": 2, "id": "vector-only", "name": "Vector",
              "embedding": {"adapter": "openai-embed", "deployment": "local",
                            "model": "synthetic", "base_url": "http://127.0.0.1:9999/v1",
                            "dim": 3, "max_tokens": 64}}
    assert "vision" not in storage.save_profile(vector)
    with pytest.raises(processing.ModelError, match="schema_version"):
        storage.normalize_profile(ocr_config() | {"schema_version": 99})
    bad = ocr_config()
    bad["ocr"]["api_key"] = "must-never-be-written"
    with pytest.raises(processing.ModelError, match="明文|未知"):
        storage.save_profile(bad)


def test_bad_toml_does_not_replace_or_hide_original(tmp_path):
    source = tmp_path / "broken.toml"
    original = b"[ocr\ninvalid"
    source.write_bytes(original)
    with pytest.raises(processing.ModelError, match="TOML"):
        storage.import_profile(source)
    assert source.read_bytes() == original


def test_unedited_relative_literals_survive_gui_style_save():
    storage.profiles()
    path = storage.models_dir() / "relative.toml"
    path.write_text('''# Paths stay readable
schema_version=2
id="relative"
name="Before"
[runtime]
python="../environment/python.exe" # Existing environment
[ocr]
deployment="local"
adapter="ppocr"
model="ppocr"
[ocr.options]
text_detection_model_dir="./det" # Existing detector
''', encoding="utf-8")
    p = storage.resolve_profile("relative")
    revision = storage.public_file_metadata(p)["file_revision"]
    p["name"] = "After"
    storage.save_profile(p, expected_revision=revision)
    raw = tomllib.loads(path.read_text("utf-8"))
    assert raw["runtime"]["python"] == "../environment/python.exe"
    assert raw["ocr"]["options"]["text_detection_model_dir"] == "./det"
    assert "# Existing detector" in path.read_text("utf-8")


PROFILE_EXAMPLES = Path(__file__).resolve().parent / "fixtures" / "model-profiles"
PROFILE_EXAMPLE_NAMES = (
    "model-config-cloud.example.toml", "model-config-file-api.example.toml",
    "model-config-local-http.example.toml", "model-config-local.example.toml",
    "model-config-ollama.example.toml", "model-config-sentence-transformers.example.toml",
)


@pytest.mark.parametrize("sample", [PROFILE_EXAMPLES / name for name in PROFILE_EXAMPLE_NAMES], ids=lambda path: path.stem)
def test_documented_examples_parse_without_model_loading(sample):
    assert sample.is_file(), f"Missing legacy profile example: {sample.name}"
    p = storage.load_profile(sample)
    assert p["schema_version"] == 2
    assert p.get("vision") or p.get("embedding")


def test_library_nested_config_roundtrip_retains_comment(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('''# Library explanation
[custom.nested]
token = "unchanged" # Keep this comment
enabled = true
[processing]
profile = "before"
''', encoding="utf-8")
    cfg = load_config(tmp_path)
    cfg["processing"]["profile"] = "after"
    save_config(tmp_path, cfg)
    result = tomllib.loads(path.read_text("utf-8"))
    assert result["custom"]["nested"] == {"token": "unchanged", "enabled": True}
    assert "# Keep this comment" in path.read_text("utf-8")
    assert "# Library explanation" in path.read_text("utf-8")
    assert path.with_name("config.toml.bak").is_file()
