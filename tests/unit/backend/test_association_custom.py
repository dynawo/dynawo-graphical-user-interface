#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#

import pytest

from backend import association_custom
from backend.association_custom import (
    connectable,
    ddb_libraries,
    declares,
    fits_a_larger_category,
    fitting_references,
    load_shared,
    mapping_issues,
    model_variables,
    numeric_version,
    reference_groups,
    save_shared,
    suggest,
    with_custom_models,
)
from tests.fake_dynawo import make_fake_dynawo
from tests.unit.backend.association_network import CATALOGUE

# What PowSyBl writes for a probed load: a macro connection to the network and
# static references, through a macroStaticReference and directly.
PROBE_DYD = b'''<dyn:dynamicModelsArchitecture xmlns:dyn="http://www.rte-france.com/dynawo">
  <dyn:blackBoxModel id="L1" lib="LoadAlphaBeta" parFile="m.par" parId="P" staticId="L1">
    <dyn:macroStaticRef id="MSR_Load"/>
    <dyn:staticRef var="load_QRefPu" staticVar="q"/>
  </dyn:blackBoxModel>
  <dyn:blackBoxModel id="G1" lib="GeneratorPQ" parFile="m.par" parId="P" staticId="G1"/>
  <dyn:macroConnector id="MC_Load">
    <dyn:connect var1="load_terminal" var2="@STATIC_ID@@NODE@_ACPIN"/>
  </dyn:macroConnector>
  <dyn:macroStaticReference id="MSR_Load"><dyn:staticRef var="load_PPu" staticVar="p"/></dyn:macroStaticReference>
  <dyn:macroConnect connector="MC_Load" id1="L1" id2="NETWORK"/>
  <dyn:macroConnect connector="MC_Load" id1="G1" id2="NETWORK"/>
</dyn:dynamicModelsArchitecture>'''


def test_versions_for_powsybl():
    assert numeric_version("1.7.1 (rev:v1.7-1250b93)") == "1.7.1"
    assert numeric_version("master") == "master"


def test_variables_of_a_probed_model_are_those_powsybl_uses():
    assert model_variables(PROBE_DYD, "L1") == ({"load_terminal"}, {"load_PPu", "load_QRefPu"})
    assert model_variables(PROBE_DYD, "NOPE") == (set(), set())


def test_ddb_libraries_are_those_described(tmp_path):
    assert ddb_libraries(make_fake_dynawo(tmp_path / "dynawo")) == ["DYNModelOmegaRef", "LoadAlphaBeta"]


def test_variables_count_as_declared_when_dynawo_expands_them():
    assert declares(["load_terminal_V_re", "load_PPu_value"], ["load_terminal", "load_PPu"])
    assert not declares(["load_terminal"], ["load_PPu"])
    assert declares(["load_omegaRefPu"], ["load_omegaRefPu_value"])


def test_a_library_fits_the_built_in_models_whose_names_it_declares_the_largest_first():
    references = {
        "WT4A":   {"variables": ["WT4A_terminal"], "parameters": []},
        "WTG4A":  {"variables": ["WTG4A_terminal", "WTG4A_omegaRefPu"], "parameters": []},
        "WTG4B":  {"variables": ["WTG4A_terminal", "WTG4A_omegaRefPu"], "parameters": []},   # same interface
        "WTG4AS": {"variables": ["WTG4A_terminal"], "parameters": []},
        "Broken": {"error": "PowSyBl left out the probed models"},
    }
    synchronized = (["WTG4A_terminal_V_re", "WTG4A_omegaRefPu"], [])

    assert fitting_references(synchronized, references) == ["WTG4A", "WTG4AS"]
    assert fitting_references((["GFL_terminal_V_re"], []), references) == []


def test_a_library_fitting_a_larger_category_of_the_same_kind_belongs_there():
    interfaces = {
        "SimplifiedGenerator": {"variables": ["generator_terminal"], "parameters": []},
        "SignalNGenerator":    {"variables": ["generator_terminal", "generator_N"], "parameters": []},
        "TapChanger":          {"variables": ["generator_terminal", "tc_x"], "parameters": [], "automation": True},
        "Broken":              {"error": "no element to probe"},
    }
    simplified = interfaces["SimplifiedGenerator"]

    signal_n = (["generator_terminal_V_re", "generator_N_value", "tc_x"], [])
    assert fits_a_larger_category(signal_n, simplified, "SimplifiedGenerator", interfaces)
    assert not fits_a_larger_category((["generator_terminal_V_re", "tc_x"], []), simplified,
                                      "SimplifiedGenerator", interfaces)   # an automation system is another kind


