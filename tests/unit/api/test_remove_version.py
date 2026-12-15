#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#
"""Remove of a Dynawo or DynaFlow version: those of the Docker image are kept."""

import os

import pytest

from backend import version_install

ROUTES = [
    ("api.routers.dynawo_version", "/api/dynawo", "DYNAWO_PREINSTALLED_DIR"),
    ("api.routers.dynaflow_launcher", "/api/dynaflow-launcher", "DYNAFLOW_PREINSTALLED_DIR"),
]


@pytest.fixture(params=ROUTES, ids=["dynawo", "dynaflow"])
def versions(request, tmp_path, monkeypatch):
    """The folder of the versions and the prefix of the routes. The image ships 'master'."""
    module, prefix, image_var = request.param
    monkeypatch.setattr(f"{module}._DOWNLOAD_BASE", str(tmp_path / "versions"))
    (tmp_path / "versions" / "Linux").mkdir(parents=True)
    (tmp_path / "image" / "master").mkdir(parents=True)
    monkeypatch.setenv(image_var, str(tmp_path / "image"))
    return tmp_path / "versions" / "Linux", prefix


def test_downloaded_version_is_removed(client, versions):
    folder, prefix = versions
    (folder / "1.8.0").mkdir()
    (folder / "1.8.0" / "a").write_text("")
    assert client.delete(f"{prefix}/remove/Linux/1.8.0").status_code == 200
    assert not (folder / "1.8.0").exists()


@pytest.mark.parametrize("kind", ["link", "marked", "updated"])
def test_version_of_the_image_is_kept(client, versions, tmp_path, kind):
    # As the entrypoint publishes it (link, marked folder), or once updated (real folder).
    folder, prefix = versions
    if kind == "link":
        os.symlink(tmp_path / "image" / "master", folder / "master")
    else:
        (folder / "master").mkdir()
        (folder / "master" / (".from-image" if kind == "marked" else "a")).write_text("")
    r = client.delete(f"{prefix}/remove/Linux/master")
    assert r.status_code == 400 and "ships with the application" in r.json()["detail"]
    assert (folder / "master").exists()


def test_link_outside_docker_is_removed_not_followed(client, versions, tmp_path, monkeypatch):
    folder, prefix = versions
    for var in ("DYNAWO_PREINSTALLED_DIR", "DYNAFLOW_PREINSTALLED_DIR"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "elsewhere" / "a").write_text("")
    os.symlink(tmp_path / "elsewhere", folder / "1.8.0")
    assert client.delete(f"{prefix}/remove/Linux/1.8.0").status_code == 200
    assert not os.path.lexists(folder / "1.8.0")
    assert (tmp_path / "elsewhere" / "a").exists()


def test_version_being_updated_is_kept(client, versions, monkeypatch):
    folder, prefix = versions
    (folder / "1.8.0").mkdir()
    (folder / "1.8.0" / "a").write_text("")
    monkeypatch.setattr(version_install, "_updating", {os.path.normpath(folder / "1.8.0")})
    r = client.delete(f"{prefix}/remove/Linux/1.8.0")
    assert r.status_code == 409
    assert (folder / "1.8.0").exists()


def test_removing_master_keeps_the_executable_of_master_omc(client, session_store, tmp_path, monkeypatch):
    monkeypatch.setattr("api.routers.dynawo_version._DOWNLOAD_BASE", str(tmp_path / "versions"))
    folder = tmp_path / "versions" / "Linux"
    (folder / "master").mkdir(parents=True)
    (folder / "master" / "a").write_text("")
    exe = folder / "master_omc" / "dynawo.sh"
    exe.parent.mkdir()
    exe.write_text("")
    client.get("/api/dynawo/executable")
    session = session_store.sessions()[0]
    session.dynawo_executable = str(exe)
    assert client.delete("/api/dynawo/remove/Linux/master").status_code == 200
    assert session.dynawo_executable == str(exe)
