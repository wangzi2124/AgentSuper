from pathlib import Path

import utils.model_download as model_download
from cognition.embeddings import LocalEmbeddings


def test_model_cache_candidates_include_modelscope_safe_name(tmp_path):
    candidates = model_download.model_cache_candidates(
        "BAAI/bge-small-zh-v1.5", tmp_path
    )
    assert (tmp_path / "BAAI" / "bge-small-zh-v1___5") in candidates
    assert len(candidates) == len(set(candidates))


def test_download_model_reuses_safe_name_cache_without_network(tmp_path, monkeypatch):
    cache = tmp_path / "models"
    cached = cache / "BAAI" / "bge-small-zh-v1___5"
    cached.mkdir(parents=True)
    (cached / "config.json").write_text("{}", encoding="utf-8")
    (cached / ".agents-complete").touch()

    def fail(*args, **kwargs):
        raise AssertionError("download must not be attempted for a complete cache")

    monkeypatch.setattr(model_download, "_retry", fail)
    assert model_download.download_model("BAAI/bge-small-zh-v1.5", cache) == cached


def test_model_cache_candidates_include_hf_snapshot(tmp_path, monkeypatch):
    hf_root = tmp_path / "hf"
    snapshot = hf_root / "models--BAAI--bge-small-zh-v1.5" / "snapshots" / "abc123"
    snapshot.mkdir(parents=True)
    monkeypatch.setenv("HF_HUB_CACHE", str(hf_root))

    candidates = model_download.model_cache_candidates(
        "BAAI/bge-small-zh-v1.5", tmp_path / "models"
    )
    assert snapshot in candidates


def test_download_model_reuses_hf_snapshot_without_network(tmp_path, monkeypatch):
    hf_root = tmp_path / "hf"
    snapshot = hf_root / "models--BAAI--bge-small-zh-v1.5" / "snapshots" / "abc123"
    snapshot.mkdir(parents=True)
    (snapshot / "config.json").write_text("{}", encoding="utf-8")
    (snapshot / ".agents-complete").touch()
    monkeypatch.setenv("HF_HUB_CACHE", str(hf_root))

    def fail(*args, **kwargs):
        raise AssertionError("download must not be attempted for a cached snapshot")

    monkeypatch.setattr(model_download, "_retry", fail)
    assert model_download.download_model("BAAI/bge-small-zh-v1.5", tmp_path / "models") == snapshot


def test_embeddings_resolve_safe_name_cache(tmp_path):
    cache = tmp_path / "models"
    cached = cache / "BAAI" / "bge-small-zh-v1___5"
    cached.mkdir(parents=True)

    embeddings = LocalEmbeddings.__new__(LocalEmbeddings)
    embeddings.backend_dir = tmp_path
    embeddings.local_cache_dir = cache
    assert embeddings._resolve_local_model("BAAI/bge-small-zh-v1.5") == cached
