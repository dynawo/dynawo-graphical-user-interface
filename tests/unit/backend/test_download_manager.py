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

import socket
import urllib.error
import zipfile

import pytest

from backend import download_manager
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


# ── Proxy hint ────────────────────────────────────────────────────────────────

FAILURES = {
    "timeout": (urllib.error.URLError(socket.timeout("timed out")), "Connection timed out"),
    "name": (urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
             "The server name could not be resolved"),
    "refused": (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
                "Connection refused"),
    "407": (urllib.error.HTTPError("https://x", 407, "Proxy Authentication Required", {}, None),
            "The proxy asks for a user and password (HTTP 407)"),
    "tunnel 407": (urllib.error.URLError(OSError("Tunnel connection failed: 407 Proxy Authentication Required")),
                   "The proxy asks for a user and password (HTTP 407)"),
}


def _fail_with(monkeypatch, exc):
    def urlopen(*args, **kwargs):
        raise exc
    monkeypatch.setattr(download_manager.urllib.request, "urlopen", urlopen)


@pytest.mark.parametrize("failure", FAILURES, ids=list(FAILURES))
def test_docker_hint_on_network_failures(monkeypatch, tmp_path, failure):
    exc, cause = FAILURES[failure]
    _fail_with(monkeypatch, exc)
    monkeypatch.setenv("DYNAWO_GUI_DOCKER", "1")
    state = _run(DownloadManager(), "https://example.invalid/r.zip", str(tmp_path / "out"))
    assert state.error.startswith(f"RuntimeError: {cause}. ")
    assert "start script" in state.error and ".env" in state.error
    assert ("user and password in it" in state.error) == ("407" in failure)
    assert '"' not in state.error


@pytest.mark.parametrize("failure", FAILURES, ids=list(FAILURES))
def test_native_hint_on_network_failures(monkeypatch, tmp_path, failure):
    exc, cause = FAILURES[failure]
    _fail_with(monkeypatch, exc)
    monkeypatch.delenv("DYNAWO_GUI_DOCKER", raising=False)
    state = _run(DownloadManager(), "https://example.invalid/r.zip", str(tmp_path / "out"))
    assert state.error.startswith(f"RuntimeError: {cause}. ")
    assert "export https_proxy=" in state.error and "start script" not in state.error


def test_native_timeout_hint_is_unchanged(monkeypatch, tmp_path):
    _fail_with(monkeypatch, FAILURES["timeout"][0])
    monkeypatch.delenv("DYNAWO_GUI_DOCKER", raising=False)
    state = _run(DownloadManager(), "https://example.invalid/r.zip", str(tmp_path / "out"))
    assert state.error == (
        "RuntimeError: Connection timed out. If your network requires an HTTP proxy, "
        "set the https_proxy environment variable before starting the app "
        "(e.g. export https_proxy=http://proxy:3128) and restart."
    )


@pytest.mark.parametrize("exc", [
    urllib.error.HTTPError("https://x", 404, "Not Found", {}, None),
    urllib.error.URLError(OSError("certificate verify failed")),
], ids=["404", "certificate"])
def test_other_errors_pass_through(monkeypatch, tmp_path, exc):
    _fail_with(monkeypatch, exc)
    monkeypatch.setenv("DYNAWO_GUI_DOCKER", "1")
    state = _run(DownloadManager(), "https://example.invalid/r.zip", str(tmp_path / "out"))
    assert "proxy" not in state.error.lower()
