"""The unit tier's OCR models are verified before any test loads them (sp-xt1txh)."""

import hashlib
import importlib.util
from pathlib import Path

import requests


def _load():
    spec = importlib.util.spec_from_file_location(
        "ocr_model", Path(__file__).resolve().parent.parent / "deploy/ocr_model.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_truncated_model_is_named_with_its_checksums(tmp_path):
    whole = b"onnx model bytes" * 100
    path = tmp_path / "m.onnx"
    path.write_bytes(whole[:40])
    expected = hashlib.sha256(whole).hexdigest()

    message = _load().check_model(path, expected)

    assert message == (
        f"OCR model {path} is corrupt: 40 bytes, "
        f"sha256 {hashlib.sha256(whole[:40]).hexdigest()}, "
        f"expected {expected}; delete it and rerun"
    )


def test_a_matching_model_passes(tmp_path):
    path = tmp_path / "m.onnx"
    path.write_bytes(b"onnx model bytes")

    assert _load().check_model(path, hashlib.sha256(b"onnx model bytes").hexdigest()) is None


def test_a_missing_model_is_named(tmp_path):
    path = tmp_path / "m.onnx"

    assert _load().check_model(path, "0" * 64) == f"OCR model {path} is missing"


def test_the_english_rec_model_is_resolved_from_the_locked_wheel():
    from mtg_collector.services.ocr import OCR_PARAMS

    resolved = [(str(path), sha) for path, _url, sha in _load().model_files(OCR_PARAMS)]

    assert len(resolved) == 3
    assert any(
        path.endswith("rapidocr/models/en_PP-OCRv4_rec_infer.onnx")
        and sha == "e8770c967605983d1570cdf5352041dfb68fa0c21664f49f47b155abd3e0e318"
        for path, sha in resolved
    )


def _main_with_download(module, monkeypatch, path, download):
    sha = hashlib.sha256(b"the whole model").hexdigest()
    monkeypatch.setattr(module, "model_files", lambda params: [(path, "https://x/m.onnx", sha)])
    monkeypatch.setattr(module.DownloadFile, "run", download)
    return module.main()


def test_a_download_cut_short_fails_the_setup_step(tmp_path, monkeypatch, capsys):
    path = tmp_path / "m.onnx"

    rc = _main_with_download(
        _load(), monkeypatch, path, lambda request: path.write_bytes(b"the wh")
    )

    assert rc == 1
    assert f"OCR model {path} is corrupt: 6 bytes" in capsys.readouterr().err


def test_a_download_that_breaks_mid_stream_names_the_partial_file(tmp_path, monkeypatch, capsys):
    path = tmp_path / "m.onnx"

    def download(request):
        path.write_bytes(b"the wh")
        raise requests.exceptions.ChunkedEncodingError("connection broken")

    rc = _main_with_download(_load(), monkeypatch, path, download)

    err = capsys.readouterr().err
    assert rc == 1
    assert "https://x/m.onnx" in err
    assert f"OCR model {path} is corrupt: 6 bytes" in err


def test_a_failed_download_fails_the_setup_step_naming_the_url(tmp_path, monkeypatch, capsys):
    module = _load()

    def download(request):
        raise module.DownloadFileException(f"Failed to download {request.file_url}")

    rc = _main_with_download(module, monkeypatch, tmp_path / "m.onnx", download)

    assert rc == 1
    assert "https://x/m.onnx" in capsys.readouterr().err
