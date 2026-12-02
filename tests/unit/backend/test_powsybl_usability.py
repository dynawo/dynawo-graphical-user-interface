#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

"""Tests of backend/powsybl_usability.py."""

import pytest

from backend.model_assembly import Unit, propose_ids
from backend.modelica_inspector import Connector, ModelInfo, Parameter
from backend.powsybl_usability import propose_id, usability

INTERFACES = {
    "Simple": {"variables": ["generator_PGenPu", "generator_state", "generator_terminal"], "parameters": []},
    "Machine": {"variables": ["generator_PGenPu", "generator_omegaPu", "generator_state", "generator_terminal"],
                "parameters": ["generator_H"]},
    "Load": {"variables": ["load_PPu", "load_state", "load_terminal"], "parameters": []},
    "Shunt": {"variables": ["shunt_terminal"], "parameters": []},
    "Compensator": {"variables": ["SVarC_injector_PPu", "SVarC_injector_QPu", "SVarC_terminal"], "parameters": []},
    "Anything": {"variables": [], "parameters": []},
    "Unknown": {"error": "not determined"},
}


def model(name: str, variables: str, parameters: str = "") -> ModelInfo:
    connectors = (Connector("terminal", "ACPower", None, "ACPower"),)
    return ModelInfo(f"Dynawo.{name}", "", None, connectors,
                     tuple(Parameter(p, "Real", False) for p in parameters.split()), tuple(variables.split()))


MACHINE = model("Alternator", "PGenPu omegaPu state", "H SNom")
REGULATOR = ModelInfo("Dynawo.Reg", "", None, (), (), ("y",))


@pytest.mark.parametrize("info,expected", [
    (MACHINE, "generator"),
    (model("LoadPQ", "PPu state"), "load"),
    (model("ShuntB", "PPu state"), "shunt"),  # has all of a load, but its name says what it is
    (model("SVarCStandard", "injector"), "SVarC"),
    (model("WindFarm", "injector"), None),  # nothing of its own but a terminal
    (REGULATOR, None),
])
def test_proposed_id(info, expected):
    assert propose_id(info, INTERFACES) == expected


def test_proposed_ids_are_numbered_when_taken():
    ids = propose_ids(["A.Alternator", "A.Alternator", "A.Reg"], {"reg"}, {"A.Alternator": "generator"})
    assert ids == ["generator", "generator2", "reg2"]


def _usability(**units: ModelInfo):
    return usability([Unit(u, m.name) for u, m in units.items()], units, INTERFACES)


def test_usable_in_the_most_demanding_category():
    assert _usability(generator=MACHINE, reg=REGULATOR).categories == ["Machine"]
    assert _usability(generator=model("G", "PGenPu state")).categories == ["Simple"]


def test_ids_to_change_are_given_when_that_is_enough():
    result = _usability(alternator=MACHINE, reg=REGULATOR)
    assert (result.categories, result.renames) == ([], {"alternator": "generator"})


def test_id_taken_by_another_unit_is_not_proposed():
    result = _usability(alternator=MACHINE, generator=REGULATOR)
    assert result.renames == {}


def test_otherwise_what_the_nearest_category_lacks():
    result = _usability(generator=model("G", "PGenPu"))
    assert (result.closest, result.missing) == ("Simple", ["generator_state"])


def test_nothing_is_said_of_an_assembly_far_from_every_category():
    result = _usability(reg=REGULATOR)
    assert (result.categories, result.renames, result.closest) == ([], {}, None)


def test_category_without_known_requirements_is_never_offered():
    assert "Anything" not in _usability(generator=MACHINE).categories