# Built-in WECC models as probed: two synchronized ones differing only by their
# prefix, one not synchronized.
WECC_REFERENCES = {
    "WTG4A": {"connected": ["WTG4A_injector_running", "WTG4A_omegaRefPu", "WTG4A_terminal"], "static": [],
              "parameters": []},
    "WTG4B": {"connected": ["WTG4B_injector_running", "WTG4B_omegaRefPu", "WTG4B_terminal"], "static": [],
              "parameters": []},
    "WT4A":  {"connected": ["WT4A_terminal"], "static": [], "parameters": []},
    "Broken": {"error": "PowSyBl left out the probed models"},
}


def test_built_in_models_are_grouped_whatever_their_prefix_and_those_leaving_connectors_unplugged_come_last():
    plant = (["GFL_terminal_V_re", "GFL_running", "GFL_omegaRefPu", "GFL_conv_inner_running"], [])

    groups = reference_groups(plant, WECC_REFERENCES)

    assert [(g["reference"], g["similar"]) for g in groups] == [("WTG4A", ["WTG4B"]), ("WT4A", [])]
    assert groups[0] | {"connections": ["omegaRefPu", "running", "terminal"], "unconnected": [], "guesses": 3,
                        "usable": True} == groups[0]
    assert groups[1]["unconnected"] == ["GFL_omegaRefPu", "GFL_running"]       # not the inner variable


def test_a_group_with_a_connection_the_library_lacks_cannot_be_used():
    groups = reference_groups((["GFL_terminal_V_re"], []), WECC_REFERENCES)

    assert [(g["reference"], g["usable"]) for g in groups] == [("WT4A", True), ("WTG4A", False)]
    assert groups[1]["missing"] == ["WTG4A_injector_running", "WTG4A_omegaRefPu"]


def test_connections_can_use_the_connectors_dynawo_expands():
    assert connectable(["GFL_terminal_V_re", "GFL_running"]) == ["GFL_running", "GFL_terminal", "GFL_terminal_V_re"]


@pytest.mark.parametrize("name, expected", [
    ("WTG4A_terminal", "GFL_terminal"),
    ("WTG4A_injector_running", "GFL_running"),
    ("WTG4A_omegaRefPu", "GFL_omegaRefPu"),
    ("load_omegaRefPu_value", "GFL_omegaRefPu_value"),
    ("WTG4A_measurements_PPuSnRef", None),
])
def test_the_suggested_variable_shares_the_longest_ending(name, expected):
    targets = ["GFL_terminal", "GFL_terminal_V_re", "GFL_running", "GFL_conv_running", "GFL_omegaRefPu"]
    assert suggest(name, targets) == expected


INTERFACE = {"connected": ["WTG4A_terminal", "WTG4A_omegaRefPu"], "static": ["WTG4A_measurements_PPuSnRef"],
             "parameters": ["WTG4A_SNom"]}
LIBRARY = (["GFL_terminal_V_re", "GFL_omegaRefPu"], ["GFL_SNom"])


def test_a_complete_mapping_has_no_issue():
    mapping = {"WTG4A_terminal": "GFL_terminal", "WTG4A_omegaRefPu": "GFL_omegaRefPu",
               "WTG4A_measurements_PPuSnRef": None}
    assert mapping_issues(INTERFACE, mapping, {"WTG4A_SNom": "GFL_SNom"}, LIBRARY) == []


def test_connections_need_a_declared_variable_and_static_references_a_choice():
    issues = mapping_issues(INTERFACE, {"WTG4A_terminal": "GFL_nope", "WTG4A_omegaRefPu": None},
                            {"WTG4A_SNom": "GFL_H"}, LIBRARY)
    assert issues == [
        "WTG4A_omegaRefPu: a connection needs a variable of the library",
        "WTG4A_measurements_PPuSnRef: not mapped",
        "WTG4A_terminal -> GFL_nope: not declared by the library",
        "WTG4A_SNom -> GFL_H: not a parameter of the library",
    ]


def test_added_models_join_their_category():
    models = [{"lib": "MyLoad", "category": "Load", "doc": "mine", "shared": True, "reference": "LoadPQ"},
              {"lib": "AnotherLoad", "category": "Load", "reference": "LoadPQ"},
              {"lib": "WithoutMapping", "category": "Load"}]

    catalogue = {c["name"]: c for c in with_custom_models(CATALOGUE, models)}

    assert [(m["name"], m.get("custom")) for m in catalogue["Load"]["models"]] == [
        ("LoadAlphaBeta", None), ("LoadPQ", None), ("AnotherLoad", "live"), ("MyLoad", "shared")]
    assert catalogue["Line"] == next(c for c in CATALOGUE if c["name"] == "Line")


def test_shared_models_are_saved_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(association_custom, "SHARED_PATH", str(tmp_path / "config" / "models.json"))
    assert load_shared() == []

    save_shared([{"lib": "MyLoad", "category": "Load"}])

    assert load_shared() == [{"lib": "MyLoad", "category": "Load"}]
