#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/assembly_parameters.py."""

import pytest

from backend.assembly_parameters import par_name, parameters_to_give
from backend.model_assembly import Unit
from backend.modelica_inspector import ModelicaFolder, ModelicaInspector
from backend.modelica_toolchain import Toolchain
from tests.fake_omc import FakeOmc, connector, parameter, variable


def _given(models, unit: Unit) -> dict[str, tuple[str, bool]]:
    tools = Toolchain("/dyn", "/dyn/OpenModelica", "1.24.5", "/dyn/ddb")
    inspector = ModelicaInspector(tools, ModelicaFolder("/dyn/ddb", "/dyn/ddb"), lambda _t: FakeOmc(models))
    return {p.name: (p.type, p.init) for p in parameters_to_give(inspector, unit)}


@pytest.mark.parametrize("name,expected", [
    ("K", "gen_K"), ("table.a", "gen_table_a"), ("H[1]", "gen_H_0_"), ("T[2,3]", "gen_T_1__2_")])
def test_names_in_a_par(name, expected):
    assert par_name("gen", name) == expected


def test_start_values_computed_by_the_init_model_are_not_to_give():
    models = {
        "Dynawo.Gen": ("Gen.mo", [parameter("SNom"), parameter("H", 3.0), parameter("Count", type_="Integer"),
                                  parameter("Efd0Pu"), parameter("Pm0Pu")]),
        "Dynawo.Gen_INIT": ("Gen_INIT.mo", [connector("Efd0Pu", "RealOutput"), variable("Pm0Pu"),
                                            parameter("SNom"), parameter("P0Pu")]),
    }
    assert _given(models, Unit("gen", "Dynawo.Gen", "Dynawo.Gen_INIT")) == {
        "gen_SNom": ("DOUBLE", False), "gen_Count": ("INT", False), "gen_P0Pu": ("DOUBLE", True)}


def test_without_init_model_the_start_values_are_to_give():
    models = {"Dynawo.Gen": ("Gen.mo", [parameter("SNom"), parameter("Efd0Pu")])}
    assert list(_given(models, Unit("gen", "Dynawo.Gen"))) == ["gen_SNom", "gen_Efd0Pu"]
