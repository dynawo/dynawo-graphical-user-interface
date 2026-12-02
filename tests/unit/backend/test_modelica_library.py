#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/modelica_library.py."""

import pytest

from backend.modelica_inspector import InspectorError, ModelicaFolder, ModelicaInspector
from backend.modelica_library import copy_library, init_candidates, is_init, list_models
from backend.modelica_toolchain import Toolchain
from tests.fake_omc import FakeOmc, connector, parameter, small_library, variable


def _inspector(models, **kwargs):
    tools = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", "/dyn/ddb")
    return ModelicaInspector(tools, ModelicaFolder("/dyn/ddb", "/dyn/ddb"), lambda _t: FakeOmc(models, **kwargs))


@pytest.mark.parametrize("name,expected", [("A.B_INIT", True), ("A.Base_INIT.C", True), ("A.INIT", False), ("A.B", False)])
def test_init_models_follow_the_naming_convention(name, expected):
    assert is_init(name) is expected


def test_examples_and_partial_models_are_not_offered():
    dynamic, init = list_models(_inspector(small_library(), partial={"Dynawo.BaseGen"}))
    assert [e.name for e in dynamic] == ["Dynawo.Gen", "Dynawo.Reg"]
    assert [e.name for e in init] == ["Dynawo.Gen_INIT", "Dynawo.Reg_INIT"]


def test_init_of_the_same_name_comes_first():
    candidates = init_candidates(_inspector(small_library()), "Dynawo.Reg")
    assert [c.name for c in candidates] == ["Dynawo.Reg_INIT", "Dynawo.Gen_INIT"]
    assert (candidates[0].computed, candidates[0].needed) == (2, 3)


def test_without_the_same_name_the_init_computing_the_start_values_comes_first():
    models = {"Dynawo.P.Own": ("Own.mo", [parameter("a0"), parameter("b0"), parameter("K")]),
              "Dynawo.P.OwnLike_INIT": ("1.mo", [variable("z")]),
              "Dynawo.Q.Shared_INIT": ("2.mo", [variable("a0"), variable("b0")])}
    assert init_candidates(_inspector(models), "Dynawo.P.Own")[0].name == "Dynawo.Q.Shared_INIT"


def test_on_the_network_an_init_without_inputs_comes_first():
    inits = {"Dynawo.P.Tfo_INIT": ("1.mo", [connector("P0", "RealInput"), connector("U0", "RealInput"), variable("a0")]),
             "Dynawo.P.Load_INIT": ("2.mo", [variable("a0")])}
    parameters = [parameter("a0"), parameter("P0"), parameter("U0")]
    regulator = {"Dynawo.P.Own": ("Own.mo", parameters), **inits}
    machine = {"Dynawo.P.Own": ("Own.mo", [connector("terminal", "ACPower"), *parameters]), **inits}
    first = lambda models: init_candidates(_inspector(models), "Dynawo.P.Own")[0]
    assert (first(machine).name, first(machine).inputs) == ("Dynawo.P.Load_INIT", 0)
    assert (first(regulator).name, first(regulator).inputs) == ("Dynawo.P.Tfo_INIT", 2)


@pytest.fixture
def library(tmp_path):
    (tmp_path / "ddb" / "Dynawo").mkdir(parents=True)
    (tmp_path / "ddb" / "Dynawo" / "package.mo").write_text("package Dynawo end Dynawo;")
    return tmp_path / "ddb"


def test_copy_of_a_library(library, tmp_path):
    assert copy_library(str(library), str(tmp_path), "copy") == str(tmp_path / "copy")
    assert (tmp_path / "copy" / "Dynawo" / "package.mo").exists()


@pytest.mark.parametrize("parent,name,message", [
    ("", "ddb", "already exists"), ("", "../out", "not a valid folder name"), ("", "", "not a valid folder name"),
    ("none", "copy", "is not a folder"), ("ddb", "copy", "out of the library"),
])
def test_copy_that_is_refused(library, tmp_path, parent, name, message):
    with pytest.raises(InspectorError, match=message):
        copy_library(str(library), str(tmp_path / parent), name)


def test_copy_that_fails_leaves_nothing(library, tmp_path, monkeypatch):
    def fail(*_):
        raise OSError("disk full")
    monkeypatch.setattr("backend.modelica_library.shutil.copytree", fail)
    with pytest.raises(InspectorError, match="disk full"):
        copy_library(str(library), str(tmp_path), "copy")
    assert [p.name for p in tmp_path.iterdir()] == ["ddb"]
