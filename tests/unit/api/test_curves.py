#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of the /api/curves routes: the curves file of a job."""

import re

import pytest

from backend.jobs_parser import read_crv_input_file

FOLDER = "valid_dynawo2.0.0"  # where an upgrade puts its job
ROOT_JOB, FOLDER_JOB = "valid.jobs", f"{FOLDER}/valid.jobs"


def _dyd(lib: str) -> bytes:
    return (f'<dyn:dynamicModelsArchitecture xmlns:dyn="http://www.rte-france.com/dynawo">'
            f'<dyn:blackBoxModel id="GEN" lib="{lib}"/></dyn:dynamicModelsArchitecture>').encode()


@pytest.fixture
def session(client, session_store, data_dir):
    """A session with a job and its upgraded copy in a folder, without curves file."""
    client.get("/api/files/")
    session = next(iter(session_store._sessions.values()))

    def add(name: str, data: bytes) -> None:
        info = session.session_manager.add_file(name, data)
        session.uploaded_files_info[name] = {"size": info.size, "ftype": info.ftype}
    session.add = add
    jobs = (data_dir / "jobs/valid.jobs").read_bytes()
    for name in (ROOT_JOB, FOLDER_JOB):
        add(name, jobs)
    add("events.dyd", _dyd("Original"))
    add(f"{FOLDER}/events.dyd", _dyd("Upgraded"))
    return session


def _create(client, jobs_file: str | None, name: str | None = None) -> str:
    """Create the curves file of a job as the page does; returns its name."""
    info = client.get("/api/curves/init-info", params={"jobs_file": jobs_file}).json()
    name = name or info["suggested_filename"]
    response = client.post("/api/curves/init", json={"crv_filename": name, "jobs_file": jobs_file})
    assert response.status_code == 200, response.text
    return name


def _reference(session, jobs_file: str) -> str | None:
    return read_crv_input_file(session.session_manager.get_path(jobs_file))


def _set_reference(session, jobs_file: str, ref: str) -> None:
    path = session.session_manager.get_path(jobs_file)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(re.sub(r"(<dyn:timeline[^>]*/>)", rf'\1<dyn:curves inputFile="{ref}" exportMode="CSV"/>', text))


@pytest.mark.parametrize("jobs_file,created", [(ROOT_JOB, "valid.crv"), (FOLDER_JOB, f"{FOLDER}/valid.crv")])
def test_curves_file_is_created_next_to_its_job(client, session, jobs_file, created):
    assert _create(client, jobs_file) == created
    assert _reference(session, jobs_file) == "valid.crv"  # Dynawo looks in the folder of the job
    assert client.get("/api/curves/list", params={"jobs_file": jobs_file}).json()["crv_file"] == created


def test_curves_file_shared_with_a_job_in_a_folder(client, session):
    _create(client, None, "shared.crv")
    assert (_reference(session, ROOT_JOB), _reference(session, FOLDER_JOB)) == ("shared.crv", "../shared.crv")
    targets = client.get("/api/curves/targets").json()["targets"]
    assert {t["jobs_file"]: t["crv_file"] for t in targets} == {ROOT_JOB: "shared.crv", FOLDER_JOB: "shared.crv"}


def test_each_job_has_the_curves_file_of_its_folder(client, session):
    for name in ("valid.crv", f"{FOLDER}/valid.crv"):
        session.add(name, b'<curvesInput xmlns="http://www.rte-france.com/dynawo"/>')
    for jobs_file in (ROOT_JOB, FOLDER_JOB):
        _set_reference(session, jobs_file, "valid.crv")
    targets = client.get("/api/curves/targets").json()["targets"]
    assert [(t["crv_file"], t["shared_with"]) for t in targets] == [("valid.crv", []), (f"{FOLDER}/valid.crv", [])]


def test_missing_curves_file_is_created_where_the_job_looks_for_it(client, session):
    _set_reference(session, FOLDER_JOB, "missing.crv")
    assert _create(client, FOLDER_JOB) == f"{FOLDER}/missing.crv"
    assert _reference(session, FOLDER_JOB) == "missing.crv"


def test_models_are_those_of_the_dyd_of_the_folder(client, session):
    for jobs_file, lib in ((ROOT_JOB, "Original"), (FOLDER_JOB, "Upgraded")):
        _create(client, jobs_file)
        answer = client.get("/api/curves/list", params={"jobs_file": jobs_file}).json()
        assert answer["dyd_models"] == {"GEN": lib}
