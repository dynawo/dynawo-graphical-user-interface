#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/saved_models.py."""

import os

import pytest

from backend import saved_models
from backend.saved_models import SavedModelError, add_compiled, is_saved, read_model, save_model

XML = b"<model/>"


@pytest.fixture(autouse=True)
def saved_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(saved_models, "SAVED_DIR", str(tmp_path / "saved"))
    return tmp_path / "saved"


@pytest.fixture
def library(tmp_path):
    """A compiled library, and the Modelica library of its Dynawo."""
    (tmp_path / "ddb" / "Dynawo" / "A").mkdir(parents=True)
    for file in ("Dynawo/package.mo", "Dynawo/A/Same.mo", "Dynawo/A/Changed.mo"):
        (tmp_path / "ddb" / file).write_text("original")
    (tmp_path / "ddb" / "My.so").write_text("compiled")
    return tmp_path / "ddb"


def _sources(saved_dir) -> list[str]:
    root = saved_dir / "My" / "sources"
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def _compiled(library, dynawo="/d1", models=None, replaced=None):
    add_compiled("My", dynawo, str(library / "My.so"), models, replaced, str(library))


def test_save_and_read():
    save_model("My", XML, {"name": "My", "units": []}, "/ddb")
    model = read_model("My")
    assert is_saved("My") and model["folder"] == "/ddb" and model["compiled"] == []
    assert model["draft"] == {"name": "My", "units": [], "saved": "My"}


@pytest.mark.parametrize("name", ["../out", "", "a/b", ".hidden", "model"])
def test_names_that_are_not_identifiers_are_refused(name):
    with pytest.raises(SavedModelError):
        save_model(name, XML, {}, "/ddb")
    assert not is_saved(name) and read_model(name) is None


def test_saving_again_keeps_what_was_compiled(library):
    save_model("My", XML, {}, "/ddb")
    _compiled(library)
    save_model("My", b"<changed/>", {"saved": "My"}, "/ddb")
    assert len(read_model("My")["compiled"]) == 1


def test_replacing_by_another_model_forgets_what_was_compiled(library, saved_dir, tmp_path):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / "Own.mo").write_text("model Own end Own;")
    save_model("My", XML, {}, "/ddb")
    _compiled(library, models=str(tmp_path / "models"))
    save_model("My", XML, {"saved": None}, "/ddb")
    assert read_model("My")["compiled"] == [] and not (saved_dir / "My" / "sources").exists()


def test_each_dynawo_is_recorded_once(library):
    save_model("My", XML, {}, "/ddb")
    for dynawo in ("/d1", "/d2", "/d1"):
        _compiled(library, dynawo)
    assert [c["dynawo"] for c in read_model("My")["compiled"]] == ["/d2", "/d1"]


def test_sources_of_the_last_compilation_are_kept(library, saved_dir, tmp_path):
    models = tmp_path / "models"
    (models / "Pkg").mkdir(parents=True)
    (models / "Own.mo").write_text("")
    (models / "Pkg" / "package.mo").write_text("")
    save_model("My", XML, {}, "/ddb")
    _compiled(library, models=str(models))
    assert _sources(saved_dir) == ["Own.mo", "Pkg/package.mo"]
    _compiled(library)
    assert not (saved_dir / "My" / "sources").exists()


def test_of_another_library_only_what_differs_is_kept(library, saved_dir, tmp_path):
    other = tmp_path / "other"
    (other / "Dynawo" / "A").mkdir(parents=True)
    for file, content in (("package.mo", "original"), ("A/Same.mo", "original"), ("A/Changed.mo", "changed!"), ("A/New.mo", "")):
        (other / "Dynawo" / file).write_text(content)
    save_model("My", XML, {}, "/ddb")
    _compiled(library, replaced=str(other))
    assert _sources(saved_dir) == ["Dynawo/A/Changed.mo", "Dynawo/A/New.mo"]


def test_model_that_is_not_saved_cannot_be_recorded(library):
    with pytest.raises(SavedModelError):
        _compiled(library)


def test_unreadable_model_is_ignored(saved_dir):
    save_model("My", XML, {}, "/ddb")
    (saved_dir / "My" / "model.json").write_text("not json")
    assert read_model("My") is None


def test_folder_that_cannot_be_written(saved_dir):
    saved_dir.write_text("a file")
    with pytest.raises(SavedModelError, match="cannot be saved"):
        save_model("My", XML, {}, "/ddb")
    assert os.path.isfile(saved_dir)
