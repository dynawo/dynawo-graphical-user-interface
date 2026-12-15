#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#
"""Update of a Dynawo or DynaFlow version: downloaded again, then swapped in."""

import json
import os
import zipfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from api import concurrency


@dataclass
class Kind:
    module: str
    prefix: str
    image_var: str
    download_attr: str  # the session's DownloadManager
    script: str         # the file the router looks for in a release


KINDS = [
    Kind("api.routers.dynawo_version", "/api/dynawo", "DYNAWO_PREINSTALLED_DIR",
         "active_download", "dynawo.sh"),
    Kind("api.routers.dynaflow_launcher", "/api/dynaflow-launcher", "DYNAFLOW_PREINSTALLED_DIR",
         "active_dynaflow_download", "dynaflow-launcher.sh"),
]


@dataclass
class Setup:
    kind: Kind
    folder: Path  # versions/Linux
    image: Path   # the image's release folder, shipping 'master'

    def script(self, version: str) -> Path:
        return self.folder / version / "release" / self.kind.script


@pytest.fixture(params=KINDS, ids=["dynawo", "dynaflow"])
def setup(request, tmp_path, monkeypatch):
    """Versions folder, an image shipping 'master' (content 'old'), and a
    versions list whose releases are local zips (content 'new')."""
    kind: Kind = request.param
    folder = tmp_path / "versions" / "Linux"
    folder.mkdir(parents=True)
    image = tmp_path / "image"
    (image / "master" / "release").mkdir(parents=True)
    (image / "master" / "release" / kind.script).write_text("old")

    release = tmp_path / "release.zip"
    with zipfile.ZipFile(release, "w") as zf:
        zf.writestr(f"release/{kind.script}", "new")
    versions_json = tmp_path / "versions.json"
    versions_json.write_text(json.dumps({"Linux": {
        "master": {"url": release.as_uri()},
        "1.7.0": {"url": release.as_uri()},
        "broken": {"url": (tmp_path / "missing.zip").as_uri()},
    }}))

    monkeypatch.setattr(f"{kind.module}._DOWNLOAD_BASE", str(tmp_path / "versions"))
    monkeypatch.setattr(f"{kind.module}._VERSIONS_PATH", str(versions_json))
    monkeypatch.setenv(kind.image_var, str(image))
    monkeypatch.setattr("api.routers.dynaflow_launcher.restart_pypowsybl_pool", lambda: None)
    return Setup(kind, folder, image)


def _update(client, session_store, setup: Setup, version: str):
    """POST /update and wait for the download to end; its final state."""
    r = client.post(f"{setup.kind.prefix}/update", json={"os_key": "Linux", "version": version})
    assert r.status_code == 200, r.text
    dm = getattr(session_store.sessions()[0], setup.kind.download_attr)
    dm._thread.join(timeout=10)
    return dm.state


def _downloaded(client, setup: Setup, version: str) -> dict:
    entries = client.get(f"{setup.kind.prefix}/downloaded").json()
    return next(e for e in entries if e["version"] == version)


def test_builtin_link_is_replaced_and_stays_builtin(client, session_store, setup):
    os.symlink(setup.image / "master", setup.folder / "master")
    state = _update(client, session_store, setup, "master")
    assert state.error is None
    assert not (setup.folder / "master").is_symlink()
    assert setup.script("master").read_text() == "new"
    assert (setup.image / "master" / "release" / setup.kind.script).read_text() == "old"
    assert _downloaded(client, setup, "master")["builtin"] is True
    assert client.delete(f"{setup.kind.prefix}/remove/Linux/master").status_code == 400


def test_downloaded_version_is_updated_then_removed(client, session_store, setup):
    setup.script("1.7.0").parent.mkdir(parents=True)
    setup.script("1.7.0").write_text("old")
    state = _update(client, session_store, setup, "1.7.0")
    assert state.error is None
    assert setup.script("1.7.0").read_text() == "new"
    assert _downloaded(client, setup, "1.7.0")["builtin"] is False
    assert client.delete(f"{setup.kind.prefix}/remove/Linux/1.7.0").status_code == 200


def test_failed_download_leaves_the_version(client, session_store, setup):
    os.symlink(setup.image / "master", setup.folder / "broken")
    state = _update(client, session_store, setup, "broken")
    assert state.error
    assert (setup.folder / "broken").is_symlink()
    assert sorted(p.name for p in setup.folder.iterdir()) == ["broken"]


