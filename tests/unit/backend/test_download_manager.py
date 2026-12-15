#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Background download: hooks run on success and on failure."""

import zipfile

import pytest

from backend.download_manager import DownloadManager


def _run(dm: DownloadManager, url: str, dest: str, **hooks):
    dm.start(url, dest, **hooks)
    dm._thread.join(timeout=10)
    return dm.state


@pytest.fixture
def release_zip(tmp_path):
    """A local release archive, reachable as a file:// URL."""
    path = tmp_path / "release.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("dynawo/dynawo.sh", "#!/bin/sh\n")
    return path.as_uri()


def test_download_extracts_and_says_done(tmp_path, release_zip):
    dest = tmp_path / "out"
    state = _run(DownloadManager(), release_zip, str(dest))
    assert state.done and state.error is None
    assert (dest / "dynawo" / "dynawo.sh").is_file()


def test_on_success_runs_once_after_extraction(tmp_path, release_zip):
    dest = tmp_path / "out"
    seen = []
    state = _run(DownloadManager(), release_zip, str(dest),
                 on_success=lambda: seen.append((dest / "dynawo" / "dynawo.sh").is_file()))
    assert seen == [True]
    assert state.done and state.error is None


def test_failing_on_success_is_the_error(tmp_path, release_zip):
    def swap():
        raise OSError("disk full")

    cleaned = []
    state = _run(DownloadManager(), release_zip, str(tmp_path / "out"),
                 on_success=swap, on_error=lambda: cleaned.append(True))
    assert state.done
    assert state.error == "OSError: disk full"
    assert cleaned == [True]


def test_failed_download_skips_on_success_and_runs_on_error(monkeypatch, tmp_path):
    def broken(self, url, dest_dir):
        raise RuntimeError("Connection timed out")

    monkeypatch.setattr(DownloadManager, "_download", broken)
    calls = []
    state = _run(DownloadManager(), "https://example.invalid/r.zip", str(tmp_path / "out"),
                 on_success=lambda: calls.append("success"),
                 on_error=lambda: calls.append("error"))
    assert calls == ["error"]
    assert state.done
    assert state.error == "RuntimeError: Connection timed out"


def test_failing_on_error_keeps_the_download_error(monkeypatch, tmp_path):
    def broken(self, url, dest_dir):
        raise RuntimeError("Connection timed out")

    def cleanup():
        raise OSError("busy")

    monkeypatch.setattr(DownloadManager, "_download", broken)
    state = _run(DownloadManager(), "https://example.invalid/r.zip", str(tmp_path / "out"),
                 on_error=cleanup)
    assert state.error == "RuntimeError: Connection timed out"
