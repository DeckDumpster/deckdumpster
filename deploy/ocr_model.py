"""Fetch the RapidOCR models the app loads and verify them before tests run (sp-xt1txh).

rapidocr checks a model's SHA-256 only when the file already exists: a fresh
download that is cut short or garbled is loaded as it is and fails as
INVALID_PROTOBUF inside whichever test asked first. This runs as setup, so a bad
download stops the run and names the file.

The URLs and checksums come from the installed (locked) rapidocr wheel.
"""

import sys
from pathlib import Path

import requests
from rapidocr.inference_engine.base import FileInfo, InferSession
from rapidocr.main import DEFAULT_CFG_PATH
from rapidocr.utils.download_file import (
    DownloadFile,
    DownloadFileException,
    DownloadFileInput,
)
from rapidocr.utils.log import logger
from rapidocr.utils.parse_parameters import ParseParams
from rapidocr.utils.utils import get_file_sha256

from mtg_collector.services.ocr import OCR_PARAMS


def model_files(params):
    """(save path, url, expected sha256) for the det, cls and rec models `params` selects."""
    cfg = ParseParams.update_batch(ParseParams.load(DEFAULT_CFG_PATH), params)
    files = []
    for task in (cfg.Det, cfg.Cls, cfg.Rec):
        info = InferSession.get_model_url(
            FileInfo(
                engine_type=task.engine_type,
                ocr_version=task.ocr_version,
                task_type=task.task_type,
                lang_type=task.lang_type,
                model_type=task.model_type,
            )
        )
        path = InferSession.DEFAULT_MODEL_PATH / Path(info["model_dir"]).name
        files.append((path, info["model_dir"], info["SHA256"]))
    return files


def check_model(path, expected_sha256):
    """None when the file at `path` has the expected checksum, else what is wrong with it."""
    if not path.exists():
        return f"OCR model {path} is missing"
    actual = get_file_sha256(path)
    if actual == expected_sha256:
        return None
    return (
        f"OCR model {path} is corrupt: {path.stat().st_size} bytes, "
        f"sha256 {actual}, expected {expected_sha256}; delete it and rerun"
    )


def main():
    files = model_files(OCR_PARAMS)
    problems = []
    for path, url, sha256 in files:
        # Downloads an absent file and re-fetches a bad existing one; one attempt.
        try:
            DownloadFile.run(
                DownloadFileInput(file_url=url, save_path=path, logger=logger, sha256=sha256)
            )
        # rapidocr wraps only the request; a body cut off mid-stream raises from requests.
        except (DownloadFileException, requests.RequestException) as e:
            problems.append(f"OCR model download failed: {url} ({e.__cause__ or e})")
        problem = check_model(path, sha256)
        if problem:
            problems.append(problem)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"OCR models verified: {', '.join(path.name for path, _, _ in files)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
