#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/added_models.py."""

import json
import os

import pytest

from backend.added_models import AddModelError, ModelExists, add_model, added_names, check_name, free_name, library_names, remove_model


@pytest.fixture
def ddb(tmp_path):
    """A ddb with one library shipped with Dynawo."""
    folder = tmp_path / "ddb"
    folder.mkdir()
    (folder / "Shipped.so").write_text("shipped")
    (folder / "Shipped.desc.xml").write_text("<model/>")
    return folder


@pytest.fixture
def compiled(tmp_path):
    """Write the files of a compiled model; returns their folder."""
    def _compiled(name: str, content: str = "library", extvar: bool = True) -> str:
        folder = tmp_path / "out"
        folder.mkdir(exist_ok=True)
        for file in folder.iterdir():
            file.unlink()
        (folder / f"{name}.so").write_text(content)
        (folder / f"{name}.desc.xml").write_text(f"<model>{content}</model>")
        (folder / f"{name}.mo").write_text("")
        if extvar:
            (folder / f"{name}.extvar").write_text(content)
        return str(folder)
    return _compiled


def _files(ddb, name: str) -> list[str]:
    return sorted(f for f in os.listdir(ddb) if f.lstrip(".").startswith(f"{name}."))


def test_model_is_added_with_the_files_dynawo_uses(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    assert _files(ddb, "New") == ["New.desc.xml", "New.extvar", "New.so"]
    assert added_names(str(ddb)) == {"New"} and library_names(str(ddb)) == {"New", "Shipped"}


def test_library_shipped_with_dynawo_is_never_replaced(ddb, compiled):
    with pytest.raises(AddModelError, match="choose another name") as error:
        add_model(str(ddb), "Shipped", compiled("Shipped"), replace=True)
    assert not isinstance(error.value, ModelExists)
    assert (ddb / "Shipped.so").read_text() == "shipped"


def test_added_model_is_replaced_only_when_asked(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    with pytest.raises(ModelExists):
        add_model(str(ddb), "New", compiled("New", "second"), replace=False)
    assert (ddb / "New.so").read_text() == "library"
    add_model(str(ddb), "New", compiled("New", "second"), replace=True)
    assert (ddb / "New.so").read_text() == "second" and added_names(str(ddb)) == {"New"}


def test_replacing_removes_a_file_the_new_model_does_not_have(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    add_model(str(ddb), "New", compiled("New", "second", extvar=False), replace=True)
    assert _files(ddb, "New") == ["New.desc.xml", "New.so"]


def test_library_changed_since_it_was_added_is_not_replaced(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    (ddb / "New.so").write_text("put there by someone else")
    with pytest.raises(AddModelError, match="not added here"):
        add_model(str(ddb), "New", compiled("New"), replace=True)


def test_removed_model_can_be_added_again(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    for file in _files(ddb, "New"):
        (ddb / file).unlink()
    add_model(str(ddb), "New", compiled("New"), replace=False)
    assert added_names(str(ddb)) == {"New"}


def test_failure_while_replacing_leaves_a_model_still_known_as_added(ddb, compiled, monkeypatch):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    replace = os.replace

    def fail_on_library(source, target):
        if str(target).endswith("New.so"):
            raise OSError("disk full")
        replace(source, target)
    monkeypatch.setattr("backend.added_models.os.replace", fail_on_library)
    with pytest.raises(AddModelError, match="disk full"):
        add_model(str(ddb), "New", compiled("New", "second"), replace=True)
    assert (ddb / "New.so").read_text() == "library" and added_names(str(ddb)) == {"New"}
    assert not [f for f in os.listdir(ddb) if f.endswith(".tmp")]


@pytest.mark.parametrize("content", ["not json", "[]", '{"New": 3}', '{"New": {"libraries": null}}'])
def test_unreadable_list_is_ignored(ddb, compiled, content):
    (ddb / "dynawo_gui_models.json").write_text(content)
    assert added_names(str(ddb)) == frozenset()
    add_model(str(ddb), "New", compiled("New"), replace=False)
    assert list(json.loads((ddb / "dynawo_gui_models.json").read_text())) == ["New"]


def test_read_only_ddb(ddb, monkeypatch):
    monkeypatch.setattr("backend.added_models.os.access", lambda *_: False)
    with pytest.raises(AddModelError, match="read-only"):
        check_name(str(ddb), "New", replace=False)


def test_folder_that_does_not_exist(tmp_path):
    assert library_names(str(tmp_path / "none")) == frozenset() == added_names(str(tmp_path / "none"))


def test_only_an_added_model_is_removed(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    with pytest.raises(AddModelError):
        remove_model(str(ddb), "Shipped")
    remove_model(str(ddb), "New")
    assert _files(ddb, "New") == [] and added_names(str(ddb)) == frozenset()
    assert library_names(str(ddb)) == {"Shipped"}


def test_library_changed_since_it_was_added_is_not_removed(ddb, compiled):
    add_model(str(ddb), "New", compiled("New"), replace=False)
    (ddb / "New.so").write_text("put there by someone else")
    with pytest.raises(AddModelError, match="not added here"):
        remove_model(str(ddb), "New")
    assert (ddb / "New.so").exists()


def test_free_name(ddb, compiled):
    assert [free_name(str(ddb), n) for n in ("New", "Shipped")] == ["New", "Shipped_2"]
    add_model(str(ddb), "Shipped_2", compiled("Shipped_2"), replace=False)
    assert free_name(str(ddb), "Shipped") == "Shipped_3"