def test_progress_error_is_valid_json(client, session_store, setup, monkeypatch):
    # An error text with quotes and backslashes must not break the page's JSON.parse.
    setup.script("1.7.0").parent.mkdir(parents=True)
    setup.script("1.7.0").write_text("old")
    monkeypatch.setattr(f"{setup.kind.module}.runs_active",
                        iter([None, 'A "run" in C:\\work']).__next__)
    _update(client, session_store, setup, "1.7.0")
    body = client.get(f"{setup.kind.prefix}/download/progress").text
    event = json.loads(body.removeprefix("data: ").strip())
    assert event["done"] is True and 'A "run" in C:\\work' in event["error"]


def test_refused_while_a_run_is_active(client, setup, monkeypatch):
    os.symlink(setup.image / "master", setup.folder / "master")
    monkeypatch.setattr(f"{setup.kind.module}.runs_active", lambda: "A simulation is running")
    r = client.post(f"{setup.kind.prefix}/update", json={"os_key": "Linux", "version": "master"})
    assert r.status_code == 409 and "simulation" in r.json()["detail"]
    assert (setup.folder / "master").is_symlink()


def test_not_applied_when_a_run_started_meanwhile(client, session_store, setup, monkeypatch):
    os.symlink(setup.image / "master", setup.folder / "master")
    answers = iter([None, "A simulation is running"])  # before the download, before the swap
    monkeypatch.setattr(f"{setup.kind.module}.runs_active", lambda: next(answers))
    state = _update(client, session_store, setup, "master")
    assert "not applied" in state.error
    assert (setup.folder / "master").is_symlink()
    assert sorted(p.name for p in setup.folder.iterdir()) == ["master"]


@pytest.mark.parametrize("version, status", [("unknown", 404), ("1.7.0", 404)])
def test_unknown_or_not_downloaded(client, setup, version, status):
    r = client.post(f"{setup.kind.prefix}/update", json={"os_key": "Linux", "version": version})
    assert r.status_code == status


@pytest.mark.parametrize("setup", [KINDS[0]], ids=["dynawo"], indirect=True)
def test_dynawo_executable_in_use_is_reloaded(client, session_store, setup, monkeypatch):
    os.symlink(setup.image / "master", setup.folder / "master")
    client.post("/api/dynawo/use/Linux/master")
    session = session_store.sessions()[0]
    exe = session.dynawo_executable
    reloads = []
    monkeypatch.setattr(type(session), "_load_jobs_schema",
                        lambda self: reloads.append(self.dynawo_executable))
    _update(client, session_store, setup, "master")
    assert session.dynawo_executable == exe == str(setup.script("master"))
    assert reloads == [exe]


@pytest.mark.parametrize("setup", [KINDS[1]], ids=["dynaflow"], indirect=True)
def test_dynaflow_home_in_use_is_set_again(client, session_store, setup, monkeypatch):
    os.symlink(setup.image / "master", setup.folder / "master")
    home = str(setup.script("master").parent)
    calls = []
    monkeypatch.setattr("api.routers.dynaflow_launcher.get_dynaflow_home", lambda: home)
    monkeypatch.setattr("api.routers.dynaflow_launcher.set_dynaflow_home", calls.append)
    monkeypatch.setattr("api.routers.dynaflow_launcher.restart_pypowsybl_pool",
                        lambda: calls.append("restart"))
    _update(client, session_store, setup, "master")
    assert calls == [home, "restart"]


# ── runs_active ───────────────────────────────────────────────────────────────

class _Running:
    running = True

    def is_running(self):
        return True

    def cancel(self):  # called when the test's sessions are deleted
        pass


def test_nothing_running(client, session_store):
    client.get("/api/dynawo/executable")
    assert concurrency.runs_active() is None


def test_simulation_of_any_session_counts(client, session_store):
    client.get("/api/dynawo/executable")
    session_store.create("other").active_runner = _Running()
    assert concurrency.runs_active() == "A simulation is running"


def test_compilation_counts(client, session_store):
    client.get("/api/dynawo/executable")
    session_store.sessions()[0].compilation = _Running()
    assert concurrency.runs_active() == "A model compilation is running"


def test_load_flow_counts_while_it_runs(session_store):
    with concurrency.engine_run():
        assert concurrency.runs_active() == "A load flow or security analysis is running"
    assert concurrency.runs_active() is None


@pytest.mark.parametrize("setup", [KINDS[0]], ids=["dynawo"], indirect=True)
def test_dynawo_release_with_openmodelica_is_flagged(client, setup):
    for version, with_omc in (("master", True), ("1.7.0", False)):
        setup.script(version).parent.mkdir(parents=True)
        setup.script(version).write_text("")
        if with_omc:
            (setup.script(version).parent / "OpenModelica").mkdir()
    assert _downloaded(client, setup, "master")["openmodelica"] is True
    assert _downloaded(client, setup, "1.7.0")["openmodelica"] is False
