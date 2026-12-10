"""Bundle files on disk: gzip is optional, detected, and deterministic."""

from __future__ import annotations

from pathlib import Path

from scripts.bundle import read_bundle, write_bundle

BUNDLE = {"format": "simufish.run-bundle", "version": 1, "rows": ["x" * 200] * 50}


def test_gz_suffix_compresses_and_reads_back(tmp_path: Path) -> None:
    plain, packed = tmp_path / "run.bundle.json", tmp_path / "run.bundle.json.gz"
    write_bundle(plain, BUNDLE)
    write_bundle(packed, BUNDLE)
    assert packed.stat().st_size < plain.stat().st_size / 5
    assert read_bundle(plain) == read_bundle(packed) == BUNDLE


def test_gzipped_exports_are_byte_identical(tmp_path: Path) -> None:
    # gzip stamps the current time into its header unless told otherwise; a
    # re-export of the same run must not show up as a changed file in git.
    first, second = tmp_path / "a.json.gz", tmp_path / "b.json.gz"
    write_bundle(first, BUNDLE)
    write_bundle(second, BUNDLE)
    assert first.read_bytes() == second.read_bytes()


def test_gzip_is_detected_by_content_not_name(tmp_path: Path) -> None:
    misnamed = tmp_path / "run.json"
    write_bundle(tmp_path / "run.json.gz", BUNDLE)
    (tmp_path / "run.json.gz").rename(misnamed)
    assert read_bundle(misnamed) == BUNDLE
