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

ROUTES = [("api.routers.dynawo_version", "/api/dynawo"), ("api.routers.dynaflow_launcher", "/api/dynaflow-launcher")]


@pytest.fixture(params=ROUTES, ids=["dynawo", "dynaflow"])
def versions(request, tmp_path, monkeypatch):
    """The folder of the versions and the prefix of the routes."""
    module, prefix = request.param
    monkeypatch.setattr(f"{module}._DOWNLOAD_BASE", str(tmp_path / "versions"))
    (tmp_path / "versions" / "Linux").mkdir(parents=True)
    return tmp_path / "versions" / "Linux", prefix


def test_downloaded_version_is_removed(client, versions):
    folder, prefix = versions
    (folder / "1.8.0").mkdir()
    (folder / "1.8.0" / "a").write_text("")
    assert client.delete(f"{prefix}/remove/Linux/1.8.0").status_code == 200
    assert not (folder / "1.8.0").exists()


@pytest.mark.parametrize("kind", ["link", "marked"])
def test_version_of_the_image_is_kept(client, versions, tmp_path, kind):
    folder, prefix = versions
    image = tmp_path / "image" / "master"
    image.mkdir(parents=True)
    if kind == "link":
        os.symlink(image, folder / "master")
    else:
        (folder / "master").mkdir()
        (folder / "master" / ".from-image").write_text("")
    r = client.delete(f"{prefix}/remove/Linux/master")
    assert r.status_code == 400 and "ships with the application" in r.json()["detail"]
    assert (folder / "master").exists()
